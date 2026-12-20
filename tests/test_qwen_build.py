"""Offline regression tests for Qwen's resolver setup and the side-by-side build."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_tools", ROOT / "packaging/qwen_tools.py")
tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tools)


class BootstrapTests(unittest.TestCase):
    def test_never_installs_into_global_python(self):
        with patch.object(sys, "prefix", sys.base_prefix), patch.object(subprocess, "run") as run:
            with self.assertRaisesRegex(SystemExit, "system Python"):
                tools.main()
            run.assert_not_called()

    def test_installer_runs_separately_before_check(self):
        order = []
        def record(command, *, check):
            self.assertTrue(check)
            self.assertEqual(command[:4], [sys.executable, "-I", "-m", "pip"])
            self.assertIn("--no-user", command)
            self.assertIn("pip==26.3.1", command)
            self.assertIn("packaging==26.3", command)
            self.assertNotIn("mlx-audio", " ".join(command))
            order.append("install")
        with patch.object(sys, "prefix", "/fake-venv"), patch.object(subprocess, "run", record), \
                patch.object(tools, "verify", lambda: order.append("verify")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tools.main(), 0)
        self.assertEqual(order, ["install", "verify"])

    def test_legacy_music_error_blocks_the_build(self):
        calls = []
        class OldMarker:
            def __init__(self, expr):
                calls.append(expr)
            def evaluate(self, env):
                if env["extra"] == "music":
                    raise ValueError("Invalid version: 'music'")
                return env["extra"] == "v2a"
        with self.assertRaisesRegex(ValueError, "Invalid version: 'music'"):
            tools.check_extras(OldMarker)
        self.assertEqual(calls, ['extra == "v2a"'])

    def test_bootstrap_in_both_install_routes(self):
        for script in ("packaging/build.sh", "scripts/install-model.sh"):
            s = (ROOT / script).read_text()
            self.assertLess(s.index("packaging/qwen_tools.py"), s.index("-m pip install"))
        s = (ROOT / "packaging/build.sh").read_text()
        self.assertIn("qwen_tools.py", s.split("    qwen)")[1].split(";;")[0])
        self.assertLess(s.index("build_helper qwen"), s.index("build_helper kokoro"))


class SideBySideTests(unittest.TestCase):
    def dry_launch(self, exit_status):
        # In a scratch copy, simulate the macOS tools and the result of a build.
        # Nothing is compiled or opened. A failing pipeline must survive tee.
        with tempfile.TemporaryDirectory(prefix="Full upgrade ") as tmp:
            cwd = Path(tmp)
            (cwd / "packaging").mkdir()
            shutil.copy(ROOT / "packaging/Info.plist", cwd / "packaging")
            (cwd / "packaging/build.sh").write_text(
                'test "$1" = full || exit 20\n'
                'mkdir -p dist/full/ParaShoot.app/Contents\n'
                'cp packaging/Info.plist dist/full/ParaShoot.app/Contents/Info.plist\n'
                'echo "fixture check" >&2\n'
                f'exit {exit_status}\n')
            (cwd / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/first-run.sh", cwd / "scripts")
            for name, body in {
                "xcode-select": "exit 0",
                "xcrun": "exit 0",
                "uname": 'if [ "$1" = "-s" ]; then echo Darwin; else echo arm64; fi',
                "open": 'touch "unexpected launch"; exit 22',
            }.items():
                f = cwd / name
                f.write_text("#!/bin/bash\n" + body + "\n")
                f.chmod(0o700)
            env = dict(os.environ, PARASHOOT_PYTHON=sys.executable, PATH=tmp + ":" + os.environ["PATH"])
            result = subprocess.run(["bash", "scripts/first-run.sh", "full", "--build-only"],
                                    cwd=cwd, env=env, capture_output=True, text=True, timeout=15)
            self.assertFalse((cwd / "unexpected launch").exists())
            logs = list((cwd / "dist/full").glob("ParaShoot-build.*"))
            self.assertEqual(len(logs), 1, result.stderr)
            self.assertIn("fixture check", logs[0].read_text())
            return result

    def test_success_does_not_launch_or_replace_the_working_app(self):
        result = self.dry_launch(0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0.2.2 (full)", result.stdout)

    def test_build_failure_preserved_and_logged(self):
        result = self.dry_launch(7)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Build failed", result.stderr)
