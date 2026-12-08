"""The BPSS rename (0.19): the first start copies the settings, cache and recovery copies kept under
the old name, leaves the old folders as they were, and moves file-type defaults to the new desktop id."""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.environ.get("PYTHONPATH") or os.path.join(HERE, "..", "app"))
TMP = tempfile.mkdtemp(prefix="video-rename-")
for k in ("CONFIG", "CACHE", "STATE", "DATA"):
    os.environ["XDG_%s_HOME" % k] = os.path.join(TMP, k.lower())
OLD = "fol" + "io-reel"
for base, name, body in (("config", "settings.json", '{"recent": ["/x/a.reel"]}'),
                         ("cache", "proxies/a.mp4", "p"), ("state", "recovery/a.json", "{}")):
    p = os.path.join(TMP, base, OLD, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(body)
os.makedirs(os.path.join(TMP, "data", "applications"))
with open(os.path.join(TMP, "data", "applications", "mimeapps.list"), "w") as fh:
    fh.write("[Default Applications]\napplication/x-%s=org.%s.Reel.desktop\nvideo/mp4=vlc.desktop;org.%s.Reel.desktop;\n"
             % (OLD, "fol" + "io", "fol" + "io"))
import gi  # noqa: E402
gi.require_version("Gst", "1.0")
from bpss_video import APP_ID, APP_NAME, app, recovery, record  # noqa: E402

FAILS, N = [], [0]


def check(ok, what, info=None):
    N[0] += 1
    print(("ok   " if ok else "FAIL ") + what + ("" if ok or info is None else "  -- %r" % (info,)))
    if not ok:
        FAILS.append(what)


check((APP_NAME, APP_ID) == ("Video Editor", "org.bpss.Video"), "the names", (APP_NAME, APP_ID))
app.migrate()
cfg = os.path.join(TMP, "config", "bpss-video")
check(json.load(open(os.path.join(cfg, "settings.json"))) == {"recent": ["/x/a.reel"]}, "settings and recent projects carried over")
check(os.path.isfile(os.path.join(TMP, "cache", "bpss-video", "proxies", "a.mp4")), "the cache carried over")
check(recovery.folder() == os.path.join(TMP, "state", "bpss-video", "recovery")
      and os.path.isfile(os.path.join(recovery.folder(), "a.json")), "recovery copies carried over")
check(os.path.isfile(os.path.join(TMP, "config", OLD, "settings.json")), "the old folder kept")
m = open(os.path.join(TMP, "data", "applications", "mimeapps.list")).read()
check("application/x-bpss-video=org.bpss.Video.desktop;" in m and "video/mp4=vlc.desktop;org.bpss.Video.desktop;" in m
      and "fol" + "io" not in m, "file-type defaults moved", m)
json.dump({"recent": []}, open(os.path.join(cfg, "settings.json"), "w"))
app.migrate()
check(json.load(open(os.path.join(cfg, "settings.json"))) == {"recent": []}, "a second start leaves the new settings alone")
src = open(record.__file__).read()
check('"Recordings"' in src and "Fol" + "io" not in src, "new recordings go to Videos/Recordings")
mime = "/usr/share/mime/packages/bpss-video.xml"
if os.path.exists(mime):
    x = open(mime).read()
    check("application/x-bpss-video" in x and "*.reel" in x, "the project type is registered", x)
print("%d checks, %d failed" % (N[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
