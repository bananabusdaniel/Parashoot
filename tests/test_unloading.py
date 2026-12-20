"""Real subprocess lifetime checks with tiny stand-ins for weights and audio."""
import os
import select
import sys
import threading
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from service import engines
from service.voice_server import LocalServer, Metrics, RequestError, SpeechQueue, secure_token


# Record the *actual* PID before sending the first response. A child left alive,
# including an unreaped zombie, must fail the test even if status says "cold".
HELPER = """#!/usr/bin/env python3
import json, os, signal, sys, time
from pathlib import Path

root = Path(__file__).parent
if sys.argv[1] == '-v':
    sys.stdin.buffer.read()
    Path(sys.argv[sys.argv.index('-o') + 1]).write_bytes(bytes(64))
    (root / 'native-used').touch()
elif sys.argv[1] in ('qwen', 'kokoro'):
    if (root / 'ignore-term').exists():
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    for process in root.glob('*.pid'):
        try:
            os.kill(int(process.name.split('.')[1]), 0)
        except ProcessLookupError:
            continue
        (root / 'overlap').touch()
    for line in sys.stdin.buffer:
        request = json.loads(line)
        (root / f'{sys.argv[1]}.{os.getpid()}.pid').touch()
        if (root / 'hold-synthesis').exists():
            time.sleep(7)
        if request['file']:
            Path(request['file']).write_bytes(bytes(64))
        print('ok', flush=True)
else:
    (root / 'playing').touch()
    if (root / 'hold-playback').exists():
        time.sleep(7)
"""


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class UnloadingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="Voice switches ")))
        helper = self.root / "stand-in"
        helper.write_text(HELPER)
        helper.chmod(0o700)
        self.enterContext(patch.dict(os.environ, {
            "PARASHOOT_QWEN_WORKER": str(helper),
            "PARASHOOT_KOKORO_WORKER": str(helper),
        }))
        self.enterContext(patch.multiple(engines, SAY=str(helper), PLAYER=str(helper)))
        self.enterContext(patch.object(engines, "_voices", return_value={"en": ["Alex"], "he": ["Carmit"]}))
        self.installed = {"qwen", "kokoro"}
        self.enterContext(patch.object(engines.model_assets, "present",
                                       side_effect=lambda name, state: name in self.installed))
        self.queue = SpeechQueue(engines.Engines(self.root), Metrics(None), timeout=5)
        self.addCleanup(self.queue.close)

    def wait(self, condition, description):
        deadline = time.monotonic() + 3
        while not condition():
            if time.monotonic() > deadline:
                self.fail(f"Timed out waiting for {description}. Queue: {self.queue.status()}")
            time.sleep(.01)

    def pids(self, engine):
        return {int(f.stem.split(".")[1]) for f in self.root.glob(engine + ".*.pid")}

    def finish(self, job, expected="completed"):
        self.wait(lambda: self.queue.get(job["id"])["state"] == expected, expected)

    def warm(self, engine):
        self.queue.configure({"default_backend": engine})
        self.finish(self.queue.submit({}, "warm"))
        live = {pid for pid in self.pids(engine) if alive(pid)}
        self.assertEqual(len(live), 1)
        pid = live.pop()
        backends = self.queue.status()["backends"]
        self.assertTrue(backends[engine]["warm"])
        for name, state in backends.items():
            self.assertEqual(state["worker_pid"], pid if name == engine else None)
        return pid

    def assert_unloaded(self, engine, pid):
        self.wait(lambda: not alive(pid), f"{engine} PID {pid} to exit")
        state = self.queue.status()["backends"][engine]
        self.assertFalse(state["warm"])
        self.assertIsNone(state["worker_pid"])

    def test_live_verifier_observes_exit_without_changing_session(self):
        qwen = self.warm("qwen")
        server = LocalServer(0, self.queue, secure_token(self.root, create=True))
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        cmd = [sys.executable, "-m", "service.voice_ctl", "--state-dir", str(self.root),
               "--port", str(server.server_port), "verify-unload", "--timeout", "5"]
        with subprocess.Popen(cmd, cwd=Path(__file__).resolve().parents[1],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as watch:
            try:
                self.assertTrue(select.select([watch.stdout], [], [], 4)[0])
                self.assertIn(f"Watching qwen PID {qwen}", watch.stdout.readline())
                self.assertTrue(alive(qwen))
                self.queue.configure({"default_backend": "native"})
                out, err = watch.communicate(timeout=5)
                self.assertEqual(watch.returncode, 0, err)
                self.assertIn(f"PASS. qwen PID {qwen} exited", out)
                self.assertEqual(self.queue.status()["default_backend"], "native")
            finally:
                if watch.poll() is None:
                    watch.kill()

    def test_temporary_engine_is_released_after_use(self):
        self.finish(self.queue.submit({"text": "One time", "backend": "qwen"}))
        pid, = self.pids("qwen")
        self.assert_unloaded("qwen", pid)
        self.assertEqual(self.queue.status()["default_backend"], "native")
        self.finish(self.queue.submit({"backend": "kokoro"}, "warm"))
        pid, = self.pids("kokoro")
        self.assert_unloaded("kokoro", pid)

    def test_menu_rejects_uninstalled_choice_without_losing_selected_engine(self):
        pid = self.warm("qwen")
        self.installed.remove("kokoro")
        with self.assertRaises(RequestError):
            self.queue.configure({"default_backend": "kokoro"})
        self.assertTrue(alive(pid))
        self.assertEqual(self.queue.status()["default_backend"], "qwen")

    def test_cancel_audio_only_keeps_ready_model_during_playback(self):
        pid = self.warm("qwen")
        (self.root / "hold-playback").touch()
        active = self.queue.submit({"text": "Keep my voice."})
        self.wait((self.root / "playing").exists, "player start")
        self.queue.cancel(all_=True)
        self.finish(active, "cancelled")
        self.assertEqual(self.warm("qwen"), pid)

    def test_menu_releases_previous_engine_before_next_request(self):
        qwen = self.warm("qwen")
        self.queue.configure({"default_backend": "kokoro"})
        self.assert_unloaded("qwen", qwen)
        kokoro = self.warm("kokoro")
        self.queue.configure({"default_backend": "native"})
        self.assert_unloaded("kokoro", kokoro)

    def test_replacement_waits_for_stubborn_worker_to_exit(self):
        # Keep an independent handle so we can inspect how the child exited.
        popen = subprocess.Popen
        children = {}

        def launch(*args, **kwargs):
            proc = popen(*args, **kwargs)
            children[proc.pid] = proc
            return proc

        (self.root / "ignore-term").touch()
        with patch.object(subprocess, "Popen", side_effect=launch):
            qwen = self.warm("qwen")
        (self.root / "ignore-term").unlink()
        self.queue.session({"enabled": True, "backend": "kokoro"})
        self.finish(self.queue.submit({}, "warm"))
        self.assert_unloaded("qwen", qwen)
        self.assertEqual(children[qwen].returncode, -signal.SIGKILL)
        self.assertTrue(self.queue.status()["backends"]["kokoro"]["warm"])
        self.assertFalse((self.root / "overlap").exists())

    def test_reset_and_off_release_idle_workers(self):
        qwen = self.warm("qwen")
        self.queue.session({"enabled": True})  # /ps on resets to native
        self.assert_unloaded("qwen", qwen)
        kokoro = self.warm("kokoro")
        self.queue.session({"enabled": False})
        self.assert_unloaded("kokoro", kokoro)

    def test_unavailable_session_mutes_and_releases_model(self):
        qwen = self.warm("qwen")
        self.installed.remove("kokoro")
        with self.assertRaises(RequestError) as error:
            self.queue.session({"enabled": True, "backend": "kokoro"})
        self.assertEqual(error.exception.code, "backend_unavailable")
        self.assertFalse(self.queue.status()["enabled"])
        self.assert_unloaded("qwen", qwen)

    def test_same_selection_settings_and_hebrew_keep_one_warm_pid(self):
        qwen = self.warm("qwen")
        self.queue.session({"enabled": True, "backend": "qwen"})
        self.queue.configure({"language": "he", "rate": 1.2})
        self.finish(self.queue.submit({"text": "שלום"}))
        self.assertTrue((self.root / "native-used").exists())
        self.queue.configure({"language": "auto"})
        self.finish(self.queue.submit({"text": "Hello. שלום. Ready."}))
        self.assertEqual(self.warm("qwen"), qwen)
        self.assertEqual(self.pids("qwen"), {qwen})

    def test_switch_during_playback_cancels_old_queue_without_reloading_it(self):
        qwen = self.warm("qwen")
        (self.root / "hold-playback").touch()
        active = self.queue.submit({"text": "Current message."})
        self.wait((self.root / "playing").exists, "player start")
        stale = self.queue.submit({"text": "Queued message."})
        self.queue.configure({"default_backend": "native"})
        self.finish(active, "cancelled")
        self.finish(stale, "cancelled")
        self.assert_unloaded("qwen", qwen)
        self.assertEqual(self.pids("qwen"), {qwen})

    def test_switch_during_warmup_and_rapid_reselection(self):
        (self.root / "hold-synthesis").touch()
        self.queue.configure({"default_backend": "kokoro"})
        loading = self.queue.submit({}, "warm")
        self.wait(lambda: self.pids("kokoro"), "Kokoro startup")
        kokoro, = self.pids("kokoro")
        self.queue.configure({"default_backend": "qwen"})
        self.finish(loading, "cancelled")
        self.assert_unloaded("kokoro", kokoro)
        (self.root / "hold-synthesis").unlink()
        first = self.warm("qwen")
        for selection in ("kokoro", "native", "kokoro", "qwen"):
            self.queue.session({"enabled": True, "backend": selection})
        self.assert_unloaded("qwen", first)
        final = self.warm("qwen")
        self.assertEqual({pid for pid in self.pids("qwen") | self.pids("kokoro") if alive(pid)}, {final})


if __name__ == "__main__":
    unittest.main()
