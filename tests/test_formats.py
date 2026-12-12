"""Video Editor's export formats (0.21.0): MP4, AV1 in MP4, WebM, MOV, MKV and AVI, each rendered and
looked at: the container and codecs it claims, its length and size, the clips in order, its sound,
and that the editor can bring it back in. AV1 is made both ways: straight from GStreamer's SVT-AV1
where it is installed, and rendered first then encoded by ffmpeg where it isn't (22.04)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
if not os.environ.get("PYTHONPATH"):
    sys.path.insert(0, os.path.join(HERE, "..", "app"))
import mkmedia  # noqa: E402
from bpss_video import engine, model  # noqa: E402

N = [0]
FAILS = []


def check(ok, what, info=None):
    N[0] += 1
    print(("ok   " if ok else "FAIL ") + what + ("" if ok or info is None else "  -- %r" % (info,)))
    sys.stdout.flush()
    if not ok:
        FAILS.append(what)
    return ok


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=format_name:stream=codec_type,codec_name",
                        "-of", "json", path], capture_output=True, text=True)
    try:
        d = json.loads(r.stdout)
    except ValueError:
        return None, {}
    return d.get("format", {}).get("format_name", ""), {s["codec_type"]: s["codec_name"] for s in d.get("streams", [])}


engine.init()
T = tempfile.mkdtemp(prefix="reel_formats_")
M = mkmedia.make(os.path.join(tempfile.gettempdir(), "reel_media"))
p = model.Project()
for k in ("red", "blue"):
    p.add_media(engine.probe(M[k]))
p.add_clip("video", p.media[0])
p.add_clip("video", p.media[1])

# what each format is: its file ending, the container ffprobe names, and the codecs inside
WANT = {"mp4": (".mp4", "mp4", "h264", "aac"), "mp4-av1": (".mp4", "mp4", "av1", "aac"),
        "webm": (".webm", "webm", ("vp9", "vp8"), ("opus", "vorbis")), "mov": (".mov", "mov", "h264", "aac"),
        "mkv": (".mkv", "matroska", "h264", "aac"), "avi": (".avi", "avi", "mpeg4", "mp3")}
check(set(engine.FORMATS) == set(WANT) and all(engine.EXTENSIONS[f] == WANT[f][0] for f in WANT),
      "six formats, each with its file ending", sorted(engine.FORMATS))
check(all(not engine.missing_encoders(f) for f in WANT), "this computer can make every one of them",
      {f: engine.missing_encoders(f) for f in WANT})
check([engine.format_of("a" + e) for e in (".mp4", ".MOV", ".mkv", ".avi", ".webm", ".reel")] ==
      ["mp4", "mov", "mkv", "avi", "webm", "mp4"], "a file name's ending picks its format")
check(all(f in engine.FORMATS for _n, f, _s in model.EXPORT_PRESETS) and
      {f for _n, f, _s in model.EXPORT_PRESETS} == set(WANT), "the Export Video menu has a preset for each format")

direct = not engine.av1_via_ffmpeg()
roads = [("mp4-av1", None)]
if direct:
    # this computer makes AV1 straight away; the other road is taken too, as 22.04 takes it
    roads.append(("mp4-av1", "1"))
runs = [(f, None) for f in ("mp4", "webm", "mov", "mkv", "avi")] + roads
for fmt, via in runs:
    if via:
        os.environ["BPSS_VIDEO_AV1_VIA_FFMPEG"] = via
    else:
        os.environ.pop("BPSS_VIDEO_AV1_VIA_FFMPEG", None)
    label = FMT = engine.FORMATS[fmt].split(":")[0].split(",")[0]
    if fmt == "mp4-av1":
        label = FMT + (" through ffmpeg" if engine.av1_via_ffmpeg() else " straight from GStreamer")
    out = os.path.join(T, "film-%s-%s%s" % (fmt, via or "", engine.EXTENSIONS[fmt]))
    prog = []
    t0 = time.time()
    ex = engine.Exporter(p, out, fmt, "720p", on_progress=prog.append)
    ok = ex.run_sync(600)
    seen = ex.elements
    took = time.time() - t0
    check(ok and os.path.exists(out), "%s: the film is made" % label, (ex.error, took))
    if not os.path.exists(out):
        continue
    cont, codecs = probe(out)
    _ext, wcont, wv, wa = WANT[fmt]
    wv, wa = (wv,) if isinstance(wv, str) else wv, (wa,) if isinstance(wa, str) else wa
    check(wcont in (cont or "").split(",") and codecs.get("video") in wv and codecs.get("audio") in wa,
          "  %s with %s picture and %s sound" % (wcont, wv[0], wa[0]), (cont, codecs))
    d, size = mkmedia.media_duration(out)
    check(abs(d - 8.0) < 0.3 and size == (1280, 720), "  8 s at 1280 × 720", (d, size))
    a, b = mkmedia.frame_color(out, 1.0), mkmedia.frame_color(out, 6.0)
    check(a[0] > 170 and a[2] < 70 and b[2] > 170 and b[0] < 70, "  the clips in order (red, then blue)", (a, b))
    check(mkmedia.loudness(out, 1.0) > 0.05, "  with their sound")
    check(prog and prog[-1] == 1.0 and len(prog) >= 2 and prog == sorted(prog), "  progress goes up to the end", prog[-5:])
    check(not [f for f in os.listdir(T) if f.startswith(".")], "  nothing half-made left beside it", os.listdir(T))
    info = engine.probe(out)
    check(info and info.get("has_video") is not False and abs(float(info.get("duration") or 0) - 8.0) < 0.3,
          "  the editor can bring it back in", info and {k: info.get(k) for k in ("duration", "width", "has_video")})
    if fmt == "mp4-av1":
        if engine.av1_via_ffmpeg():
            check("matroskamux" in seen and "x264enc" in seen, "  rendered near-lossless first, then made AV1", seen)
        else:
            check("svtav1enc" in seen and "av1enc" not in seen, "  with SVT-AV1, not the much slower libaom", seen)
    if fmt == "avi":
        check("avenc_mpeg4" in seen and "lamemp3enc" in seen, "  MPEG-4 picture and MP3 sound, for older players", seen)

# AV1 comes out smaller than H.264 on an ordinary moving picture with a little grain, and no
# bigger on pure grain, where both are held to their ceilings; AVI is made at a quality, not at
# MPEG-4's own 200 kbit/s
def clip(name, noise):
    path = os.path.join(tempfile.gettempdir(), "reel_media", name)
    if not os.path.exists(path):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-t", "4", "-i",
                        "testsrc2=s=1280x720:r=25,noise=alls=%d:allf=t" % noise,
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", path], check=True)
    pr = model.Project(model.new_project(1280, 720, 25))
    pr.add_clip("video", pr.add_media(engine.probe(path)))
    return pr


def size_of(fmt, via=None):
    if via:
        os.environ["BPSS_VIDEO_AV1_VIA_FFMPEG"] = via
    else:
        os.environ.pop("BPSS_VIDEO_AV1_VIA_FFMPEG", None)
    out = os.path.join(T, "busy-%s-%s%s" % (fmt, via or "", engine.EXTENSIONS[fmt]))
    ok = engine.Exporter(b, out, fmt, "720p").run_sync(600)
    return os.path.getsize(out) if ok and os.path.exists(out) else 0


for b, kind, most in ((clip("grain720.mp4", 4), "an ordinary picture", 0.8), (clip("busy720-4s.mp4", 20), "pure grain", 1.0)):
    h264 = size_of("mp4")
    for fmt, via in roads:
        av1 = size_of(fmt, via)
        check(0 < av1 < h264 * most, "AV1 (%s) is %s H.264 on %s" % (
            "through ffmpeg" if via or engine.av1_via_ffmpeg() else "SVT-AV1",
            "smaller than" if most < 1 else "no bigger than", kind), (av1, h264))
    os.environ.pop("BPSS_VIDEO_AV1_VIA_FFMPEG", None)
avi = size_of("avi")
check(avi * 8 / 4.0 > 2000000, "AVI is made at a quality, not MPEG-4's 200 kbit/s default", avi * 8 / 4.0)

# AV1 through ffmpeg can be stopped part-way, while ffmpeg is at work, and leaves nothing behind
os.environ["BPSS_VIDEO_AV1_VIA_FFMPEG"] = "1"
long = model.Project()
long.add_media(engine.probe(M["red"]))
for _i in range(8):
    long.add_clip("video", long.media[0])
out = os.path.join(T, "stopped.mp4")
ex = engine.Exporter(long, out, "mp4-av1", "1080p")
ex.start()
from gi.repository import GLib  # noqa: E402
ctx = GLib.MainContext.default()
end = time.time() + 300
while not ex.converting and not ex.done and time.time() < end:
    ctx.iteration(False)
    time.sleep(0.01)
check(ex.converting and not ex.done, "AV1 through ffmpeg: the rendering hands over to ffmpeg", (ex.converting, ex.error))
for _i in range(150):
    ctx.iteration(False)
    time.sleep(0.01)
ex.cancel()
for _i in range(300):
    ctx.iteration(False)
    time.sleep(0.01)
check(ex.done and ex.error == "cancelled" and not os.path.exists(out), "and can be stopped while ffmpeg works", ex.error)
check(not [f for f in os.listdir(T) if f.startswith(".")], "  leaving nothing half-made behind", os.listdir(T))
os.environ.pop("BPSS_VIDEO_AV1_VIA_FFMPEG", None)

shutil.rmtree(T, ignore_errors=True)
print("%d checks, %d failed" % (N[0], len(FAILS)))
print("all passed" if not FAILS else "FAILED")
sys.exit(1 if FAILS else 0)
