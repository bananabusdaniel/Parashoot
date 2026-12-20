#!/bin/bash
# Developer build. Installs build dependencies into dedicated project-only venvs.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
FLAVOR="${1:-standard}"
case "$FLAVOR" in standard|full) ;; *) echo 'Usage: bash packaging/build.sh standard|full' >&2; exit 2;; esac
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
  echo "Build on a native Apple Silicon Mac. No files changed." >&2; exit 1
fi
export MACOSX_DEPLOYMENT_TARGET=14.2
PY="${PARASHOOT_PYTHON:-python3.12}"
"$PY" -c 'import platform, sys; assert platform.machine()=="arm64" and sys.version_info[:2]==(3,12), "Use arm64 Python 3.12"'
xcrun --find swiftc >/dev/null
ROOT_BUILD="$ROOT/.build/$FLAVOR"
mkdir -p "$ROOT_BUILD" "$ROOT/dist"
STAGE="$(mktemp -d "$ROOT_BUILD/build.XXXXXXXX")"
APP="$STAGE/ParaShoot.app"
CONTENTS="$APP/Contents"
mkdir -p "$CONTENTS"/{Resources,Helpers,MacOS}
cp packaging/Info.plist "$CONTENTS/Info.plist"
cp instructions/Skydive.md "$CONTENTS/Resources/"
cp instructions/parashoot-voice/SKILL.md "$CONTENTS/Resources/"
cp docs/third-party.md "$CONTENTS/Resources/"
plutil -lint "$CONTENTS/Info.plist"
IDENTITY="${PARASHOOT_SIGN_IDENTITY:--}"
SIGN=(--force --sign "$IDENTITY")
if [[ "$IDENTITY" != "-" ]]; then
  [[ "$IDENTITY" == 'Developer ID Application: '* ]] || { echo "Use Developer ID Application signing." >&2; exit 1; }
  SIGN+=(--timestamp --options runtime)
fi
# Unit checks and native app typechecking before spending time on neural dependencies.
"$PY" -m unittest discover -s tests -v
xcrun swiftc -swift-version 5 -target arm64-apple-macos14.2 -O app/*.swift \
    -framework AppKit -framework Combine -framework Carbon -framework SwiftUI \
    -framework Foundation -framework ServiceManagement -o "$CONTENTS/MacOS/ParaShoot"
mkdir "$STAGE/ParaShoot.iconset"
xcrun swiftc -swift-version 5 packaging/make-icon.swift -o "$STAGE/make-icon"
"$STAGE/make-icon" "$STAGE/ParaShoot.iconset"
iconutil -c icns "$STAGE/ParaShoot.iconset" -o "$CONTENTS/Resources/ParaShoot.icns"

build_helper() {
  local kind="$1" name="$2" entry="$3"
  local env="$ROOT_BUILD/$kind-venv" work="$STAGE/$kind" options=() packages=()
  if [[ ! -x "$env/bin/python" ]]; then "$PY" -m venv "$env"; fi
  local python="$env/bin/python"
  printf 'Preparing %s (%s)\n' "$name" "$FLAVOR"
  mkdir -p "$work/spec"
  case "$kind" in
    service)
      packages+=(certifi)
      options+=(--collect-data certifi --hidden-import service.engines --hidden-import service.model_assets)
      ;;
    kokoro)
      packages+=(kokoro-onnx==0.6.1)
      options+=(--copy-metadata kokoro-onnx --collect-all kokoro_onnx --collect-all espeakng_loader --collect-all onnxruntime --exclude-module mlx_audio)
      ;;
    qwen)
      "$python" -I "$ROOT/packaging/qwen_tools.py"
      packages+=(mlx-audio==0.6.12 sentencepiece)
      options+=(--recursive-copy-metadata mlx-audio --collect-all mlx_audio --collect-all mlx --collect-all transformers --collect-all tokenizers --collect-all sentencepiece --exclude-module kokoro_onnx)
      ;;
  esac
  if [[ "$IDENTITY" != "-" ]]; then options+=(--codesign-identity "$IDENTITY"); fi
  "$python" -I -m pip install --disable-pip-version-check 'pyinstaller>=6.14,<7' "${packages[@]}"
  "$python" -I -m pip check
  "$python" -I -m pip freeze --all > "$work/requirements-resolved.txt"
  if [[ "$kind" == qwen ]]; then
    # Catch missing native or lazy-loaded dependencies before running PyInstaller.
    "$python" -I "$ROOT/service/worker.py" --check-runtime qwen
  fi
  "$python" packaging/notices.py "$CONTENTS/Resources/$name-licenses.txt"
  "$python" -m PyInstaller --clean --noconfirm --onedir --windowed --noupx \
    --name "$name" --osx-bundle-identifier "com.parashoot.voice.$kind" \
    --paths "$ROOT" --paths "$ROOT/service" --target-arch arm64 \
    --distpath "$work/dist" --workpath "$work/work" --specpath "$work/spec" \
    "${options[@]}" "$ROOT/$entry"
  local bundle="$CONTENTS/Helpers/$name.app"
  ditto "$work/dist/$name.app" "$bundle"
  /usr/libexec/PlistBuddy -c "Add :LSUIElement bool true" "$bundle/Contents/Info.plist" 2>/dev/null || \
    /usr/libexec/PlistBuddy -c "Set :LSUIElement true" "$bundle/Contents/Info.plist"
  codesign "${SIGN[@]}" "$bundle"
  codesign --verify --deep --strict "$bundle"
  # Delete only disposable PyInstaller output inside the newly-created staging tree.
  rm -rf "$work/work" "$work/dist"
}
# Test the Full-only dependency path before rebuilding the other helpers.
if [[ "$FLAVOR" == full ]]; then
  build_helper qwen ParaShootQwen service/worker.py
  build_helper kokoro ParaShootKokoro service/worker.py
fi
build_helper service ParaShootService service/entry.py
codesign "${SIGN[@]}" "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"
"$PY" packaging/smoke.py "$APP" "$FLAVOR"
OUT="$ROOT/dist/$FLAVOR"
mkdir -p "$OUT"
if [[ -e "$OUT/ParaShoot.app" ]]; then
  mv "$OUT/ParaShoot.app" "$STAGE/previous.app"
fi
mv "$APP" "$OUT/ParaShoot.app"
printf 'Built and checked %s.\n' "$OUT/ParaShoot.app"
