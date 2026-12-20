import io
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from service import engines as e, model_assets as assets


VOICES = """Alex                  en_US    # Hello!
Samantha              en_US    # Hello!
Carmit                he_IL    # שלום
Eddy (English (UK))   en_GB    # Hi!
Thomas                fr_FR    # Bonjour
"""


class FakeEngines(e.Engines):
    def __init__(self, root):
        super().__init__(root)
        self._voices = e.parse_voices(VOICES)
        self.playing = threading.Event()
        self.prepared_second = threading.Event()
        self.playlist = []
        self.produced = []
        self.long = False
        self.paths = []

    def status(self):
        return {engine: {"available": True, "warm": True, "reason": None, "hebrew": True}
                for engine in e.ENGINES}

    def _generate(self, engine, phrase, path, voice, rate, stopped):
        self.paths.append(path)
        self.produced.append((engine, phrase.language, voice, phrase.text))
        path.write_text(phrase.text)
        if len(self.produced) == 2:
            self.prepared_second.set()

    def _play(self, path, speed, stopped, started):
        self.playing.set()
        self.playlist.append((path.read_text(), speed))
        started()
        if self.long:
            while not stopped():
                time.sleep(0.005)
        if len(self.playlist) == 1 and len(self.produced) > 0 and not stopped() and not self.single:
            if not self.prepared_second.wait(1):
                raise AssertionError("Producer failed to prepare next phrase during playback.")
        self.playing.clear()

    single = False


class TestEngines(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.eng = FakeEngines(self.root)
        self.addCleanup(self.eng.close)
        self.events = []
        self.cancel = threading.Event()

    def test_mixed_script_language_switches(self):
        self.eng.speak("We're ready. שמרתי היום 15 פריטים. Open PostHog.",
                       "kokoro", self.cancel, self.events.append)
        self.assertEqual([p[1] for p in self.eng.produced], ["en", "he", "en"])
        self.assertEqual(self.eng.produced[1][2], "Carmit")
        self.assertEqual(self.events, ["audio_ready", "playback_started"])
        self.assertEqual([x[0] for x in self.eng.playlist], [p[3] for p in self.eng.produced])
        self.assertTrue(all(not p.exists() for p in self.eng.paths))
        self.assertEqual([p.language for p in e.split_text("בדקתי PostHog עבורך.")], ["he", "en", "he"])

    def test_long_text_overlap_and_order(self):
        self.eng.speak("Count one. Count two. Count three. Count four.", "qwen", self.cancel,
                       self.events.append, rate=1.25)
        self.assertEqual(self.eng.playlist,
                         [(f"Count {i}.", 1.25) for i in ("one", "two", "three", "four")])
        self.assertEqual(self.events, ["audio_ready", "playback_started"])

    def test_missing_hebrew_no_partial_output(self):
        self.eng._voices["he"] = []
        with self.assertRaisesRegex(e.SpeechError, "hebrew_voice_missing"):
            self.eng.speak("English first. שלום לך.", "kokoro", self.cancel, self.events.append)
        self.assertFalse(self.eng.playlist)

    def test_native_voice_selection_and_control_escape(self):
        self.eng.single = True
        self.eng.speak("Hello [[rate 400]] world.", "native", self.cancel, self.events.append)
        self.assertEqual(self.eng.produced[0][2], "Samantha")
        self.assertNotIn("[[", self.eng.produced[0][3])
        self.assertIn("Eddy (English (UK))", self.eng._voices["en"])
        self.assertEqual([p.text for p in e.split_text("Dr. Cohen found 3.14 percent.")],
                         ["Dr. Cohen found 3.14 percent."])

    def test_invalid_engine_and_voice(self):
        with self.assertRaisesRegex(e.SpeechError, "unknown_engine"):
            self.eng.speak("text", "unknown", self.cancel, self.events.append)
        for kwargs, code in [({"voice": "no such voice"}, "invalid_voice"),
                             ({"rate": float("nan")}, "invalid_rate"),
                             ({"language": "other"}, "invalid_language")]:
            with self.assertRaisesRegex(e.SpeechError, code):
                self.eng.speak("text", "native", self.cancel, self.events.append, **kwargs)

    def test_cancel_during_playback_discards_prefetch(self):
        self.eng.long = True
        errors = []

        def run():
            try:
                self.eng.speak("One. Two. Three. Four. Five.", "native", self.cancel, self.events.append)
            except e.SpeechError as error:
                errors.append(error.code)
        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(self.eng.playing.wait(1))
        self.cancel.set()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, ["cancelled"])
        self.assertEqual(len(self.eng.playlist), 1)
        self.assertTrue(all(not p.exists() for p in self.eng.paths))

    def test_frozen_runtime_has_no_venv_fallback(self):
        runtime = self.root / "runtimes/kokoro/bin/python"
        runtime.parent.mkdir(parents=True)
        runtime.touch(mode=0o700)
        with patch.dict(os.environ, {"PARASHOOT_KOKORO_WORKER": ""}):
            self.assertIn(str(runtime), self.eng._command("kokoro"))
            with patch.object(e.sys, "frozen", True, create=True):
                self.assertIsNone(self.eng._command("kokoro"))

    def test_offline_worker_warm_reuse_and_cancel(self):
        # Isolated protocol test process. No neural dependency or network.
        helper = self.root / "dummy"
        helper.write_text("""#!/usr/bin/env python3
import sys, time, os, json
assert os.environ["HF_HUB_OFFLINE"] == "1"
for line in sys.stdin.buffer:
    data = json.loads(line)
    if data["text"] == "cancel":
        time.sleep(10)
    print("ok", flush=True)
""")
        helper.chmod(0o700)
        with patch.dict(os.environ, {"PARASHOOT_KOKORO_WORKER": str(helper)}):
            self.eng._neural("kokoro", "first", None, None, 1, self.cancel.is_set)
            worker = self.eng._worker
            self.eng._neural("kokoro", "second", None, None, 1, self.cancel.is_set)
            self.assertIs(worker, self.eng._worker)
            alarm = threading.Timer(.05, self.cancel.set)
            alarm.start()
            with self.assertRaisesRegex(e.SpeechError, "cancelled"):
                self.eng._neural("kokoro", "cancel", None, None, 1, self.cancel.is_set)
            alarm.join()
            self.assertIsNotNone(worker.poll())
            self.assertIsNone(self.eng._worker)

    def test_fails_closed_after_shutdown(self):
        self.eng.close()
        with self.assertRaisesRegex(e.SpeechError, "service_closed"):
            self.eng.speak("text", "native", self.cancel, self.events.append)


class TestModelAssets(unittest.TestCase):
    def test_installer_refuses_unknown_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(assets.AssetError, "unknown_engine"):
                assets.install_model("https://example.invalid", Path(tmp))

    def test_bad_digest_fails_without_promoting_partial_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(assets, "_opener") as op, \
                patch.dict(assets.MIN_BYTES, {"kokoro-v1.0.onnx": 1}), \
                patch.object(assets.shutil, "disk_usage") as usage:
            usage.return_value.free = 10_000_000_000
            data = io.BytesIO(b"corrupt")
            data.headers = {}
            op.return_value.open.return_value = data
            with self.assertRaisesRegex(assets.AssetError, "asset_digest_mismatch"):
                assets.install_model("kokoro", Path(tmp))
            self.assertFalse((Path(tmp) / "models/kokoro").exists())

    def test_no_download_if_complete(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(assets, "_opener") as opener:
            root = Path(tmp) / "models/kokoro"
            root.mkdir(parents=True)
            for name in assets.REQUIRED["kokoro"]:
                with (root / name).open("wb") as f:
                    f.truncate(assets.MIN_BYTES[name])
            assets.install_model("kokoro", Path(tmp))
            opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
