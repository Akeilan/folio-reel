#!/bin/bash
# Video Editor release checks: engine, render and UI tests, desktop themes and the command walk (source,
# on 22.04), the .deb, then the installed package on 22.04, the second 22.04 machine and 24.04, and a
# Wayland pass on 24.04.   XD=<X display> tools/release.sh
set -u
R=/home/claude/bpss-video
XD=${XD:-95}
V=$(sed -n 's/^Version: //p' $R/packaging/DEBIAN/control)
/home/claude/mounts.sh >/dev/null 2>&1
pgrep -x Xvfb -a | grep -q ":$XD " || { rm -f /tmp/.X$XD-lock /tmp/.X11-unix/X$XD; setsid -f Xvfb :$XD -screen 0 1600x1000x24 -nolisten tcp </dev/null >/dev/null 2>&1; sleep 1; }
UI=${UI_TESTS:-ui_basic.py ui_record.py ui_steady.py ui_scrub.py ui_picture.py ui_sound.py ui_speed.py ui_backlog9.py ui_r10.py}
MIC="BPSS_VIDEO_AUDIOSRC='audiotestsrc is-live=true freq=500'"
mkdir -p /srv/jammy/src/reel && rsync -a --delete --exclude .git $R/ /srv/jammy/src/reel/
if [ -z "${INSTALLED_ONLY:-}" ]; then
echo "== engine"
chroot /srv/jammy bash -c "cd /src/reel; python3 tests/test_engine.py; python3 tests/test_rename.py; python3 tests/test_cli.py; python3 tests/test_formats.py; python3 tests/test_backlog9.py; export $MIC; DISPLAY=:$XD python3 tests/test_r10.py" 2>&1 | grep -E '^FAIL|checks|FAILED|Traceback'
echo "== ui (source)"
for u in $UI; do
  echo $u
  chroot /srv/jammy bash -c "cd /src/reel; export $MIC; DISPLAY=:$XD UI_TIMEOUT=500 sh tests/run_ui.sh $u 2>&1 | grep -E '^FAIL|checks|Traceback'"
done
echo "== desktop themes"
chroot /srv/jammy bash -c "cd /src/reel; DISPLAY=:$XD UI_TIMEOUT=400 sh tests/theme_run.sh 2>&1 | grep -E '^--|^FAIL|checks|Traceback'"
echo "== walk"
chroot /srv/jammy bash -c "cd /src/reel; DISPLAY=:$XD UI_TIMEOUT=1500 sh tests/run_ui.sh command_walk.py 2>&1 | grep -E '^ok|^FAIL|checks|Traceback'"
fi
echo "== deb"
sh $R/build-deb.sh /home/claude/out && ls -la /home/claude/out/bpss-video_${V}_all.deb
echo "== X4-05: against the app it replaces"
OLD_SRC=${OLD_SRC:-$R} bash /home/claude/bpss-suite/tools/compare-release.sh bpss-video /home/claude/bpss-video /home/claude/out/bpss-video_${V}_all.deb ${PREV:-/home/claude/bpss-debs/bpss-video_0.20.0_all.deb} || \
  echo "X4-05 FAILED: this candidate shows less than the app it replaces"
for m in ${MACHINES:-/srv/jammy /srv/nolo /srv/noble}; do
  cp /home/claude/out/bpss-video_${V}_all.deb /home/claude/suite-debs/folio-reel_0.18.2_all.deb /home/claude/bpss-debs/bpss-video_0.20.0_all.deb $m/tmp/
  # over the last release under the old name, as an update from 0.20.0, then a clean install
  flock /home/claude/.dpkg.lock chroot $m bash -c "export DEBIAN_FRONTEND=noninteractive
    dpkg -r bpss folio-studio >/dev/null 2>&1; dpkg -r bpss-video folio-reel >/dev/null 2>&1
    apt-get install -y -q /tmp/folio-reel_0.18.2_all.deb >/dev/null 2>&1
    echo \"before: \$(dpkg-query -W -f='\${Package} \${Version}' folio-reel 2>/dev/null)\"
    apt-get install -y -q /tmp/bpss-video_${V}_all.deb >/tmp/reel-install.log 2>&1 || tail -5 /tmp/reel-install.log
    dpkg -l folio-reel 2>/dev/null | grep -q '^ii' && echo 'FAIL the old package is still installed' || echo 'old package removed: ok'
    grep -q 'application/x-bpss-video' /usr/share/applications/mimeinfo.cache && echo 'MIME handler registered: ok' || echo 'FAIL no MIME handler'
    dpkg -r bpss-video >/dev/null 2>&1; apt-get install -y -q /tmp/bpss-video_0.20.0_all.deb >/dev/null 2>&1
    echo \"update from \$(dpkg-query -W -f='\${Version}' bpss-video)\"; apt-get install -y -q /tmp/bpss-video_${V}_all.deb >/tmp/reel-install.log 2>&1 || tail -5 /tmp/reel-install.log
    dpkg -l bpss-video | tail -1 | awk '{print \$1, \$3}'
    dpkg -r bpss-video >/dev/null 2>&1; apt-get install -y -q /tmp/bpss-video_${V}_all.deb >/tmp/reel-install.log 2>&1 || tail -5 /tmp/reel-install.log
    dpkg -l bpss-video | tail -1 | awk '{print \$1, \$3}'; bpss-video --version"
  rm -rf $m/tmp/reeltests; mkdir -p $m/tmp/reeltests; cp -r $R/tests/* $m/tmp/reeltests/
  echo "== installed in $m"
  chroot $m bash -c "cd /tmp/reeltests; export PYTHONPATH=/usr/lib/bpss-video; python3 test_engine.py 2>&1 | grep -E '^FAIL|checks'; python3 test_rename.py 2>&1 | grep -E '^FAIL|checks'; REEL_CMD=/usr/bin/bpss-video python3 test_cli.py 2>&1 | grep -E '^FAIL|checks'; python3 test_formats.py 2>&1 | grep -E '^FAIL|checks|Traceback'; REEL_CMD=/usr/bin/bpss-video python3 test_backlog9.py 2>&1 | grep -E '^FAIL|checks|Traceback'; export $MIC; DISPLAY=:$XD python3 test_r10.py 2>&1 | grep -E '^FAIL|checks|Traceback'"
  for u in $UI; do
    chroot $m bash -c "cd /tmp/reeltests; export $MIC; DISPLAY=:$XD UI_TIMEOUT=500 sh run_installed.sh /tmp/reeltests/$u 2>&1 | grep -E '^FAIL|checks|Traceback'"
  done
  chroot $m bash -c "cd /tmp/reeltests; DISPLAY=:$XD UI_TIMEOUT=400 sh theme_run.sh run_installed.sh 2>&1 | grep -E '^--|^FAIL|checks|Traceback'"
done
echo "== Wayland (Weston) on 24.04"
cp /home/claude/bpss-suite/tests/wl.sh /srv/noble/tmp/wl.sh
chroot /srv/noble bash -c "cd /tmp/reeltests; DISPLAY=:$XD UI_TIMEOUT=600 /tmp/wl.sh sh -c 'sh run_installed.sh /tmp/reeltests/ui_basic.py; sh run_installed.sh /tmp/reeltests/ui_backlog9.py; sh theme_run.sh run_installed.sh' 2>&1 | grep -E '^-- |^FAIL|checks|Traceback'"
exit 0
