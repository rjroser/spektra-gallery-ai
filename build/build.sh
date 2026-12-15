set -e
cd /home/claude/w
A="out/Spektra Gallery AI.app"; C="$A/Contents"; R="$C/Resources"
rm -rf out; mkdir -p "$C/MacOS" "$R/python/lib" 
PY=$(find "/mnt/user-data/uploads" -path '*/bin/python3.13' -type f | head -1); cp "$PY" "$C/MacOS/python3.13"; chmod 755 "$C/MacOS/python3.13"
# stdlib
cp -rL /usr/local/lib/python3.13 "$R/python/lib/python3.13"
L="$R/python/lib/python3.13"
rm -rf "$L"/{dist-packages,site-packages,lib-dynload,test,idlelib,turtledemo,tkinter,ensurepip,config-3.13*,lib2to3,venv,turtle.py} "$L"/_sysconfigdata*
mkdir -p "$L/lib-dynload" "$L/site-packages"
cp "$(dirname "$PY")/../lib/python3.13/"{_sysconfigdata__darwin_darwin.py,LICENSE.txt} "$L/"
# packages
[ -d wheels ] || pip download -q --no-deps --only-binary=:all: --platform macosx_14_0_arm64 --platform macosx_13_0_arm64 --platform macosx_12_0_arm64 --platform macosx_11_0_arm64 --platform macosx_14_0_universal2 --platform macosx_11_0_universal2 --platform macosx_10_13_universal2 --platform macosx_10_9_universal2 --platform macosx_10_15_universal2 --python-version 313 --implementation cp --abi cp313 --abi abi3 --abi none -d wheels -r reqm.txt
for w in wheels/*.whl "/mnt/user-data/uploads/Spektra Gallery AI/spektra-gallery/vendor/"*.whl; do unzip -qo "$w" -d "$L/site-packages"; done
cp -r lv/lib/python3.13/site-packages/proxy_tools* "$L/site-packages/"
# app
mkdir -p "$R/app"; cp -r src/. "$R/app/"; find "$R/app" -name __pycache__ -prune -exec rm -rf {} +
cp boot.py "$R/app/"; cp src/static/AppIcon.icns "$R/"; cp Info.plist "$C/"
cp src/bw_profiles/SPEKTRAFILM_LICENSE.txt "$R/LICENSE-GPLv3.txt"
# trim
find "$L/site-packages" -type d \( -name tests -o -name test -o -name PyObjCTest \) -prune -exec rm -rf {} +
find "$L/site-packages" -path '*.data/*' | head -5
find "$A" -name __pycache__ -prune -exec rm -rf {} +
find "$A" -name '.DS_Store' -delete
python3 -m compileall -q -j2 --invalidation-mode unchecked-hash -s out "$L" "$R/app" || true
# no build-machine paths, debug symbols or wheel leftovers
S="$L/_sysconfigdata__darwin_darwin.py"; perl -pi -e 's#/Users/[^/]+/\.local/share/uv/python/cpython-3\.13[^/"\x27 ]*#/install#g' "$S"
find "$L" -name '_sysconfigdata*.pyc' -delete; (cd out && python3 -m compileall -q --invalidation-mode unchecked-hash -s . "${S#out/}")
find "$L/site-packages" \( -name '*.dSYM' -o -name '*.data' \) -type d -prune -exec rm -rf {} +
# launcher
python3 -m venv zv 2>/dev/null; zv/bin/pip -q install ziglang
zv/bin/python -m ziglang cc -target aarch64-macos.14.0 -O2 -s launcher.c -o "$C/MacOS/Spektra Gallery AI"
file "$C/MacOS/"*; du -sh "$A"; du -sh "$L/site-packages"/* | sort -rh | head -12

cs/bin/rcodesign sign "$A" > sign.log 2>&1
