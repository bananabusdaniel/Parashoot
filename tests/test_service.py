"""Queue integration tests with a loopback listener and a deterministic fake engine."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import voice_server as v, voice_ctl


class TestEngines:
    __test__ = False

    def __init__(self):
        self.calls = []
        self.busy = threading.Lock()
        self.warmed = False
        self.closed = False

    def status(self):
        return {name: {"available": name != "qwen", "warm": self.warmed, "hebrew": True, "reason": None}
                for name in v.BACKENDS}

    def warm(self, backend, cancel):
        self.warmed = True

    def speak(self, text, backend, cancel, emit, *, language="auto", voice=None, rate=1.0):
        if not self.busy.acquire(blocking=False):
            raise AssertionError("Concurrent speech detected")
        try:
            self.calls.append((backend, language, rate, voice))
            if text.startswith("fail"):
                error = ValueError("never log this secret")
                error.code = "sensitive_string"
                raise error
            if text.startswith("missing"):
                error = ValueError("private error message")
                error.code = "hebrew_voice_missing"
                raise error
            emit("audio_ready")
            emit("playback_started")
            emit("arbitrary secret")
            cancel.wait(30 if text.startswith("long") else .02)
        finally:
            self.busy.release()

    def release_inactive(self, selected):
        return True

    def close(self):
        self.closed = True


def await_state(q, identifier, states, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = q.get(identifier)
        if job["state"] in states:
            return job
        time.sleep(.005)
    raise AssertionError(f"Unexpected state: {q.get(identifier)['state']}")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "private"
        self.token = v.secure_token(self.state, create=True)
        self.metrics_path = self.state / "service-metrics.jsonl"
        self.settings_path = self.state / "settings.json"
        self.engines = TestEngines()
        self.q = v.SpeechQueue(self.engines, v.Metrics(self.metrics_path),
                               self.settings_path, max_queue=2, timeout=4)
        self.server = v.LocalServer(0, self.q, self.token)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": .01}, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.q.close()
        self.tmp.cleanup()

    def call(self, method, route, data=None, token=True, extra=None, raw=None):
        connection = http.client.HTTPConnection(v.HOST, self.port, timeout=4)
        try:
            headers = {}
            if token:
                headers["Authorization"] = "Bearer " + self.token
            if data is not None or raw is not None:
                headers["Content-Type"] = "application/json"
            if extra:
                headers.update(extra)
            body = raw if raw is not None else json.dumps(data).encode() if data is not None else None
            connection.request(method, route, body=body, headers=headers)
            r = connection.getresponse()
            return r.status, json.loads(r.read())
        finally:
            connection.close()

    def speak(self, text, **options):
        code, result = self.call("POST", "/speak", {"text": text, **options})
        self.assertEqual(202, code, result)
        return result["job"]["id"]

    def test_auth_origin_host_and_loopback(self):
        self.assertEqual("127.0.0.1", self.server.server_address[0])
        self.assertEqual(401, self.call("GET", "/health", token=False)[0])
        self.assertEqual(403, self.call("GET", "/health", extra={"Origin": "https://example.com"})[0])
        self.assertEqual(403, self.call("GET", "/health", extra={"Host": "example.com"})[0])
        self.assertEqual((200, {"ok": True, "version": 1, "service": "parashoot"}),
                         self.call("GET", "/health"))
        self.assertEqual(0o600, (self.state / "service-token").stat().st_mode & 0o777)
        os.chmod(self.state / "service-token", 0o644)
        with self.assertRaises(RuntimeError):
            v.secure_token(self.state)

    def test_serial_jobs_and_safe_metrics(self):
        canary = "CANARY-DO-NOT-LOG-817"
        j1 = self.speak(canary + " שלום", language="he", voice="native")
        j2 = self.speak("second job", backend="kokoro")
        a = await_state(self.q, j1, {"completed"})
        b = await_state(self.q, j2, {"completed"})
        self.assertLessEqual(a["finished_at"], b["started_at"])
        self.assertGreater(a["backend_wall_ms"], 0)
        self.assertGreater(b["queue_ms"], 0)
        self.assertGreaterEqual(b["first_play_ms"], b["first_ready_ms"])
        self.assertGreaterEqual(b["first_ready_ms"], b["queue_ms"])
        self.assertEqual(self.engines.calls[0], ("native", "he", 1.0, "native"))
        status = self.call("GET", "/status")[1]
        self.assertEqual(status["service_pid"], os.getpid())
        self.assertNotIn(canary, json.dumps(status))
        log = self.metrics_path.read_text()
        self.assertNotIn(canary, log)
        self.assertNotIn(self.token, log)
        self.assertNotIn("arbitrary secret", log)
        self.assertEqual(0o600, self.metrics_path.stat().st_mode & 0o777)
        self.assertIn('"backend_started"', log)
        self.assertEqual(a, self.call("GET", "/jobs/" + j1)[1]["job"])

    def test_queue_cap_cancel_and_recovery(self):
        j1 = self.speak("long job")
        await_state(self.q, j1, {"running"})
        j2 = self.speak("queued job")
        j3 = self.speak("queued another")
        self.assertEqual(429, self.call("POST", "/speak", {"text": "over cap"})[0])
        self.assertEqual([j2], self.call("POST", "/cancel", {"id": j2})[1]["affected"])
        self.assertEqual("cancelled", self.q.get(j2)["state"])
        self.assertIn(j1, self.call("POST", "/cancel", {"id": j1})[1]["affected"])
        finish = await_state(self.q, j1, {"cancelled"})
        self.assertIsNotNone(finish["cancel_ms"])
        await_state(self.q, j3, {"completed"})

    def test_supersede_requires_valid_message(self):
        current = self.speak("long")
        await_state(self.q, current, {"running"})
        waiting = self.speak("outdated")
        self.assertEqual(503, self.call("POST", "/speak", {"text": "bad", "backend": "qwen",
                                                           "interrupt": True})[0])
        self.assertEqual("running", self.q.get(current)["state"])
        newest = self.speak("newest", interrupt=True)
        await_state(self.q, current, {"cancelled"})
        await_state(self.q, waiting, {"cancelled"})
        await_state(self.q, newest, {"completed"})

    def test_error_allowlist_and_recovery(self):
        failed = await_state(self.q, self.speak("fail job"), {"failed"})
        self.assertEqual("backend_error", failed["error_code"])
        missing = await_state(self.q, self.speak("missing Hebrew voice"), {"failed"})
        self.assertEqual("hebrew_voice_missing", missing["error_code"])
        self.assertNotIn("sensitive_string", self.metrics_path.read_text())
        self.assertNotIn("private error message", self.metrics_path.read_text())
        self.q.timeout = .08
        job = await_state(self.q, self.speak("long job"), {"timed_out"})
        self.assertEqual("backend_timeout", job["error_code"])
        self.q.timeout = 4
        await_state(self.q, self.speak("after timeout"), {"completed"})

    def test_invalid_requests(self):
        for payload in ({"text": ""}, {"text": 9}, {"text": "x" * (v.MAX_CHARS + 1)},
                        {"text": "\x00a"}, {"text": "x", "backend": "invalid"},
                        {"text": "x", "backend": []}, {"text": "x", "unexpected": True},
                        {"text": "x", "interrupt": 1}, {"text": "x", "voice": "-unknown"},
                        {"text": "x", "language": "unsupported"}, {"text": "x", "rate": True},
                        {"text": "x", "rate": float("nan")}):
            self.assertEqual(400, self.call("POST", "/speak", payload)[0], payload)
        self.assertEqual(400, self.call("POST", "/speak", raw=b"{oops")[0])
        self.assertEqual(413, self.call("POST", "/speak", raw=b"x" * (v.MAX_BODY + 1))[0])
        self.assertEqual(503, self.call("POST", "/speak", {"text": "x", "backend": "qwen"})[0])
        self.assertEqual(400, self.call("POST", "/cancel", {})[0])

    def test_standard_after_full_keeps_voice_working(self):
        prefs = {"default_backend": "qwen", "rate": 1.3, "language": "auto"}
        v.save_settings(self.settings_path, prefs)
        q = v.SpeechQueue(TestEngines(), v.Metrics(None), self.settings_path)
        self.addCleanup(q.close)
        self.assertEqual(q.status()["default_backend"], "native")
        self.assertEqual(q.status()["rate"], 1.3)
        self.assertEqual(v.read_settings(self.settings_path), prefs)
        with self.assertRaises(v.RequestError):
            q.submit({"backend": "qwen", "text": "Hello"})

    def test_persisted_options_apply_to_new_jobs_only(self):
        first = self.speak("long")
        await_state(self.q, first, {"running"})
        queued = self.speak("pending")
        configured = {"default_backend": "kokoro", "language": "en", "rate": 1.4}
        self.assertEqual(200, self.call("POST", "/settings", configured)[0])
        self.assertEqual(configured, v.read_settings(self.settings_path))
        self.assertEqual(0o600, self.settings_path.stat().st_mode & 0o777)
        self.assertEqual("native", self.q.get(queued)["backend"])
        self.call("POST", "/cancel", {"all": True})
        await_state(self.q, self.speak("new default"), {"completed"})
        self.assertEqual(self.engines.calls[-1], ("kokoro", "en", 1.4, None))
        self.assertEqual(400, self.call("POST", "/settings", {"rate": 2})[0])
        self.assertEqual(503, self.call("POST", "/settings", {"default_backend": "qwen"})[0])
        self.assertEqual(configured, v.read_settings(self.settings_path))

    def test_cli_transport_and_warm(self):
        status, result = voice_ctl.request("POST", "/warm", self.state, self.port, {"backend": "kokoro"})
        self.assertEqual(202, status)
        await_state(self.q, result["job"]["id"], {"completed"})
        self.assertTrue(self.engines.warmed)
        args = ["ctl", "--port", str(self.port), "--state-dir", str(self.state), "speak", "--language", "he"]
        buf = io.StringIO()
        with patch.object(sys, "argv", args), patch.object(sys, "stdin", io.StringIO("טקסט לדוגמה")), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(0, voice_ctl.main())
        job = json.loads(buf.getvalue())["job"]
        self.assertEqual("he", job["language"])
        await_state(self.q, job["id"], {"completed"})

    def test_concurrent_submission(self):
        self.q.max_queue = 20
        with ThreadPoolExecutor(max_workers=5) as pool:
            ids = list(pool.map(lambda n: self.speak(f"queued {n}"), range(10)))
        results = [await_state(self.q, identifier, {"completed"}) for identifier in ids]
        self.assertEqual(10, len({j["id"] for j in results}))
        self.assertEqual(10, len(self.engines.calls))

    def test_symlink_failure_never_overwrites_target(self):
        path = self.state / "private-file"
        path.write_text("original")
        self.metrics_path.symlink_to(path)
        await_state(self.q, self.speak("can still speak"), {"completed"})
        self.assertFalse(self.q.metrics.enabled)
        self.assertEqual("original", path.read_text())

    def test_cli_service_round_trip_with_real_language_routing(self):
        from service import engines as engine
        # Use the real engine routing and first-event timestamps without generating audio.
        with patch.object(engine, "_voices", return_value={"en": ["Samantha"], "he": ["Carmit"]}), \
                patch.object(engine, "SAY", sys.executable), patch.object(engine, "PLAYER", sys.executable):
            real = engine.Engines(self.state)
            self.q.engines = real
            languages = []

            def generate(_, phrase, path, voice, rate, stopped):
                languages.append(phrase.language)
                path.write_bytes(b"empty fake audio")

            def play(path, speed, stopped, started):
                self.assertTrue(path.is_file())
                started()

            with patch.object(real, "_generate", side_effect=generate), patch.object(real, "_play", side_effect=play):
                response, body = voice_ctl.request("POST", "/speak", self.state, self.port,
                                                   {"text": "First. שלום. Last.", "language": "auto"})
                self.assertEqual(response, 202)
                result = await_state(self.q, body["job"]["id"], {"completed"})
                self.assertEqual(["en", "he", "en"], languages)
                self.assertIsNotNone(result["first_ready_ms"])
                self.assertIsNotNone(result["first_play_ms"])

    def test_session_override_and_partial_settings_do_not_leak(self):
        self.assertIs(self.call("GET", "/status")[1]["enabled"], True)
        saved = {"default_backend": "kokoro", "language": "he", "rate": 1.4}
        self.assertEqual(200, self.call("POST", "/settings", saved)[0])
        baseline = self.settings_path.read_bytes()
        code, result = self.call("POST", "/session", {"enabled": True})
        self.assertEqual(200, code)
        self.assertTrue(result["enabled"])
        self.assertEqual("native", result["default_backend"])
        self.assertEqual("auto", result["language"])
        self.assertEqual(1.0, result["rate"])
        self.assertEqual(baseline, self.settings_path.read_bytes())
        await_state(self.q, self.speak("temporary defaults"), {"completed"})
        self.assertEqual(("native", "auto", 1.0, None), self.engines.calls[-1])
        code, current = self.call("POST", "/settings", {"rate": 1.1})
        self.assertEqual(200, code)
        self.assertEqual("native", current["default_backend"])
        self.assertEqual("auto", current["language"])
        self.assertEqual(1.1, current["rate"])
        self.assertEqual({**saved, "rate": 1.1}, v.read_settings(self.settings_path))
        self.call("POST", "/session", {"enabled": False})
        self.assertEqual({**saved, "rate": 1.1}, v.read_settings(self.settings_path))
        self.assertEqual("kokoro", self.q.status()["default_backend"])

    def test_session_off_cancels_all_and_blocks_even_backend_overrides(self):
        active = self.speak("long active")
        await_state(self.q, active, {"running"})
        stale = self.speak("stale")
        code, result = self.call("POST", "/session", {"enabled": False})
        self.assertEqual(200, code)
        self.assertEqual({active, stale}, set(result["affected"]))
        self.assertFalse(result["enabled"])
        self.assertFalse(self.q.status()["enabled"])
        await_state(self.q, active, {"cancelled"})
        self.assertEqual("cancelled", self.q.get(stale)["state"])
        self.assertEqual(200, self.call("POST", "/settings", {"language": "en"})[0])
        for path, payload in [("/speak", {"text": "muted", "backend": "native", "interrupt": True}),
                              ("/warm", {"backend": "kokoro"})]:
            self.assertEqual((409, {"ok": False, "error": "speech_disabled"}),
                             self.call("POST", path, payload))
        self.assertEqual(200, self.call("POST", "/session", {"enabled": True, "backend": "kokoro"})[0])
        await_state(self.q, self.speak("resumed"), {"completed"})
        self.assertEqual(("kokoro", "auto", 1.0, None), self.engines.calls[-1])

    def test_session_unavailable_model_clears_stale_narration_and_mutes(self):
        active = self.speak("long active")
        await_state(self.q, active, {"running"})
        stale = self.speak("stale")
        self.assertEqual((503, {"ok": False, "error": "backend_unavailable"}),
                         self.call("POST", "/session", {"enabled": True, "backend": "qwen"}))
        await_state(self.q, active, {"cancelled"})
        self.assertEqual("cancelled", self.q.get(stale)["state"])
        self.assertFalse(self.q.status()["enabled"])
        self.assertEqual(409, self.call("POST", "/speak", {"text": "no fallback"})[0])
        self.assertFalse(self.settings_path.exists())

    def test_session_valid_switch_flushes_previous_speech_and_invalid_requests_do_nothing(self):
        active = self.speak("long active")
        await_state(self.q, active, {"running"})
        for payload in [{}, {"enabled": 1}, {"enabled": None}, {"enabled": "false"},
                        {"enabled": True, "backend": "other"}, {"enabled": True, "backend": []},
                        {"enabled": True, "rate": 1.2}, {"enabled": False, "backend": "native"}]:
            self.assertEqual(400, self.call("POST", "/session", payload)[0])
        self.assertEqual(401, self.call("POST", "/session", {"enabled": False}, token=False)[0])
        self.assertTrue(self.q.status()["enabled"])
        self.assertEqual("running", self.q.get(active)["state"])
        self.assertEqual(200, self.call("POST", "/session", {"enabled": True, "backend": "kokoro"})[0])
        await_state(self.q, active, {"cancelled"})
        await_state(self.q, self.speak("new model"), {"completed"})
        self.assertEqual("kokoro", self.engines.calls[-1][0])

    def test_shutdown(self):
        first = self.speak("long speech")
        await_state(self.q, first, {"running"})
        queued = self.speak("pending")
        self.q.close()
        self.assertEqual("cancelled", self.q.get(first)["state"])
        self.assertEqual("cancelled", self.q.get(queued)["state"])
        self.assertTrue(self.engines.closed)
        self.assertEqual(503, self.call("POST", "/speak", {"text": "after close"})[0])


if __name__ == "__main__":
    unittest.main()
