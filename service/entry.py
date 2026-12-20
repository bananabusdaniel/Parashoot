"""ParaShoot service executable, optional installer and diagnostic entry points."""
from __future__ import annotations

import multiprocessing
import os
import sys
from pathlib import Path


def configure_app_workers() -> None:
    if not getattr(sys, "frozen", False):
        return
    # Resolve only sibling helper bundles. Disregard caller-supplied worker
    # overrides in released builds, where all executables are signed together.
    helpers = Path(sys.executable).resolve().parents[3]
    for backend in ("kokoro", "qwen"):
        name = "ParaShoot" + backend.title()
        worker = helpers / f"{name}.app" / "Contents" / "MacOS" / name
        key = f"PARASHOOT_{backend.upper()}_WORKER"
        os.environ.pop(key, None)
        if worker.is_file() and os.access(worker, os.X_OK):
            os.environ[key] = str(worker)


def main():
    if __package__ in ("", None) and not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    configure_app_workers()
    if sys.argv[1:2] == ["diagnostics"]:
        from scripts import benchmark
        return benchmark.main(sys.argv[2:])
    if sys.argv[1:2] == ["install-model"]:
        if len(sys.argv) != 3 or sys.argv[2] not in {"kokoro", "qwen"}:
            return 2
        from service.model_assets import install_model
        try:
            install_model(sys.argv[2], Path.home() / "Library/Application Support/ParaShoot")
        except Exception:
            return 1
        return 0
    if sys.argv[1:2] == ["ctl"]:
        from service import voice_ctl
        sys.argv.pop(1)
        return voice_ctl.main()
    from service import voice_server
    return voice_server.main()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
