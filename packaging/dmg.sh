#!/bin/bash
# Build a fresh, verified app, then create a drag-to-Applications disk image.
set -euo pipefail
cd "$(dirname "$0")/.."
flavor="${1:-standard}"
mode="${2:-development}"
case "$flavor" in standard|full) ;; *) echo "Expected standard or full." >&2; exit 2;; esac
[[ "$(uname -s)" == Darwin ]] || { echo "DMG creation requires macOS." >&2; exit 1; }
case "$mode" in
  development) unset PARASHOOT_SIGN_IDENTITY; label=dev ;;
  release)
    : "${PARASHOOT_SIGN_IDENTITY:?Set Developer ID Application signing identity}"
    : "${PARASHOOT_NOTARY_PROFILE:?Set the Keychain profile for notarytool}"
    [[ "$PARASHOOT_SIGN_IDENTITY" == 'Developer ID Application: '* ]] || exit 2
    xcrun --find notarytool >/dev/null
    xcrun --find stapler >/dev/null
    label=release ;;
  *) echo "Expected development or release." >&2; exit 2;;
esac
bash packaging/build.sh "$flavor"
out="$PWD/dist/$flavor"
version="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$out/ParaShoot.app/Contents/Info.plist")"
name="ParaShoot-$version-$flavor-arm64-$label.dmg"
stage="$(mktemp -d "$PWD/.build/$flavor/dmg.XXXXXXXX")"
trap 'rm -rf "$stage"' EXIT
image="$stage/$name"
mkdir "$stage/contents"
ditto "$out/ParaShoot.app" "$stage/contents/ParaShoot.app"
codesign --verify --deep --strict "$stage/contents/ParaShoot.app"
ln -s /Applications "$stage/contents/Applications"
hdiutil create -volname ParaShoot -srcfolder "$stage/contents" -format UDZO -fs HFS+ "$image"
hdiutil verify "$image"
if [[ "$mode" == release ]]; then
  codesign --force --sign "$PARASHOOT_SIGN_IDENTITY" --timestamp "$image"
  codesign --verify --verbose "$image"
  report="$out/notary-$(date +%Y%m%d-%H%M%S).json"
  xcrun notarytool submit "$image" --keychain-profile "$PARASHOOT_NOTARY_PROFILE" --wait --output-format json > "$report"
  if [[ "$(plutil -extract status raw -o - "$report")" != Accepted ]]; then
    echo "Apple did not accept this build. Review $report." >&2
    exit 1
  fi
  xcrun stapler staple "$image"
  xcrun stapler validate "$image"
  spctl --assess --type open --context context:primary-signature --verbose=2 "$image"
fi
mv -f "$image" "$out/$name"
(cd "$out" && shasum -a 256 "$name" > "$name.sha256" && shasum -a 256 -c "$name.sha256")
echo "Ready for $mode testing at $out/$name"
