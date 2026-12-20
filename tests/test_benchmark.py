import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from contextlib import redirect_stdout, redirect_stderr
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import benchmark as b


def sample(n=1, **extra):
    return dict({"id": f"{n:032x}", "kind":"speak", "event":"completed", "state":"completed",
                 "backend":"kokoro", "language":"en", "queue_ms":2.5, "first_play_ms":302.01,
                 "first_ready_ms":295.54, "backend_wall_ms":1918.7}, **extra)


class DiagnosticsTests(unittest.TestCase):
    def test_export_drops_content_and_preserves_only_safe_metadata(self):
        raw = sample(text="secret", player="/Users/secret", first_play_ms=666.888,
                     error_code="private-message", language="private-lang", backend="private-name",
                     voice="secret", chars=48, started_at="2026", queue_ms="1234",
                     first_ready_ms=float("inf"), backend_wall_ms=True)
        safe = b.safe_job(raw)
        self.assertEqual(safe["error_code"], "other")
        self.assertEqual(safe["language"], "other")
        self.assertIsNone(safe["queue_ms"])
        self.assertIsNone(safe["first_ready_ms"])
        self.assertIsNone(safe["backend_wall_ms"])
        self.assertEqual(safe["first_play_ms"], 666.89)
        for text in ("private", "secret", raw["id"], "started_at", "chars"):
            self.assertNotIn(text, json.dumps(safe))

    def test_exclude_failed_from_latency_aggregate(self):
        records = [b.safe_job(sample()), b.safe_job(sample(2, state="failed", first_play_ms=6000)),
                   b.safe_job(sample(3, state="cancelled", cancel_ms=42))]
        self.assertEqual(b.summarize(records)["jobs"], 3)
        group = b.summarize(records)["timings"]["kokoro/en/session"]
        self.assertEqual(group["first_play_ms"]["n"], 1)
        self.assertEqual(group["first_play_ms"]["median"], 302.01)
        self.assertEqual(group["cancel_ms"]["n"], 1)

    def test_percentiles(self):
        self.assertIsNone(b.stats([])["max"])
        self.assertEqual(b.stats([None, 5, 6])["median"], 5.5)
        self.assertIsNone(b.stats(range(19))["p95"])
        self.assertEqual(b.stats(range(1, 21))["p95"], 19)

    def test_watch_ignores_existing_jobs_and_deduplicates(self):
        base = dict(service_pid=900, active=sample(1), queued=[sample(2)], recent=[sample(3)])
        client = Mock()
        client.request.return_value = dict(
            service_pid=900, recent=[sample(1), sample(2), sample(3), sample(4), sample(4),
                                     sample(5, kind="warm"), sample(6, state="failed")])
        jobs = []
        b.observe(client, base, jobs, 0)
        self.assertEqual([j["state"] for j in jobs], ["completed", "failed"])
        client.request.assert_called_once_with("/status")

    def test_watch_detects_restart(self):
        client = Mock()
        client.request.return_value = {"service_pid": 900}
        with self.assertRaisesRegex(b.DiagnosticError, "restarted"):
            b.observe(client, dict(service_pid=800), [], 0)

    def test_strict_export_path_and_shape(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            log = root / "service-metrics.jsonl"
            with log.open("w") as f:
                f.write("bad data\n")
                for record in (sample(1), sample(2, event="playback_started"),
                               sample(3, text="hidden", error_code="private", first_play_ms=500.1),
                               sample(4, kind="warm")):
                    f.write(json.dumps(record)+"\n")
            log.chmod(0o600)
            out = root / "results.json"
            args = ["--state-dir", str(root), "export", "--limit", "1", "--out", str(out)]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(b.main(args), 0)
                self.assertEqual(b.main(args), 1)
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            doc = out.read_text()
            self.assertNotIn("hidden", doc)
            self.assertNotIn("private", doc)
            self.assertEqual(json.loads(doc)["records"][0]["first_play_ms"], 500.1)
            self.assertEqual(json.loads(doc)["summary"]["jobs"], 1)
            log.chmod(0o644)
            with self.assertRaisesRegex(b.DiagnosticError, "unsafe_file"):
                b.export_recent(log, 1)

    def test_active_mode_requires_explicit_consent(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            b.main(["run"])

    def test_trials_use_fixed_english_hebrew_and_mixed_text(self):
        client = Mock()
        client.request.side_effect = lambda path, payload=None: (
            {"job":sample(1)} if path != "/status" else {"queued":[], "active":None})
        jobs = []
        with redirect_stdout(io.StringIO()):
            b.run_trials(client, jobs, "native", 1)
        requests = [call.args[1] for call in client.request.call_args_list if call.args[0] == "/speak"]
        self.assertEqual([r["language"] for r in requests], ["en", "he", "auto", "auto"])
        self.assertEqual(len(jobs), 4)
        self.assertFalse(any("text" in j for j in jobs))

    def test_http_queue_and_export_with_fake_engine(self):
        from service import voice_server as server

        class FakeSpeech:
            def status(self):
                return {"native": {"available": True, "warm": True}}
            def speak(self, text, engine, cancel, on_event, **kwargs):
                on_event("audio_ready")
                on_event("playback_started")
            def release_inactive(self, selected):
                return True
            def close(self):
                pass

        with TemporaryDirectory() as folder:
            root = Path(folder)
            metrics_path = root / "service-metrics.jsonl"
            queue = server.SpeechQueue(FakeSpeech(), server.Metrics(metrics_path))
            local = server.LocalServer(0, queue, server.secure_token(root, create=True))
            worker = threading.Thread(target=local.serve_forever, daemon=True)
            worker.start()
            try:
                with redirect_stdout(io.StringIO()):
                    code = b.main(["--state-dir", folder, "--port", str(local.server_port),
                                   "run", "--play", "--out", str(root / "report.json")])
                self.assertEqual(code, 0)
                report = (root / "report.json").read_text()
                self.assertEqual(json.loads(report)["summary"]["jobs"], 4)
                self.assertEqual(len(b.export_recent(metrics_path, 50)), 4)
                for phrase in b.SAMPLES.values():
                    self.assertNotIn(phrase, report)
                self.assertNotIn("service-token", report)
                self.assertNotIn(folder, report)
            finally:
                local.shutdown()
                local.server_close()
                queue.close()
                worker.join(2)

    def test_only_server_process_family_counted(self):
        with patch.object(b.subprocess, "run", return_value=Mock(stdout=(
                "81 1 20.0 10240\n82 81 15.5 4096\n83 82 10.2 2048\n95 1 9 4096\n"))):
            self.assertEqual(b.process_sample(81), (45.7, 16.0))
            self.assertIsNone(b.process_sample(85))


if __name__ == "__main__":
    unittest.main()
