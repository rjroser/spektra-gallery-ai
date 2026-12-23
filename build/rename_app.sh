#!/bin/bash
# Make Foxden.app from an installed copy of the app (run on a Mac, from the repository).
#   build/rename_app.sh "/Applications/Spektra Gallery AI/Spektra Gallery AI.app" OUTPUT_FOLDER
# The installed copy is only read. Python, the libraries and the AI model are reused; the editor's code comes from app/.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$1"; OUT="$2"; A="$OUT/Foxden.app"; C="$A/Contents"; R="$C/Resources"
[ -f "$SRC/Contents/Resources/app/models/lama_fp32.onnx" ] || { echo "Not a complete copy of the app: $SRC"; exit 1; }
[ ! -e "$A" ] || { echo "$A already exists"; exit 1; }
mkdir -p "$OUT"; cp -R "$SRC" "$A"; chmod -R u+w "$A"   # some installed files are read-only
OLD="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$C/Info.plist")"
[ "$OLD" = Foxden ] || mv "$C/MacOS/$OLD" "$C/MacOS/Foxden"
# new code, keeping only the big model. Old compiled files must go: Python would run them instead of the new code.
mv "$R/app/models" "$R/models.keep"; rm -rf "$R/app"
cp -R "$HERE/app" "$R/app"; mv "$R/models.keep" "$R/app/models"
find "$R/app" \( -name __pycache__ -o -name .DS_Store \) -prune -exec rm -rf {} +
cp "$HERE/app/static/AppIcon.icns" "$R/AppIcon.icns"; cp "$HERE/build/Info.plist" "$C/Info.plist"
V="$(tr -d '[:space:]' < "$HERE/app/VERSION")"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $V" -c "Set :CFBundleShortVersionString $V" "$C/Info.plist"
xattr -cr "$A"
codesign --force --deep --sign - "$A"
codesign --verify --deep --strict "$A"
echo "Made $A, version $V"
