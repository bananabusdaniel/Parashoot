"""Check the speech bar, Markdown instructions and CLI speak the same protocol."""
import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from service import voice_ctl

ROOT = Path(__file__).resolve().parents[1]


class NarrationCommands(unittest.TestCase):
    def test_session_client_uses_only_allowed_backends(self):
        for mode, body in [
            ("on", {"enabled": True}),
            ("off", {"enabled": False}),
            ("native", {"enabled": True, "backend": "native"}),
            ("kokoro", {"enabled": True, "backend": "kokoro"}),
            ("qwen", {"enabled": True, "backend": "qwen"}),
        ]:
            with self.subTest(mode=mode), patch("sys.argv", ["ctl", "session", mode]), \
                    patch.object(voice_ctl, "request", return_value=(200, {"ok": True})) as send, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(voice_ctl.main(), 0)
                self.assertEqual(json.loads(output.getvalue()), {"ok": True})
                send.assert_called_once_with("POST", "/session", voice_ctl.STATE_DIR, voice_ctl.PORT, body)

    def test_wrong_engine_never_sent(self):
        with patch("sys.argv", ["ctl", "session", "missing"]), \
                patch.object(voice_ctl, "request") as send, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                voice_ctl.main()
            send.assert_not_called()

    def test_markdown_shortcuts_agree_with_speech_bar(self):
        short = (ROOT / "instructions/Skydive.md").read_text()
        self.assertLessEqual(len(short), 1500)
        skill = (ROOT / "instructions/parashoot-voice/SKILL.md").read_text()
        swift = (ROOT / "app/SpeechEntry.swift").read_text()
        self.assertTrue(skill.startswith("---\nname: parashoot-voice\n"))
        for text in (short, skill):
            for phrase in ("use parashoot", "use parashoot with x model", "turn on parashoot",
                           "turn off parashoot"):
                self.assertIn(phrase, text.lower())
            for mode in ("on", "off", "native", "kokoro", "qwen"):
                cmd = "/ps " + mode
                self.assertIn(cmd, text)
                self.assertIn('"' + cmd + '"', swift)
