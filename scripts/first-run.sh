#!/bin/bash
# Build and open a development copy without writing to /Applications or changing login items.
set -euo pipefail
cd "$(dirname "$0")/.."
flavor="${1:-standard}"
mode="${2:-}"
if (( $# > 2 )) || [[ "$flavor" != standard && "$flavor" != full ]] || \
   [[ -n "$mode" && "$mode" != --build-only ]]; then
  echo "Usage: bash scripts/first-run.sh [standard|full] [--build-only]" >&2
  exit 2
fi
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
  echo "Use an Apple Silicon Mac with a native shell." >&2
  exit 1
fi
if [[ "$mode" != --build-only ]] && /usr/bin/pgrep -u "$(id -u)" -x ParaShoot >/dev/null; then
  echo "Quit ParaShoot from its waveform menu before launching this build. No app was replaced." >&2
  exit 1
fi
if ! xcode-select -p >/dev/null 2>&1 || ! xcrun --find swiftc >/dev/null 2>&1; then
  echo "Apple's developer tools are required to compile the source. Run xcode-select --install and retry." >&2
  exit 1
fi
if [[ -z "${PARASHOOT_PYTHON:-}" ]]; then
  for py in python3.12 /opt/homebrew/bin/python3.12 /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12; do
    if command -v "$py" >/dev/null 2>&1; then export PARASHOOT_PYTHON="$py"; break; fi
  done
fi
if [[ -z "${PARASHOOT_PYTHON:-}" ]]; then
  echo "Install arm64 Python 3.12 for this source build. With Homebrew, run brew install python@3.12. Then retry." >&2
  exit 1
fi
# Keep a private build log next to the candidate. Do not change /Applications.
mkdir -p "dist/$flavor"
log="$(mktemp "$PWD/dist/$flavor/ParaShoot-build.XXXXXXXX")"
echo "Local build log: $log"
if ! bash packaging/build.sh "$flavor" 2>&1 | tee "$log"; then
  echo "Build failed. No app was launched. Review $log" >&2
  exit 1
fi
app="$PWD/dist/$flavor/ParaShoot.app"
version="$("$PARASHOOT_PYTHON" -I -c 'import pathlib, plistlib, sys
print(plistlib.loads(pathlib.Path(sys.argv[1]).read_bytes())["CFBundleShortVersionString"])' "$app/Contents/Info.plist")"
if [[ "$mode" == --build-only ]]; then
  echo "ParaShoot $version ($flavor) passed the build checks. Your current app is unchanged."
  echo "Quit the running copy, then test with: open dist/$flavor/ParaShoot.app"
  exit 0
fi
open -g "$app"
echo "Opened ParaShoot $version ($flavor) from $app"
echo "Press Control + Option + J and verify the $version label before sending /ps commands."
echo "Open the waveform menu for the voice tests and Skydive setup."
