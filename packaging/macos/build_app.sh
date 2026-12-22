#!/bin/sh
# Build ODIN Operations.app for Apple Silicon (arm64): a self-contained macOS application with its own Python and dependencies.
#
#   sh packaging/macos/build_app.sh                 # builds dist/ODIN Operations.app and dist/ODIN-Operations-<version>-arm64.dmg
#   sh packaging/macos/build_app.sh --install       # ...then copies the app to /Applications (asks first)
#
# Needs: macOS on Apple Silicon, Xcode command line tools (clang, codesign, hdiutil), uv (https://docs.astral.sh/uv/), internet access to
# download Python and the pinned dependencies. Uses requirements.lock, so the app contains exactly the audited dependency set.
# The app is signed AD-HOC only (no Apple Developer ID, not notarized): see DESKTOP_APP.md for what that means on other Macs.
set -eu

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DIST="$ROOT/dist"
APP="$DIST/ODIN Operations.app"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml" | head -1)"
WORK="${TMPDIR:-/tmp}/odin_app_build"
say() { printf '\n== %s\n' "$*"; }

[ "$(uname -m)" = "arm64" ] || { echo "This build is for Apple Silicon (arm64) only."; exit 1; }
for t in uv clang codesign hdiutil; do command -v "$t" >/dev/null 2>&1 || { echo "missing tool: $t"; exit 1; }; done

rm -rf "$APP" "$WORK"; mkdir -p "$DIST" "$WORK"
RES="$APP/Contents/Resources"; MAC="$APP/Contents/MacOS"
mkdir -p "$RES" "$MAC"

say "1/6 Bundling a relocatable Python 3.14 (arm64)"
uv python install 3.14 --install-dir "$WORK/py" >/dev/null
SRC_PY="$(ls -d "$WORK"/py/cpython-3.14*-macos-aarch64-none | head -1)"
# uv installs a SYMLINK (python3.14 -> the real folder); copy the real files so the bundle is self-contained.
SRC_PY="$(cd "$SRC_PY" && pwd -P)"
cp -R "$SRC_PY" "$RES/python"
[ -d "$RES/python/bin" ] && [ ! -L "$RES/python" ] || { echo "REFUSED: the bundled Python is a symlink, not a copy"; exit 1; }
# Not needed at runtime: test suite, IDLE, Tk/Tcl (the UI is a web view).
rm -rf "$RES/python/lib/python3.14/test" "$RES/python/lib/python3.14/idlelib" "$RES/python/lib/python3.14/tkinter" \
       "$RES/python/lib/python3.14/turtledemo" "$RES/python/lib/tcl"* "$RES/python/lib/tk"* "$RES/python/lib/itcl"* "$RES/python/lib/thread"* \
       "$RES/python/lib/libtcl"* "$RES/python/lib/libtk"* "$RES/python/share" "$RES/python/include"
PY="$RES/python/bin/python3.14"

say "2/6 Installing the pinned dependencies (requirements.lock) and the window toolkit"
uv pip install --python "$PY" --break-system-packages -q -r "$ROOT/requirements.lock" "pywebview>=6" 2>&1 | tail -3
"$PY" -c "import streamlit, fastapi, sqlalchemy, alembic, pandas, sklearn, webview; print('imports OK')"

say "3/6 Copying the application code (no tests, docs, databases, .env, or screenshots)"
mkdir -p "$RES/app_root"
cp -R "$ROOT/app" "$RES/app_root/app"
cp -R "$ROOT/alembic" "$RES/app_root/alembic"
cp -R "$ROOT/.streamlit" "$RES/app_root/.streamlit"   # theme, XSRF, upload limit, minimal toolbar (no Deploy button)
cp "$ROOT/alembic.ini" "$ROOT/pyproject.toml" "$ROOT/LICENSE" "$ROOT/NOTICE.md" "$RES/app_root/"
find "$RES/app_root" -name "__pycache__" -type d -prune -exec rm -rf {} +
[ ! -e "$RES/app_root/.env" ] && [ -z "$(find "$APP" -name '*.db' -o -name '.env' | head -1)" ] || { echo "REFUSED: a database or .env got into the bundle"; exit 1; }

say "4/6 Launcher, icon and Info.plist"
cat > "$WORK/launcher.c" <<'EOF'
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <string.h>
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
int main(int argc, char **argv) {
    char exe[PATH_MAX]; uint32_t n = sizeof exe;
    if (_NSGetExecutablePath(exe, &n) != 0) return 1;
    char real[PATH_MAX]; if (!realpath(exe, real)) return 1;
    char *macos = dirname(real);                       /* .../Contents/MacOS */
    char res[PATH_MAX]; snprintf(res, sizeof res, "%s/../Resources", macos);
    char py[PATH_MAX]; snprintf(py, sizeof py, "%s/python/bin/python3.14", res);
    char root[PATH_MAX]; snprintf(root, sizeof root, "%s/app_root", res);
    setenv("ODIN_APP_ROOT", root, 1);
    setenv("ODIN_PYTHON", py, 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    setenv("PYTHONNOUSERSITE", "1", 1);
    setenv("PYTHONPATH", root, 1);
    chdir(root);
    /* Forward the command-line arguments (--self-test, --no-window) to the Python launcher. */
    char **nargv = calloc((size_t)argc + 4, sizeof(char *));
    if (!nargv) return 1;
    int k = 0;
    nargv[k++] = py; nargv[k++] = "-m"; nargv[k++] = "app.desktop.launcher";
    for (int i = 1; i < argc; i++) nargv[k++] = argv[i];
    nargv[k] = NULL;
    execv(py, nargv);
    perror("ODIN Operations: could not start the bundled Python");
    return 1;
}
EOF
clang -O2 -arch arm64 -mmacosx-version-min=12.0 -o "$MAC/ODINOperations" "$WORK/launcher.c"

ICON_SET=""
ICON_PNG="$ROOT/packaging/macos/icon_1024.png"   # rendered from packaging/macos/icon.svg
if [ -f "$ICON_PNG" ]; then
  mkdir -p "$WORK/icon.iconset"
  for s in 16 32 128 256 512; do
    sips -z $s $s "$ICON_PNG" --out "$WORK/icon.iconset/icon_${s}x${s}.png" >/dev/null 2>&1
    sips -z $((s*2)) $((s*2)) "$ICON_PNG" --out "$WORK/icon.iconset/icon_${s}x${s}@2x.png" >/dev/null 2>&1
  done
  iconutil -c icns "$WORK/icon.iconset" -o "$RES/ODINOperations.icns" && ICON_SET="ODINOperations"
fi
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>ODIN Operations</string>
  <key>CFBundleDisplayName</key><string>ODIN Operations</string>
  <key>CFBundleIdentifier</key><string>io.odinoperations.desktop</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleExecutable</key><string>ODINOperations</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSArchitecturePriority</key><array><string>arm64</string></array>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
  <key>NSHumanReadableCopyright</key><string>© 2026 Alex. ODIN Operations™ is a trademark of Alex. MIT licence.</string>
$( [ -n "$ICON_SET" ] && echo "  <key>CFBundleIconFile</key><string>ODINOperations</string>" )
</dict></plist>
EOF

say "5/6 Pre-compiling Python files (so nothing is written inside the signed bundle later) and signing (ad hoc)"
"$PY" -m compileall -q "$RES/python/lib" "$RES/app_root" >/dev/null 2>&1 || true
find "$APP" \( -name "*.dylib" -o -name "*.so" \) -print0 | xargs -0 -n 50 codesign --force --sign - >/dev/null 2>&1 || true
codesign --force --sign - "$RES/python/bin/python3.14" >/dev/null 2>&1 || true
# A bundle must not point outside itself (it would work here and break everywhere else).
OUT="$(find "$APP" -type l -exec sh -c 'for l; do t=$(readlink "$l"); case "$t" in /*) echo "$l -> $t";; esac; done' _ {} + | head -5)"
[ -z "$OUT" ] || { echo "REFUSED: absolute symlinks inside the bundle:"; echo "$OUT"; exit 1; }
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP" && echo "signature verifies (ad hoc)"

say "6/6 Disk image"
DMG="$DIST/ODIN-Operations-$VERSION-arm64.dmg"
rm -f "$DMG"
STAGE="$WORK/dmg"; mkdir -p "$STAGE"; cp -R "$APP" "$STAGE/"; ln -s /Applications "$STAGE/Applications"
[ -n "$ICON_SET" ] && cp "$RES/ODINOperations.icns" "$STAGE/.VolumeIcon.icns"
cp "$ROOT/packaging/macos/DMG_README.txt" "$STAGE/Read Me First.txt" 2>/dev/null || true
hdiutil create -quiet -volname "ODIN Operations $VERSION" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
shasum -a 256 "$DMG" | tee "$DMG.sha256"
du -sh "$APP" "$DMG" | sed 's#'"$DIST"'/##'

if [ "${1:-}" = "--install" ]; then
  printf 'Copy ODIN Operations.app to /Applications (replaces any existing copy)? [type yes]: '; read -r a
  [ "$a" = "yes" ] && { rm -rf "/Applications/ODIN Operations.app"; cp -R "$APP" /Applications/; echo "installed: /Applications/ODIN Operations.app"; }
fi
echo; echo "Built: $APP"
