#!/usr/bin/env python3
"""CLI for the local speech queue. Utterances are read from stdin, not argv."""
import argparse
import http.client
import json
import os
import sys
import time
from pathlib import Path
if __package__:
    from .voice_server import HOST, PORT, STATE_DIR, MAX_CHARS, BACKENDS, LANGUAGES, secure_token
else:
    from voice_server import HOST, PORT, STATE_DIR, MAX_CHARS, BACKENDS, LANGUAGES, secure_token


def request(method, path, state_dir, port, payload=None):
    token = secure_token(state_dir)
    connection = http.client.HTTPConnection(HOST, port, timeout=5)
    try:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Authorization": f"Bearer {token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = json.loads(response.read(1_048_576))
        return response.status, data
    finally:
        connection.close()


def _alive(pid):
    # Signal zero checks existence without sending any signal to the process.
    if type(pid) is not int or not 1 < pid < 2**31:
        raise ValueError("invalid worker PID")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def verify_unload(state_dir, port, timeout):
    """Read-only check of one manual switch, independent of the UI warm flag."""
    def snapshot():
        code, result = request("GET", "/status", state_dir, port)
        if code != 200 or result.get("service") != "parashoot":
            raise ValueError("status unavailable")
        return result

    initial = snapshot()
    before = initial["default_backend"]
    backend = initial["backends"][before]
    pid = backend.get("worker_pid")
    if "worker_pid" not in backend:
        print("Start ParaShoot 0.2.2 or newer.", file=sys.stderr)
        return 2
    if (not initial["enabled"] or not backend["warm"] or initial["release_pending"]
            or pid is None or not _alive(pid)):
        print("Select Qwen or Kokoro and wait for Loaded in the Voice engine menu.", file=sys.stderr)
        return 2
    print(f"Watching {before} PID {pid}. Switch to a different engine or turn ParaShoot off.",
          flush=True)
    deadline = time.monotonic() + timeout
    switched = False
    while time.monotonic() < deadline:
        time.sleep(.15)
        state = snapshot()
        if state["service_pid"] != initial["service_pid"]:
            print("Inconclusive. The speech service restarted.", file=sys.stderr)
            return 2
        selected = state["default_backend"] if state["enabled"] else "off"
        if selected != before and not switched:
            switched = True
            deadline = time.monotonic() + 8
        if selected == before and switched:
            print("Inconclusive. Keep the new selection until the check completes.", file=sys.stderr)
            return 2
        if not switched:
            if not _alive(pid):
                print("Inconclusive. The helper exited before a switch was observed.", file=sys.stderr)
                return 2
            continue
        inactive = [info["worker_pid"] for name, info in state["backends"].items()
                    if name != selected and info.get("worker_pid") is not None]
        if not state["release_pending"] and not inactive and not _alive(pid):
            print(f"PASS. {before} PID {pid} exited. Current selection: {selected}.")
            return 0
    if not switched:
        print("No switch observed. Run the check again.", file=sys.stderr)
        return 2
    print(f"Could not verify release of {before} PID {pid} within 8 seconds.", file=sys.stderr)
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=PORT, type=int)
    parser.add_argument("--state-dir", default=STATE_DIR, type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    speak = sub.add_parser("speak", help="Read speech from stdin and return on acceptance")
    speak.add_argument("--interrupt", action="store_true", help="Supersede active and pending speech")
    speak.add_argument("--voice", help="One-off voice override for the selected engine")
    warm = sub.add_parser("warm", help="Preload one installed engine")
    session = sub.add_parser("session", help="Start or mute an in-memory narration session")
    session.add_argument("mode", choices=("on", "off", *BACKENDS))
    config = sub.add_parser("settings", help="Persist defaults for future speech requests")
    for item in (warm, config, speak):
        item.add_argument("--backend", choices=BACKENDS)
    for item in (config, speak):
        item.add_argument("--language", choices=LANGUAGES)
        item.add_argument("--rate", type=float, help="Speaking speed factor from 0.7 to 1.5")
    check = sub.add_parser("verify-unload", help="Watch one manual engine switch without changing settings")
    check.add_argument("--timeout", type=int, default=90, help="Seconds to wait for the switch (5 to 600)")
    sub.add_parser("status", help="Show engine and queue metadata")
    sub.add_parser("health", help="Check if service is running")
    get = sub.add_parser("job", help="Show job metadata")
    get.add_argument("id")
    cancel = sub.add_parser("cancel", help="Stop queued or active speech")
    group = cancel.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true")
    group.add_argument("--id")
    args = parser.parse_args()
    if not (1024 <= args.port <= 65535):
        parser.error("Port must be between 1024 and 65535")
    cmd = args.command
    try:
        if cmd == "verify-unload":
            if not 5 <= args.timeout <= 600:
                parser.error("Timeout must be from 5 to 600 seconds")
            return verify_unload(args.state_dir.expanduser(), args.port, args.timeout)
        if cmd in ("speak", "warm", "settings"):
            payload = {k: getattr(args, k) for k in ("backend", "rate", "language", "voice")
                       if getattr(args, k, None) is not None}
            if cmd == "speak":
                if sys.stdin.isatty():
                    print("Type the utterance, then press Control-D to send.", file=sys.stderr)
                text = sys.stdin.read(MAX_CHARS + 1)
                if len(text) > MAX_CHARS:
                    parser.error("Utterance exceeds the character limit")
                payload.update(text=text, interrupt=args.interrupt)
            if cmd == "settings":
                if not payload:
                    parser.error("Specify an engine, language or speed")
                if "backend" in payload:
                    payload["default_backend"] = payload.pop("backend")
            endpoint = ("POST", "/" + cmd, payload)
        elif cmd == "session":
            payload = {"enabled": args.mode != "off"}
            if args.mode in BACKENDS:
                payload["backend"] = args.mode
            endpoint = ("POST", "/session", payload)
        elif cmd in ("status", "health"):
            endpoint = ("GET", "/" + cmd, None)
        elif cmd == "job":
            if not args.id.isascii() or not args.id.isalnum() or len(args.id) != 32:
                parser.error("Invalid job ID")
            endpoint = ("GET", "/jobs/" + args.id, None)
        else:
            endpoint = ("POST", "/cancel", {"all": True} if args.all else {"id": args.id})
        status, result = request(endpoint[0], endpoint[1], args.state_dir.expanduser(), args.port, endpoint[2])
        print(json.dumps(result, indent=2))
        return 0 if 200 <= status < 300 else 1
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, http.client.HTTPException):
        print("Cannot reach the authenticated local service. Check its port and data directory.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
