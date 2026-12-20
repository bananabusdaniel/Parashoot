#!/usr/bin/env python3
"""ParaShoot local diagnostics. Watch and export are silent. Only run --play speaks."""
from __future__ import annotations

import argparse
from collections import Counter, deque
import datetime as dt
import http.client
import json
import math
import os
from pathlib import Path
import re
import stat
import statistics
import subprocess
import sys
import threading
import time

STATE = Path.home() / "Library" / "Application Support" / "ParaShoot"
ROOT = "127.0.0.1"
ENGINES = ("native", "kokoro", "qwen")
LANGUAGES = ("auto", "en", "he")
TERMINAL = ("completed", "failed", "cancelled", "timed_out")
TIMINGS = ("queue_ms", "first_ready_ms", "first_play_ms", "backend_wall_ms", "cancel_ms")
KNOWN_ERRORS = {
    "backend_error", "backend_timeout", "backend_unavailable", "queue_full", "shutting_down",
    "unknown_backend", "invalid_language", "invalid_rate", "invalid_fields", "invalid_text",
    "invalid_job_id", "job_not_found", "unauthorized", "cancelled", "missing_hebrew_voice",
    "voice_unavailable", "hebrew_voice_missing", "model_missing", "worker_failed",
    "playback_failed", "model_unavailable", "synthesis_failed", "no_hebrew_voice",
    "service_unavailable", "invalid_response", "busy", "restarted", "timeout", "other",
    "invalid_voice", "unknown_engine", "engine_unavailable", "english_voice_missing",
    "runtime_missing", "worker_timeout", "service_closed",
}
SAMPLES = {
    "en": "I checked the settings and found two options.",
    "he": "בדקתי את ההגדרות ומצאתי שתי אפשרויות.",
    "long": ("I reviewed the available settings. The first option is faster. "
             "The second option gives you more control over the voice. "
             "I can show a comparison on screen if you like. Which one would you prefer?"),
    "mixed": "The report is ready. הדוח מוכן. Would you like to review it?",
}
JOB_ID = re.compile(r"[a-f0-9]{32}")


class DiagnosticError(Exception):
    """Only fixed codes, never an upstream error message, may enter a report."""


def number(value):
    if type(value) in (int, float) and 0 <= value <= 86_400_000 and math.isfinite(value):
        return round(value, 2)
    return None


def enum(value, allowed):
    return value if isinstance(value, str) and value in allowed else "other"


def safe_job(job, scenario=None, warm=None):
    """Create a new minimal record. Never forward arbitrary response properties."""
    if (not isinstance(job, dict) or job.get("kind", "speak") != "speak"
            or job.get("state") not in TERMINAL):
        return None
    result = {
        "backend": enum(job.get("backend"), ENGINES),
        "language": enum(job.get("language"), LANGUAGES),
        "state": job["state"],
        "error_code": enum(job["error_code"], KNOWN_ERRORS) if job.get("error_code") else None,
        **{key: number(job.get(key)) for key in TIMINGS},
    }
    if scenario in SAMPLES:
        result["sample"] = scenario
    if isinstance(warm, bool):
        result["engine_warm_before"] = warm
    return result


def stats(values):
    values = sorted(v for v in values if v is not None)
    count = len(values)
    # Nearest rank p95 is unstable for tiny samples. Suppress it below 20.
    return {"n": count, "median": round(statistics.median(values), 2) if count else None,
            "p95": values[math.ceil(.95 * count) - 1] if count >= 20 else None,
            "max": values[-1] if count else None}


def summarize(jobs):
    groups = {}
    for job in jobs:
        name = "/".join((job["backend"], job["language"], job.get("sample", "session")))
        groups.setdefault(name, []).append(job)
    return {
        "jobs": len(jobs),
        "states": dict(Counter(j["state"] for j in jobs)),
        "errors": dict(Counter(j["error_code"] for j in jobs if j["error_code"])),
        "timings": {
            name: {
                field: stats(j[field] for j in rows
                             if j["state"] == "completed" or field == "cancel_ms")
                for field in TIMINGS
            } for name, rows in groups.items()
        },
    }


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise DiagnosticError("unsafe_file")
        return f.read(128).strip()


class Client:
    def __init__(self, state_dir, port):
        token = read_private(state_dir / "service-token")
        if not re.fullmatch(b"[a-f0-9]{64}", token):
            raise DiagnosticError("unsafe_file")
        self.port = port
        self.headers = {"Authorization": "Bearer " + token.decode("ascii"),
                        "Content-Type": "application/json"}

    def request(self, path, payload=None):
        # No proxy or redirect handling. Never return or print a raw server error.
        connection = http.client.HTTPConnection(ROOT, self.port, timeout=3)
        try:
            body = json.dumps(payload).encode() if payload is not None else None
            connection.request("POST" if body else "GET", path, body, self.headers)
            response = connection.getresponse()
            data = json.loads(response.read(1_048_576))
            if not isinstance(data, dict):
                raise DiagnosticError("invalid_response")
            if response.status not in (200, 202) or data.get("ok") is not True:
                raise DiagnosticError(enum(data.get("error"), KNOWN_ERRORS))
            return data
        except (OSError, http.client.HTTPException) as exc:
            raise DiagnosticError("service_unavailable") from exc
        except (ValueError, RecursionError) as exc:
            raise DiagnosticError("invalid_response") from exc
        finally:
            connection.close()


def service_pid(status):
    pid = status.get("service_pid")
    if type(pid) is not int or not 1 < pid < 2**31:
        raise DiagnosticError("invalid_response")
    return pid


def process_sample(pid):
    """Use only numerical ps fields. Aggregate the server and its live descendants."""
    try:
        rows = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid=,%cpu=,rss="], capture_output=True, check=True,
            text=True, timeout=2, env={**os.environ, "LC_ALL": "C"}).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return None
    table = {}
    for row in rows:
        try:
            child, parent, cpu, memory = row.split()
            table[int(child)] = (int(parent), number(float(cpu)), number(float(memory) / 1024))
        except (ValueError, OverflowError):
            continue
    if pid not in table:
        return None
    family = {pid}
    while True:
        found = {p for p, (parent, _, _) in table.items() if parent in family and p > 1}
        if found <= family:
            break
        family |= found
    return (round(sum(table[p][1] or 0 for p in family), 2),
            round(sum(table[p][2] or 0 for p in family), 2))


class Resources:
    def __init__(self, pid):
        self.pid = pid
        self.samples = []
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.sample, daemon=True)

    def sample(self):
        while not self.stop.is_set():
            value = process_sample(self.pid)
            if value:
                self.samples.append(value)
            self.stop.wait(.75)

    def __enter__(self):
        self.worker.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.worker.join(3)

    def report(self):
        return {"cpu_percent": stats(s[0] for s in self.samples),
                "rss_mib": stats(s[1] for s in self.samples)}


def job_key(job):
    key = job.get("id") if isinstance(job, dict) else None
    return key if isinstance(key, str) and JOB_ID.fullmatch(key) else None


def observe(client, initial, jobs, duration):
    """Skip historical, queued or active work at start. Never submit, interrupt or cancel."""
    previous = list(initial.get("recent", [])) + list(initial.get("queued", [])) + [initial.get("active")]
    seen = set(map(job_key, previous))
    pid = service_pid(initial)
    until = time.monotonic() + duration
    while True:
        time.sleep(min(.4, max(0, until - time.monotonic())))
        now = client.request("/status")
        if service_pid(now) != pid:
            raise DiagnosticError("restarted")
        for job in now.get("recent", []):
            key = job_key(job)
            if key and key not in seen:
                record = safe_job(job)
                if record:
                    jobs.append(record)
                    seen.add(key)
        if time.monotonic() >= until:
            return


def run_trials(client, jobs, backend, repeat):
    for scenario, phrase in SAMPLES.items():
        language = scenario if scenario in ("en", "he") else "auto"
        for _ in range(repeat):
            state = client.request("/status")
            if state.get("active") or state.get("queued"):
                raise DiagnosticError("busy")
            warm = state.get("backends", {}).get(backend, {}).get("warm")
            response = client.request("/speak", {"text": phrase, "backend": backend,
                                                   "language": language})
            key = job_key(response.get("job"))
            if not key:
                raise DiagnosticError("invalid_response")
            deadline = time.monotonic() + 315
            try:
                while True:
                    job = client.request("/jobs/" + key).get("job")
                    if job_key(job) != key:
                        raise DiagnosticError("invalid_response")
                    item = safe_job(job, scenario, warm)
                    if item:
                        jobs.append(item)
                        print(f"{scenario} • {item['state']} • playback launch {item['first_play_ms']} ms")
                        if item["state"] in ("cancelled", "timed_out"):
                            return
                        break
                    if time.monotonic() > deadline:
                        raise DiagnosticError("timeout")
                    time.sleep(.12)
            except (KeyboardInterrupt, DiagnosticError):
                try:
                    client.request("/cancel", {"id": key})
                except DiagnosticError:
                    pass
                raise


def export_recent(path, limit):
    """Use only terminal metrics from the newest local file, without arbitrary fields."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    jobs = deque(maxlen=limit)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise DiagnosticError("unsafe_file")
        if info.st_size > 2_097_152:
            f.seek(-2_097_152, 2)
            f.readline()
        for line in f:
            if len(line) > 16_384:
                continue
            try:
                job = json.loads(line)
            except (ValueError, RecursionError):
                continue
            item = safe_job(job)
            if item and job.get("event") == item["state"]:
                jobs.append(item)
    return list(jobs)


def save(path, report):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(report, f, indent=2, allow_nan=False)
        f.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=STATE)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--out", type=Path, help="New JSON file, never overwritten")
    commands = parser.add_subparsers(dest="mode", required=True)
    watch = commands.add_parser("watch", help="observe new speech jobs without sending speech")
    watch.add_argument("--duration", type=int, default=180, help="10–1800 seconds")
    run = commands.add_parser("run", help="Play four fixed English and Hebrew speech samples")
    run.add_argument("--play", action="store_true", required=True, help="Consent to audible playback")
    run.add_argument("--backend", choices=ENGINES, default="native")
    run.add_argument("--repeat", type=int, default=1, help="1–25 repetitions of each sample")
    export_cmd = commands.add_parser("export", help="summarize the service metrics file locally")
    export_cmd.add_argument("--limit", type=int, default=50, help="1–1000 finished speech jobs")
    for cmd in (watch, run, export_cmd):
        cmd.add_argument("--out", type=Path, default=argparse.SUPPRESS,
                         help="New JSON file, never overwritten")
    args = parser.parse_args(argv)
    if not (1024 <= args.port <= 65535 and 10 <= getattr(args, "duration", 180) <= 1800
            and 1 <= getattr(args, "repeat", 1) <= 25 and 1 <= getattr(args, "limit", 50) <= 1000):
        parser.error("Port, duration, repeats or limit out of range.")
    state_dir = args.state_dir.expanduser()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out = (args.out or state_dir / "reports" / f"parashoot-{args.mode}-{stamp}.json").expanduser()
    jobs, resources, result = [], None, "finished"
    try:
        if args.mode == "export":
            jobs = export_recent(state_dir / "service-metrics.jsonl", args.limit)
        else:
            client = Client(state_dir, args.port)
            initial = client.request("/status")
            resources = Resources(service_pid(initial))
            with resources:
                if args.mode == "watch":
                    print(f"Observing new speech jobs for {args.duration} seconds. Ctrl+C ends observation.")
                    observe(client, initial, jobs, args.duration)
                else:
                    print(f"Playing {4 * args.repeat} fixed samples aloud in English and Hebrew. "
                          "Ctrl+C requests cancellation of the current trial.", flush=True)
                    run_trials(client, jobs, args.backend, args.repeat)
    except KeyboardInterrupt:
        result = "stopped"
    except DiagnosticError as exc:
        result = enum(str(exc), KNOWN_ERRORS | {"unsafe_file"})
    except OSError:
        result = "local_file_unavailable"
    if result not in ("stopped", "finished") and not jobs:
        print(f"Diagnostics unavailable ({result}). Confirm the local service and private files.", file=sys.stderr)
        return 1
    report = {"schema": 1, "mode": args.mode, "result": result, "summary": summarize(jobs),
              "records": jobs, "service_resources": resources.report() if resources else None,
              "timing_notes": ["Times in ms. First play is the service playback launch signal.",
                               "No acoustic measurement, user speech, or Skydive response time.",
                               "p95 shown only for groups of at least 20 observations."]}
    try:
        save(out, report)
    except OSError:
        print("Can't create report. Choose a new writable output path.", file=sys.stderr)
        return 1
    print(f"Saved {len(jobs)} observed speech jobs in {out}")
    if result != "finished":
        print(f"Partial diagnostics ({result}).")
    return int(result not in ("finished", "stopped") or
               (args.mode == "run" and any(j["state"] != "completed" for j in jobs)))


if __name__ == "__main__":
    sys.exit(main())
