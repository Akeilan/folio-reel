#!/bin/sh
# Run a UI test script inside Video Editor on an X display (Xvfb): run_ui.sh script.py [project]
HERE="$(cd "$(dirname "$0")" && pwd)"
export BPSS_TEST_SCRIPT="$HERE/$1" BPSS_VIDEO_SHARE="${BPSS_VIDEO_SHARE:-$HERE/../share}"
export XDG_CONFIG_HOME="$(mktemp -d)" BPSS_TEST_DELAY=1500 UI_OUT="${UI_OUT:-/tmp/ui_out_reel}"
export BPSS_VIDEO_AUDIOSINK="${BPSS_VIDEO_AUDIOSINK:-fakesink}" HOME="${REEL_TEST_HOME:-$(mktemp -d)}"
cd "$HERE/../app"
if [ -n "$2" ]; then exec timeout ${UI_TIMEOUT:-400} python3 -m bpss_video "$2"; fi
exec timeout ${UI_TIMEOUT:-400} python3 -m bpss_video
