#!/bin/bash
# Build ScreenLog.app and bundle PyObjCTools consistently.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
PYTHON_BIN="$PROJECT_DIR/venv/bin/python"
APP_PATH="$PROJECT_DIR/dist/ScreenLog.app"

cd "$PROJECT_DIR"

if [ ! -x "$PYTHON_BIN" ]; then
    echo "Python venv not found: $PYTHON_BIN"
    echo "Run: python3 -m venv venv"
    exit 1
fi

if ! "$PYTHON_BIN" -c 'import zlib; assert getattr(zlib, "__file__", None) is not None' 2>/dev/null; then
    echo "py2app requires a Python build with a loadable zlib module. Create venv with macOS Framework Python 3.13."
    exit 1
fi

rm -rf build dist
"$PYTHON_BIN" setup.py py2app

PY_VERSION="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
TARGET="$APP_PATH/Contents/Resources/lib/python$PY_VERSION/PyObjCTools"
SOURCE="$PROJECT_DIR/venv/lib/python$PY_VERSION/site-packages/PyObjCTools"

if [ ! -d "$SOURCE" ]; then
    echo "PyObjCTools not found: $SOURCE"
    exit 1
fi

mkdir -p "$TARGET"
cp "$SOURCE"/*.py "$TARGET/"
touch "$TARGET/__init__.py"
"$PYTHON_BIN" -m compileall -q "$TARGET"
# Do not load the builder's Python framework or user site when verifying the bundle.
run_bundle_python() (
    RESOURCES="$APP_PATH/Contents/Resources"
    cd "$RESOURCES"
    env -u DYLD_FRAMEWORK_PATH -u DYLD_LIBRARY_PATH \
        -u DYLD_FALLBACK_FRAMEWORK_PATH -u DYLD_FALLBACK_LIBRARY_PATH \
        PYTHONHOME="$RESOURCES" \
        PYTHONPATH="$RESOURCES:$RESOURCES/lib/python$PY_VERSION:$RESOURCES/lib/python$PY_VERSION/lib-dynload" \
        PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
        "$APP_PATH/Contents/MacOS/python" "$@"
)

run_bundle_python -c "import objc; import Vision; import Quartz; import ApplicationServices; import ScreenCaptureKit; from Foundation import NSURL; from AppKit import NSWorkspace; import screenlog.menubar_app; print('PyObjC imports ok')"

CODESIGN_IDENTITY="${SCREENLOG_CODESIGN_IDENTITY:--}"
if [ "$CODESIGN_IDENTITY" = "-" ]; then
    echo "SCREENLOG_CODESIGN_IDENTITY is not set. Re-signing with ad-hoc identity."
else
    echo "Re-signing with identity: $CODESIGN_IDENTITY"
fi
codesign --force --deep --sign "$CODESIGN_IDENTITY" "$APP_PATH"

VERIFY_ARGS=()
if [ "${SCREENLOG_REQUIRE_TEAM_ID:-}" = "1" ]; then
    VERIFY_ARGS+=(--require-team-id)
fi
if [ -n "${SCREENLOG_EXPECTED_TEAM_ID:-}" ]; then
    VERIFY_ARGS+=(--expected-team-id "$SCREENLOG_EXPECTED_TEAM_ID")
fi

if [ "${#VERIFY_ARGS[@]}" -gt 0 ]; then
    "$PYTHON_BIN" -m screenlog.bundle_verify "$APP_PATH" "${VERIFY_ARGS[@]}"
else
    "$PYTHON_BIN" -m screenlog.bundle_verify "$APP_PATH"
fi

echo "Built: $APP_PATH"
