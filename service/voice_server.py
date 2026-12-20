#!/usr/bin/env python3
"""ParaShoot local speech queue. A single worker owns all synthesis and playback."""
from __future__ import annotations

import argparse
import collections
import dataclasses
from datetime import datetime, timezone
import hmac
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import tempfile
import sys
import threading
import time
from typing import Optional
import uuid

SAFE_ERRORS = frozenset({
    "cancelled", "invalid_text", "invalid_voice", "invalid_language", "invalid_rate",
    "unknown_engine", "engine_unavailable", "hebrew_voice_missing", "english_voice_missing",
    "model_missing", "runtime_missing", "worker_failed", "worker_timeout",
    "synthesis_failed", "playback_failed", "service_closed",
})

VERSION = 1
HOST = "127.0.0.1"
PORT = 8766
STATE_DIR = Path.home() / "Library" / "Application Support" / "ParaShoot"
MAX_CHARS = 2000
MAX_BODY = 32_768
MAX_QUEUE = 12
MAX_HISTORY = 64
JOB_TIMEOUT = 300
BACKENDS = ('native', 'kokoro', 'qwen')
LANGUAGES = ('auto', 'en', 'he')
METRICS_LIMIT = 1_000_000
TERMINAL = frozenset(("completed", "failed", "cancelled", "timed_out"))


class RequestError(Exception):
    def __init__(self, status: int, code: str):
        self.status, self.code = status, code


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def elapsed_ms(start, end=None):
    if start is None:
        return None
    return round(((time.monotonic() if end is None else end) - start) * 1000, 2)


def secure_token(state_dir: Path, create: bool = False) -> str:
    """Return a private user-owned token, never accepting links or broad access."""
    token_path = state_dir / "service-token"
    if create:
        state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        if state_dir.is_symlink() or not state_dir.is_dir():
            raise RuntimeError("State directory must be a real directory")
        if state_dir.stat().st_uid != os.getuid():
            raise RuntimeError("State directory belongs to another user")
        if state_dir.stat().st_mode & 0o077:
            if state_dir.name != "ParaShoot":
                raise RuntimeError("Use a new or private state directory with mode 0700")
            os.chmod(state_dir, 0o700)
        try:
            fd = os.open(token_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(secrets.token_hex(32) + "\n")
    try:
        fd = os.open(token_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise RuntimeError("Cannot read service token; start the speech service first") from e
    with os.fdopen(fd, "r", encoding="ascii") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise RuntimeError("Unsafe token permissions; keep the token a user-owned 0600 regular file")
        token = f.read(128).strip()
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise RuntimeError("Invalid service token")
    return token


class Metrics:
    """Bounded local JSONL metadata only; no input text or executable arguments."""
    def __init__(self, path: Optional[Path]):
        self.path = path
        self.lock = threading.Lock()
        self.enabled = bool(path)

    def emit(self, event, job=None, **fields):
        if not self.path:
            return
        record = {"event": event, "timestamp": utc_timestamp(), **fields}
        if job is not None:
            record.update(job.public())
        try:
            with self.lock:
                # Private, bounded telemetry. A symlink is treated as unsafe.
                if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
                    raise OSError("metrics path must be a regular file")
                if self.path.exists() and self.path.stat().st_size >= METRICS_LIMIT:
                    self.path.replace(self.path.with_suffix(".previous.jsonl"))
                fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    info = os.fstat(f.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                        raise OSError("insecure metrics file")
                    os.fchmod(f.fileno(), 0o600)
                    f.write(json.dumps(record, separators=(",", ":")) + "\n")
        except OSError:
            # Telemetry must not prevent speech.
            self.enabled = False
            self.path = None


@dataclasses.dataclass
class Job:
    kind: str
    backend: str
    language: str
    rate: float
    chars: int
    text: str = dataclasses.field(repr=False)
    voice: str | None = dataclasses.field(default=None, repr=False)
    id: str = dataclasses.field(default_factory=lambda: uuid.uuid4().hex)
    state: str = "queued"
    created_at: str = dataclasses.field(default_factory=utc_timestamp)
    created_monotonic: float = dataclasses.field(default_factory=time.monotonic, repr=False)
    started_at: str | None = None
    finished_at: str | None = None
    started_monotonic: float | None = dataclasses.field(default=None, repr=False)
    finished_monotonic: float | None = dataclasses.field(default=None, repr=False)
    cancel_monotonic: float | None = dataclasses.field(default=None, repr=False)
    cancel: threading.Event = dataclasses.field(default_factory=threading.Event, repr=False)
    first_ready_ms: float | None = None
    first_play_ms: float | None = None
    error_code: str | None = None

    def public(self):
        # A whitelist keeps arbitrary speech, voice labels, and private process data out.
        return {
            "id": self.id,
            "kind": self.kind,
            "backend": self.backend,
            "language": self.language,
            "rate": self.rate,
            "state": self.state,
            "chars": self.chars,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "queue_ms": elapsed_ms(self.created_monotonic, self.started_monotonic)
                        if self.started_monotonic is not None else None,
            "first_ready_ms": self.first_ready_ms,
            "first_play_ms": self.first_play_ms,
            "backend_wall_ms": elapsed_ms(self.started_monotonic, self.finished_monotonic)
                               if self.finished_monotonic is not None else None,
            "cancel_ms": elapsed_ms(self.cancel_monotonic, self.finished_monotonic)
                         if self.finished_monotonic is not None else None,
            "error_code": self.error_code,
        }


def validate_settings(patch):
    if not isinstance(patch, dict) or set(patch) - {"default_backend", "language", "rate"}:
        raise RequestError(400, "invalid_fields")
    if patch.get("default_backend", "native") not in BACKENDS:
        raise RequestError(400, "unknown_backend")
    if patch.get("language", "auto") not in LANGUAGES:
        raise RequestError(400, "invalid_language")
    rate = patch.get("rate", 1.0)
    if type(rate) not in (int, float) or not 0.7 <= rate <= 1.5:
        raise RequestError(400, "invalid_rate")


def read_settings(path: Path | None):
    defaults = {"default_backend": "native", "language": "auto", "rate": 1.0}
    if path is None:
        return defaults
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Invalid settings file")
            data = json.loads(stream.read(4096))
        validate_settings(data)
        return {**defaults, **data}
    except FileNotFoundError:
        return defaults
    except (ValueError, RequestError, OSError, RecursionError) as exc:
        raise RuntimeError("Repair or move settings.json and try again") from exc


def save_settings(path, settings):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
            tmp = Path(f.name)
            json.dump(settings, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        raise RequestError(500, "settings_write_failed") from exc
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


class SpeechQueue:
    """Jobs execute sequentially. One interrupt atomically supersedes all older speech."""
    def __init__(self, engines, metrics, settings_path=None, max_queue=MAX_QUEUE, timeout=JOB_TIMEOUT):
        self.engines = engines
        self.metrics = metrics
        self.settings_path = settings_path
        # Direct clients can use the API at startup. Skydive separately opts in
        # through its narration instructions. Session state never goes to disk.
        self.enabled = True
        self.saved_settings = read_settings(settings_path)
        self.settings = self.saved_settings.copy()
        # A standard build can replace a full build. Keep the user's saved
        # preference intact while a previously selected worker is absent.
        selected = self.settings["default_backend"]
        if selected != "native":
            capabilities = engines.status()
            if (not capabilities.get(selected, {}).get("available")
                    and capabilities.get("native", {}).get("available")):
                self.settings["default_backend"] = "native"
        self.max_queue = max_queue
        self.timeout = timeout
        self.cv = threading.Condition()
        self.waiting = collections.deque()
        self.recent = collections.OrderedDict()
        self.active = None
        self.closing = False
        self._release_targets = set()
        self._releasing = False
        self.worker = threading.Thread(target=self._work, name="speech-worker", daemon=True)
        self.worker.start()

    def _available(self, backend):
        if not self.engines.status().get(backend, {}).get("available"):
            raise RequestError(503, "backend_unavailable")

    def submit(self, body, kind="speak"):
        supported = {"backend"} if kind == "warm" else {
            "backend", "language", "rate", "voice", "text", "interrupt"
        }
        if set(body) - supported or type(body.get("interrupt", False)) is not bool:
            raise RequestError(400, "invalid_fields")
        text = body.get("text", "")
        if kind == "speak":
            if not isinstance(text, str):
                raise RequestError(400, "invalid_text")
            text = text.strip()
            if not text or len(text) > MAX_CHARS or any(ord(c) < 32 and c not in "\t\n\r" for c in text):
                raise RequestError(400, "invalid_text")
            try:
                text.encode("utf-8", errors="strict")
            except UnicodeEncodeError:
                raise RequestError(400, "invalid_text") from None
        voice = body.get("voice")
        if voice is not None and (not isinstance(voice, str) or
                                  not re.fullmatch(r"[\w][\w .()'-]{0,79}", voice)):
            raise RequestError(400, "invalid_voice")
        with self.cv:
            if self.closing:
                raise RequestError(503, "shutting_down")
            if not self.enabled:
                raise RequestError(409, "speech_disabled")
            options = {k: body.get("backend" if k == "default_backend" else k, v)
                       for k, v in self.settings.items()}
            validate_settings(options)
            backend = options["default_backend"]
            self._available(backend)
            if body.get("interrupt"):
                self.cancel(all_=True)
            if len(self.waiting) >= self.max_queue:
                raise RequestError(429, "queue_full")
            job = Job(kind, backend, options["language"], float(options["rate"]), len(text), text, voice)
            self.waiting.append(job)
            self.metrics.emit("accepted", job)
            self.cv.notify()
            return job.public()

    def _schedule_release(self):
        # Caller holds cv. The queue worker owns all model operations, including
        # teardown. Never wait on an engine lock here: speech events need cv.
        self._release_targets.add(self.settings["default_backend"] if self.enabled else None)
        self.cv.notify_all()

    def session(self, body):
        """Atomically clear the prior narration and choose an in-memory voice policy."""
        if (type(body.get("enabled")) is not bool
                or set(body) - {"enabled", "backend"}
                or (not body["enabled"] and "backend" in body)):
            raise RequestError(400, "invalid_fields")
        backend = body.get("backend", "native")
        if backend not in BACKENDS:
            raise RequestError(400, "unknown_backend")
        with self.cv:
            if self.closing:
                raise RequestError(503, "shutting_down")
            self.enabled = False
            affected = self.cancel(all_=True)
            self.settings = self.saved_settings.copy()
            try:
                if body["enabled"]:
                    # An unavailable selection leaves the service muted.
                    self._available(backend)
                    self.settings = {"default_backend": backend, "language": "auto", "rate": 1.0}
                    self.enabled = True
            finally:
                self._schedule_release()
            return {"ok": True, "enabled": self.enabled, "affected": affected, **self.settings}

    def configure(self, patch):
        if not patch:
            raise RequestError(400, "invalid_fields")
        validate_settings(patch)
        with self.cv:
            if self.closing:
                raise RequestError(503, "shutting_down")
            if "default_backend" in patch:
                self._available(patch["default_backend"])
            # Persist only explicitly edited fields. A session's temporary
            # backend or speed must not leak into the user's saved defaults.
            saved = {**self.saved_settings, **patch}
            if self.settings_path is not None:
                save_settings(self.settings_path, saved)
            self.saved_settings = saved
            if patch.get("default_backend", self.settings["default_backend"]) != self.settings["default_backend"]:
                # Queued jobs capture the old backend. Do not resurrect it
                # after the user switches, even during a blocked warm-up.
                self.cancel(all_=True)
            self.settings.update(patch)
            if "default_backend" in patch:
                self._schedule_release()
            return {"ok": True, "enabled": self.enabled, **self.settings}

    def status(self):
        with self.cv:
            backends = self.engines.status()
            return {
                "ok": True, "service": "parashoot", "service_pid": os.getpid(),
                "enabled": self.enabled, **self.settings, "backends": backends,
                "release_pending": self._releasing or bool(self._release_targets),
                "max_chars": MAX_CHARS, "max_queue": self.max_queue,
                "telemetry_enabled": self.metrics.enabled,
                "active": self.active.public() if self.active else None,
                "queued": [j.public() for j in self.waiting],
                "recent": [j.public() for j in self.recent.values()],
            }

    def get(self, identifier):
        with self.cv:
            if self.active and self.active.id == identifier:
                return self.active.public()
            if identifier in self.recent:
                return self.recent[identifier].public()
            for job in self.waiting:
                if job.id == identifier:
                    return job.public()
        raise RequestError(404, "job_not_found")

    def _finish(self, job, state, error_code=None):
        job.state, job.error_code = state, error_code
        job.text, job.voice = "", None
        job.finished_monotonic, job.finished_at = time.monotonic(), utc_timestamp()
        if self.active is job:
            self.active = None
        self.recent[job.id] = job
        if len(self.recent) > MAX_HISTORY:
            self.recent.popitem(last=False)
        self.metrics.emit(state, job)
        self.cv.notify_all()

    def cancel(self, id_=None, all_=False):
        if not all_ and (not isinstance(id_, str) or not re.fullmatch(r"[0-9a-f]{32}", id_)):
            raise RequestError(400, "invalid_job_id")
        with self.cv:
            affected = []
            job = self.active
            if job and (all_ or job.id == id_) and not job.cancel.is_set():
                self._stop(job)
                affected.append(job.id)
            for job in list(self.waiting):
                if all_ or job.id == id_:
                    self.waiting.remove(job)
                    job.cancel_monotonic = time.monotonic()
                    self._finish(job, "cancelled")
                    affected.append(job.id)
            return affected

    def _stop(self, job, timed_out=False):
        if self.active is job and not job.cancel.is_set():
            job.cancel_monotonic = time.monotonic()
            job.state = "cancelling"
            if timed_out:
                job.error_code = "backend_timeout"
            job.cancel.set()
            self.metrics.emit("cancel_requested", job)

    def _deadline(self, job):
        with self.cv:
            self._stop(job, timed_out=True)

    def _event(self, job, event):
        with self.cv:
            if self.active is not job or job.cancel.is_set():
                return
            if event == "audio_ready" and job.first_ready_ms is None:
                job.first_ready_ms = elapsed_ms(job.created_monotonic)
            elif event == "playback_started" and job.first_play_ms is None:
                job.first_play_ms = elapsed_ms(job.created_monotonic)
            else:
                return
            self.metrics.emit(event, job)

    def _work(self):
        temporary = None
        while True:
            with self.cv:
                # Check at dequeue time so a cancelled follow-up cannot strand
                # a model used for a temporary backend override.
                if temporary is not None:
                    if not self.waiting or self.waiting[0].backend != temporary:
                        self._schedule_release()
                    temporary = None
                self.cv.wait_for(lambda: self._release_targets or self.waiting or self.closing)
                if self.closing:
                    return
                # Never run a new job ahead of an unload. A worker may stay
                # resident only if *every* pending transition selected it.
                # Qwen -> Mac -> Qwen still retires the original process.
                release = bool(self._release_targets)
                if release:
                    selected = self._release_targets.pop() if len(self._release_targets) == 1 else None
                    self._release_targets.clear()
                    self._releasing = True
                else:
                    job = self.waiting.popleft()
                    self.active = job
                    job.state = "running"
                    job.started_at = utc_timestamp()
                    job.started_monotonic = time.monotonic()
                    self.metrics.emit("backend_started", job)
            if release:
                released = self.engines.release_inactive(selected)
                with self.cv:
                    self._releasing = False
                    if not released:
                        self._release_targets.add(None)
                        self.cv.wait_for(lambda: self.closing, timeout=.2)
                continue
            timer = threading.Timer(self.timeout, self._deadline, args=(job,))
            timer.daemon = True
            timer.start()
            error = None
            try:
                if job.kind == "warm":
                    self.engines.warm(job.backend, job.cancel)
                else:
                    self.engines.speak(job.text, job.backend, job.cancel,
                                       lambda event, job=job: self._event(job, event),
                                       language=job.language, rate=job.rate, voice=job.voice)
            except Exception as exc:
                # Never serialize exception strings or arbitrary speech as error metadata.
                error = getattr(exc, "code", "backend_error")
                if not isinstance(error, str) or error not in SAFE_ERRORS:
                    error = "backend_error"
            finally:
                timer.cancel()
            with self.cv:
                if job.backend != self.settings["default_backend"]:
                    temporary = job.backend
                if job.error_code == "backend_timeout":
                    self._finish(job, "timed_out", "backend_timeout")
                elif job.cancel.is_set() or error == "cancelled":
                    self._finish(job, "cancelled")
                elif error:
                    self._finish(job, "failed", error)
                else:
                    self._finish(job, "completed")

    def close(self):
        with self.cv:
            if self.closing:
                return
            self.closing = True
            self.cancel(all_=True)
            self.cv.notify_all()
        self.worker.join(timeout=5)
        self.engines.close()


class LocalServer(ThreadingHTTPServer):
    """Only loopback, bounded request concurrency and a short socket timeout."""
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port, queue, token):
        self.queue = queue
        self.token = token
        self.slots = threading.BoundedSemaphore(32)
        super().__init__((HOST, port), Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Do not expose request details, URLs, headers, or content in logs.
        pass


class Handler(BaseHTTPRequestHandler):
    server_version = "ParaShoot/1"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def setup(self):
        self.request.settimeout(5.0)
        super().setup()

    def log_message(self, *args):
        pass  # Never log paths, headers, request bodies or tokens.

    def reply(self, status, data):
        body = json.dumps(data, separators=(",", ":")).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def send_error(self, code, message=None, explain=None):
        self.reply(code, {"ok": False, "error": "invalid_http_request"})

    def auth(self):
        # Deny browser-originated requests; no CORS or unauthenticated endpoints.
        if self.headers.get("Origin") is not None:
            raise RequestError(403, "origin_not_allowed")
        if len(self.headers.get_all("Host") or []) != 1:
            raise RequestError(403, "host_not_allowed")
        if len(self.headers.get_all("Authorization") or []) != 1:
            raise RequestError(401, "unauthorized")
        host = self.headers.get("Host", "")
        port = self.server.server_address[1]
        if host not in (HOST, f"{HOST}:{port}", "localhost", f"localhost:{port}"):
            raise RequestError(403, "host_not_allowed")
        provided = self.headers.get("Authorization", "").encode("utf-8")
        if not hmac.compare_digest(provided, f"Bearer {self.server.token}".encode()):
            raise RequestError(401, "unauthorized")

    def body(self):
        if self.headers.get("Transfer-Encoding") is not None:
            raise RequestError(400, "transfer_encoding_not_supported")
        if len(self.headers.get_all("Content-Length") or []) != 1:
            raise RequestError(400, "content_length_required")
        try:
            length = int(self.headers["Content-Length"])
        except (TypeError, ValueError):
            raise RequestError(400, "invalid_content_length") from None
        if not 0 < length <= MAX_BODY:
            raise RequestError(413, "body_too_large_or_empty")
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "json_required")
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("short body")
            body = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError, TimeoutError):
            raise RequestError(400, "invalid_json") from None
        if not isinstance(body, dict):
            raise RequestError(400, "object_required")
        return body

    def route(self, method):
        self.auth()
        q = self.server.queue
        if method == "GET" and self.path == "/health":
            return 200, {"ok": True, "version": VERSION, "service": "parashoot"}
        if method == "GET" and self.path == "/status":
            return 200, q.status()
        if method == "GET" and re.fullmatch(r"/jobs/[0-9a-f]{32}", self.path):
            return 200, {"ok": True, "job": q.get(self.path.rsplit("/", 1)[1])}
        if method == "POST" and self.path in ("/speak", "/warm"):
            return 202, {"ok": True, "job": q.submit(self.body(), kind=self.path[1:])}
        if method == "POST" and self.path == "/cancel":
            b = self.body()
            if set(b) == {"all"} and b["all"] is True:
                affected = q.cancel(all_=True)
            elif set(b) == {"id"}:
                affected = q.cancel(id_=b["id"])
            else:
                raise RequestError(400, "invalid_fields")
            return 200, {"ok": True, "affected": affected}
        if method == "POST" and self.path == "/session":
            return 200, q.session(self.body())
        if method == "POST" and self.path == "/settings":
            b = self.body()
            return 200, q.configure(b)
        raise RequestError(404, "not_found")

    def dispatch(self, method):
        try:
            code, data = self.route(method)
        except RequestError as exc:
            code, data = exc.status, {"ok": False, "error": exc.code}
        except Exception:
            # No tracebacks that may accidentally retain submitted text.
            code, data = 500, {"ok": False, "error": "internal_error"}
        self.reply(code, data)

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_OPTIONS(self):
        self.reply(403, {"ok": False, "error": "origin_not_allowed"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", default=STATE_DIR, type=Path)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-telemetry", action="store_true")
    parser.add_argument("--warm", action="store_true", help="Preload the selected engine on startup")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Port must be between 1024 and 65535")
    if __package__:
        from .engines import Engines
    else:
        from engines import Engines
    state_dir = args.state_dir.expanduser().absolute()
    os.umask(0o077)
    try:
        token = secure_token(state_dir, create=True)
        fd = os.open(state_dir / "service.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except (RuntimeError, ValueError, OSError):
        print("Cannot initialize the private ParaShoot data directory.", file=sys.stderr)
        return 2
    with os.fdopen(fd, "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("A local service is already using this data directory.", file=sys.stderr)
            return 2
        metrics = Metrics(None if args.no_telemetry else state_dir / "service-metrics.jsonl")
        try:
            queue = SpeechQueue(Engines(state_dir), metrics, state_dir / "settings.json")
        except (RuntimeError, OSError):
            print("Cannot start ParaShoot. Check settings.json and local permissions.", file=sys.stderr)
            return 2
        try:
            server = LocalServer(args.port, queue, token)
        except OSError:
            queue.close()
            print("Cannot bind the local speech port. Check for a running instance.", file=sys.stderr)
            return 2

        def stop(_signum, _frame):
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        print(f"ParaShoot ready at http://{HOST}:{args.port} (authentication required)", flush=True)
        try:
            if args.warm:
                try:
                    queue.submit({}, "warm")
                except RequestError:
                    print("Selected engine unavailable for warm-up.", file=sys.stderr)
            server.serve_forever(poll_interval=0.2)
        finally:
            server.server_close()
            queue.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
