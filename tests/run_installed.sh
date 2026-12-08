#!/bin/sh
# Run a UI test script inside the installed Video Editor: run_installed.sh /path/to/script.py
export BPSS_TEST_SCRIPT="$1" XDG_CONFIG_HOME="$(mktemp -d)" BPSS_TEST_DELAY=1500 UI_OUT="${UI_OUT:-/tmp/ui_out_reel_installed}"
export BPSS_VIDEO_AUDIOSINK="${BPSS_VIDEO_AUDIOSINK:-fakesink}" HOME="${REEL_TEST_HOME:-$(mktemp -d)}"
export REEL_TESTS="$(cd "$(dirname "$1")" && pwd)"
cd /
exec timeout ${UI_TIMEOUT:-400} /usr/bin/bpss-video
