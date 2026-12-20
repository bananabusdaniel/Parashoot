"""Portable contract checks for the macOS bundles. No audio, models, or macOS SDK."""
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from service import entry, engines  # noqa: E402


class PackagingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ParaShoot build ")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.app = self.home / "ParaShoot.app"
        self.resources = self.app / "Contents" / "Resources"
        self.resources.mkdir(parents=True)
        shutil.copyfile(ROOT / "instructions/Skydive.md", self.resources / "Skydive.md")
        shutil.copyfile(ROOT / "instructions/parashoot-voice/SKILL.md", self.resources / "SKILL.md")
        self.service = self.helper("Service")
        # Run the real entry point in a subprocess from an unrelated directory.
        # These scripts stand in for the executables created by PyInstaller.
        self.shim(self.service, """
            import runpy
            runpy.run_module('service.entry', run_name='__main__')
        """)

    def helper(self, suffix):
        name = "ParaShoot" + suffix
        return self.app / "Contents" / "Helpers" / (name + ".app") / "Contents" / "MacOS" / name

    @staticmethod
    def shim(path, source):
        path.parent.mkdir(parents=True, exist_ok=True)
        code = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "sys.argv = sys.argv[1:]\n"
            "sys.executable = sys.argv[0]\n"
            "sys.frozen = True\n"
        ) + textwrap.dedent(source)
        path.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, "-I", "-c", code])
                        + ' "$0" "$@"\n')
        path.chmod(0o700)

    def launch(self, *args):
        env = dict(os.environ, HOME=str(self.home))
        env.pop("PYTHONOPTIMIZE", None)
        return subprocess.run(args, cwd=self.home, env=env, capture_output=True, text=True, timeout=80)

    def smoke(self, flavor):
        return self.launch(sys.executable, "-I", ROOT / "packaging/smoke.py", self.app, flavor)

    def test_standard_and_full_can_launch_service_and_diagnostics(self):
        for flavor in ("standard", "full"):
            with self.subTest(flavor=flavor):
                if flavor == "full":
                    for suffix in ("Kokoro", "Qwen"):
                        self.shim(self.helper(suffix), f"""
                            assert sys.argv[1:] == ['--check-runtime', {suffix.lower()!r}]
                        """)
                result = self.smoke(flavor)
                self.assertEqual(result.returncode, 0, result.stderr)
                # The smoke tester passes a temporary state directory to the service.
                self.assertFalse((self.home / "Library/Application Support/ParaShoot").exists())

    def test_reject_missing_worker_or_unintended_packaged_dependency(self):
        self.assertNotEqual(self.smoke("full").returncode, 0)
        self.shim(self.helper("Kokoro"), "raise SystemExit(1)")
        self.assertNotEqual(self.smoke("standard").returncode, 0)

    def test_frozen_app_resolves_only_its_own_executable_workers(self):
        k, q = self.helper("Kokoro"), self.helper("Qwen")
        self.shim(k, "raise SystemExit(1)")
        self.shim(q, "raise SystemExit(1)")
        q.chmod(0o600)
        with patch.dict(os.environ, {"PARASHOOT_KOKORO_WORKER": "/unexpected",
                                     "PARASHOOT_QWEN_WORKER": "/unexpected"}), \
                patch.object(sys, "executable", str(self.service)), \
                patch.object(sys, "frozen", True, create=True), \
                patch.object(engines, "_voices", return_value={"en": [], "he": []}):
            entry.configure_app_workers()
            engine = engines.Engines(self.home)
            self.addCleanup(engine.close)
            self.assertEqual(engine._command("kokoro"), [str(k), "kokoro", str(self.home / "models/kokoro")])
            self.assertIsNone(engine._command("qwen"))
            self.assertNotIn("PARASHOOT_QWEN_WORKER", os.environ)
            k.unlink()
            q.chmod(0o700)
            entry.configure_app_workers()
            self.assertIsNone(engine._command("kokoro"))
            self.assertEqual(engine._command("qwen"), [str(q), "qwen", str(self.home / "models/qwen")])

    def test_status_reasons_match_native_mac_when_player_exists(self):
        # Validate Apple's packaged smoke check even on platforms lacking afplay.
        with patch.dict(os.environ), patch.object(sys, "executable", str(self.service)), \
                patch.object(sys, "frozen", True, create=True), \
                patch.object(engines, "PLAYER", str(self.service)), \
                patch.object(engines, "_voices", return_value={"en": [], "he": []}):
            engine = engines.Engines(self.home)
            self.addCleanup(engine.close)
            for flavor in ("standard", "full"):
                if flavor == "full":
                    for name in ("Kokoro", "Qwen"):
                        self.shim(self.helper(name), "raise SystemExit(1)")
                entry.configure_app_workers()
                status = engine.status()
                for name in ("kokoro", "qwen"):
                    self.assertFalse(status[name]["available"])
                    expected = "model_missing" if flavor == "full" else "runtime_missing"
                    self.assertEqual(status[name]["reason"], expected)

    def test_worker_protocol_uses_separate_channel_for_progress(self):
        # Exercise the real worker framing with tiny stand-ins for neural inference.
        worker = self.helper("Kokoro")
        self.shim(worker, """
            from service import worker
            def load(engine, folder):
                assert engine == 'kokoro'
                print("Dependency progress at load", flush=True)
                return "model"
            def render(engine, model, req):
                print("Dependency progress at inference", flush=True)
                if req['text'] != "test":
                    raise ValueError()
            worker.load, worker.render = load, render
            worker.main()
        """)
        child = subprocess.run(
            [worker, "kokoro", str(self.home / "models/kokoro")], cwd=self.home,
            capture_output=True, text=True, timeout=10,
            input='{"text":"test"}\n{"text":"broken"}\n{"text":"test"}\n',
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(child.stdout.splitlines(), ["ok", "error", "ok"])
        self.assertIn("Dependency progress at load", child.stderr)

    def test_service_diagnostics_export_via_menu_arguments(self):
        state = self.home / "Library/Application Support/ParaShoot"
        state.mkdir(parents=True, mode=0o700)
        metrics = state / "service-metrics.jsonl"
        metrics.write_text(json.dumps({
            "id": "a" * 32, "kind": "speak", "event": "completed", "state": "completed",
            "language": "he", "backend": "native", "first_play_ms": 213.9,
            "text": "private canary",
        }) + "\n")
        metrics.chmod(0o600)
        out = state / "reports" / "smoke.json"
        result = self.launch(self.service, "diagnostics", "export", "--limit", "50", "--out", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("private canary", out.read_text())
        self.assertEqual(json.loads(out.read_text())["records"][0]["first_play_ms"], 213.9)

    def test_menu_bar_plist_and_resource_contract(self):
        with (ROOT / "packaging/Info.plist").open("rb") as f:
            info = plistlib.load(f)
        self.assertEqual(info["CFBundlePackageType"], "APPL")
        self.assertEqual(info["CFBundleExecutable"], self.app.stem)
        self.assertEqual(info["CFBundleIconFile"], self.app.stem + ".icns")
        self.assertEqual(info["CFBundleIdentifier"], "com.parashoot.voice")
        self.assertIs(info["LSUIElement"], True)
        self.assertFalse(info["NSAppTransportSecurity"].get("NSAllowsArbitraryLoads", False))
        for resource in ("Skydive.md", "SKILL.md"):
            self.assertIn("ParaShoot", (self.resources / resource).read_text())


if __name__ == "__main__":
    unittest.main()
