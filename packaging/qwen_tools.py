"""Prepare the private Qwen interpreter before pip reads MLX Audio metadata."""
from __future__ import annotations

import importlib.metadata
import subprocess
import sys


# pip vendors its own packaging parser. PyInstaller uses the separate package.
# Install both first, in a separate invocation from resolving mlx-audio.
TOOLS = {"pip": "26.3.1", "packaging": "26.3"}


def check_extras(parser) -> None:
    # MLX Audio 0.6.12 declares music and v2a extras. Older resolvers
    # interpreted v2a as version 2a0 and tried to parse 'music' as a version.
    marker = parser('extra == "v2a"')
    for extra in ("music", "tts", "", "v2a"):
        if marker.evaluate({"extra": extra}) != (extra == "v2a"):
            raise RuntimeError(f"Incorrect extra comparison in {parser.__module__}")


def verify() -> None:
    from pip._vendor.packaging.markers import Marker as PipMarker
    from packaging.markers import Marker

    for name, expected in TOOLS.items():
        actual = importlib.metadata.version(name)
        if actual != expected:
            raise RuntimeError(f"Expected {name} {expected}, found {actual}")
    check_extras(PipMarker)
    check_extras(Marker)
    versions = ", ".join(f"{name} {value}" for name, value in TOOLS.items())
    print(f"Qwen dependency check passed ({versions}).", flush=True)


def main() -> int:
    if sys.prefix == sys.base_prefix:
        raise SystemExit("Refusing to modify system Python. Use the private Qwen virtual environment.")
    print("Preparing the local Qwen build tools…", flush=True)
    command = [sys.executable, "-I", "-m", "pip", "--disable-pip-version-check", "install",
               "--no-user", "--only-binary=:all:", "--upgrade",
               *(f"{name}=={version}" for name, version in TOOLS.items())]
    # Only the subprocess imports pip before the upgrade. The checks below
    # therefore import fresh copies of both parsers.
    subprocess.run(command, check=True)
    verify()
    return 0


if __name__ == "__main__":
    sys.exit(main())
