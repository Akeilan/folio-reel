"""Video Editor, Backlog 10: the project's shape (R10-01), picture in picture (R10-02), recording
the screen and the camera at once (R10-03), Swap and Hide (R10-04). The model is checked
directly; the pictures by rendering films and looking at parts of their frames."""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
if not os.environ.get("PYTHONPATH"):
    sys.path.insert(0, os.path.join(HERE, "..", "app"))
import mkmedia  # noqa: E402
from bpss_video import engine, model  # noqa: E402
from gi.repository import Gst  # noqa: E402

N = [0]
FAILS = []


def check(ok, what, info=None):
    N[0] += 1
    print(("ok   " if ok else "FAIL ") + what + ("" if ok or info is None else "  -- %r" % (info,)))
    sys.stdout.flush()
    if not ok:
        FAILS.append(what)
    return ok


def raises(fn):
    try:
        fn()
    except model.EditError:
        return True
    return False


def frame(path, t, w=160, h=90):
    """The frame at t seconds, scaled to w x h: (rows of (r, g, b))."""
    p = Gst.parse_launch("filesrc location=\"%s\" ! decodebin ! videoconvert ! videoscale "
                         "! video/x-raw,format=RGB,width=%d,height=%d ! appsink name=s sync=false" % (path, w, h))
    s = p.get_by_name("s")
    p.set_state(Gst.State.PLAYING)
    want, best = int(t * Gst.SECOND), None
    while True:
        sample = s.emit("try-pull-sample", 10 * Gst.SECOND)
        if sample is None:
            break
        buf = sample.get_buffer()
        if buf.pts > want and best is not None:
            break
        ok, mi = buf.map(Gst.MapFlags.READ)
        best = bytes(mi.data)
        buf.unmap(mi)
    p.set_state(Gst.State.NULL)
    stride = (w * 3 + 3) // 4 * 4
    return [[tuple(best[y * stride + x * 3:y * stride + x * 3 + 3]) for x in range(w)] for y in range(h)]


def area(fr, fx0, fy0, fx1, fy1):
    """Average colour of a part of a frame, given as fractions of its width and height."""
    h, w = len(fr), len(fr[0])
    pts = [fr[y][x] for y in range(int(fy0 * h), max(int(fy0 * h) + 1, int(fy1 * h)))
           for x in range(int(fx0 * w), max(int(fx0 * w) + 1, int(fx1 * w)))]
    return tuple(sum(p[k] for p in pts) // len(pts) for k in range(3))


def red(c):
    return c[0] > 150 and c[1] < 90 and c[2] < 90


def blue(c):
    return c[2] > 150 and c[0] < 90 and c[1] < 90


def dark(c):
    return max(c) < 40


T = tempfile.mkdtemp(prefix="reel_r10_")
MEDIA = os.environ.get("REEL_MEDIA") or os.path.join(tempfile.gettempdir(), "reel_media")
M = mkmedia.make(MEDIA)
info = {k: engine.probe(p) for k, p in M.items()}


def render(project, name, preset="720p"):
    out = os.path.join(T, name)
    e = engine.Exporter(project, out, "mp4", preset)
    ok = e.run_sync(300)
    return out if ok and os.path.exists(out) else None


def project(*keys):
    p = model.Project()
    for k in keys:
        p.add_media(info[k])
    return p


# ---------------------------------------------------------------- R10-01: the shape
check(model.shape_size(16, 9) == (1920, 1080) and model.shape_size(9, 16) == (1080, 1920), "16:9 and 9:16 frames")
check(model.shape_size(21, 9) == (2520, 1080) and model.shape_size(4, 5) == (1080, 1350), "21:9 and 4:5",
      (model.shape_size(21, 9), model.shape_size(4, 5)))
w, h = model.shape_size(2.39, 1)
check(w % 2 == 0 and h == 1080 and abs(w / float(h) - 2.39) < 0.01, "any ratio, 2.39:1 too, with even sides", (w, h))
check(raises(lambda: model.shape_size(10, 1)) and raises(lambda: model.shape_size(0, 1)),
      "a shape more than four times as wide as high, or of nothing, is refused")
check(model.shape_name(1920, 1080) == "16:9" and model.shape_name(1080, 1350) == "4:5"
      and model.shape_name(2520, 1080) == "21:9" and model.shape_name(1920, 804) == "2.39:1",
      "a frame's shape is named", [model.shape_name(*s) for s in ((1920, 1080), (1080, 1350), (2520, 1080), (1920, 804))])
check(len(model.SHAPES) >= 7, "seven shapes on the menu", len(model.SHAPES))

p = project("red")
p.set_size(*model.shape_size(21, 9))
check(engine.export_size(p, "1080p") == (2520, 1080) and engine.export_size(p, "720p") == (1680, 720),
      "a 21:9 project exports 21:9", (engine.export_size(p, "1080p"), engine.export_size(p, "720p")))
p.add_clip("video", p.media_by_uri(info["red"]["uri"]))
out = render(p, "cinema.mp4", "720p")
check(out and mkmedia.media_duration(out)[1] == (1680, 720), "and the film is that shape", out and mkmedia.media_duration(out))

# Fit and Fill: a 16:9 clip in a square project
p = project("red")
p.set_size(1080, 1080)
c = p.add_clip("video", p.media_by_uri(info["red"]["uri"]))
check(c.get("framing") == "fit", "a clip fits whole to begin with")
fit = engine.fitted(p.media_by_uri(c["media"]), c, 1080, 1080)
p.set(c["id"], framing="fill")
fill = engine.fitted(p.media_by_uri(c["media"]), c, 1080, 1080)
check(abs(fit[0] - 1080) < 1 and abs(fit[1] - 607.5) < 1 and abs(fill[1] - 1080) < 1 and abs(fill[0] - 1920) < 1,
      "Fit shows it whole; Fill covers the frame", (fit, fill))
p.set(c["id"], framing="fit")
out = render(p, "fit.mp4")
fr = frame(out, 1.0) if out else None
check(fr and dark(area(fr, 0.3, 0.02, 0.7, 0.12)) and red(area(fr, 0.3, 0.45, 0.7, 0.55)),
      "Fit: bars above and below", fr and (area(fr, 0.3, 0.02, 0.7, 0.12), area(fr, 0.3, 0.45, 0.7, 0.55)))
p.set(c["id"], framing="fill")
out = render(p, "fill.mp4")
fr = frame(out, 1.0) if out else None
check(fr and red(area(fr, 0.3, 0.02, 0.7, 0.12)) and red(area(fr, 0.3, 0.88, 0.7, 0.98)),
      "Fill: the picture right to the edges", fr and (area(fr, 0.3, 0.02, 0.7, 0.12), area(fr, 0.3, 0.88, 0.7, 0.98)))

# ---------------------------------------------------------------- R10-02: the Overlay track and insets
check(model.TRACKS.index("titles") < model.TRACKS.index("overlay") < model.TRACKS.index("video"),
      "Overlay sits between Titles and Video", model.TRACKS)
p = project("red", "blue", "music", "photo")
big = p.add_clip("video", p.media_by_uri(info["red"]["uri"]))
small = p.add_clip("overlay", p.media_by_uri(info["blue"]["uri"]), at=0.0)
check(model.inset_of(small) == model.DEFAULT_INSET, "a clip put on Overlay starts as an inset", small.get("inset"))
check(model.inset_of(big) is None, "a clip on Video fills the frame")
check(raises(lambda: p.add_clip("overlay", p.media_by_uri(info["music"]["uri"]))), "sound alone can't go on Overlay")
check(raises(lambda: p.add_clip("overlay", "title")), "titles stay on the Titles track")
moved = p.move(p.add_clip("video", p.media_by_uri(info["photo"]["uri"]))["id"], 20.0, track="overlay")
check(model.inset_of(moved) is not None, "a clip moved onto Overlay becomes an inset")
mb = p.media_by_uri(info["blue"]["uri"])
r = engine.inset_rect(mb, small, 1280, 720)
m = 0.03 * 720
check(r and abs(r[2] - 0.3 * 1280) <= 1 and abs(r[0] + r[2] - (1280 - m)) <= 1 and abs(r[1] + r[3] - (720 - m)) <= 1,
      "30% wide, in the bottom right corner inside a margin", r)
p.set(small["id"], inset={"x": 0.0, "y": 0.0, "size": 0.5})
r = engine.inset_rect(mb, small, 1280, 720)
check(r and abs(r[0] - m) <= 1 and abs(r[1] - m) <= 1 and abs(r[2] - 640) <= 1, "top left, half size", r)
p.set(small["id"], inset={"x": 1.0, "y": 1.0, "size": 0.3})
check(model.inset_of({"inset": {"size": 9, "x": -2, "y": "x", "border": 7}}) ==
      {"size": 1.0, "x": 0.0, "y": 1.0, "border": 3}, "inset settings out of range are brought into it")
out = render(p, "pip.mp4")
fr = frame(out, 1.0) if out else None
check(fr and red(area(fr, 0.3, 0.3, 0.6, 0.6)) and blue(area(fr, 0.78, 0.76, 0.94, 0.92))
      and red(area(fr, 0.02, 0.02, 0.2, 0.2)), "the film: red full frame, blue inset in the bottom right",
      fr and (area(fr, 0.3, 0.3, 0.6, 0.6), area(fr, 0.78, 0.76, 0.94, 0.92), area(fr, 0.02, 0.02, 0.2, 0.2)))
p.set(small["id"], inset={"x": 0.0, "y": 0.0})
out = render(p, "pip_tl.mp4")
fr = frame(out, 1.0) if out else None
check(fr and blue(area(fr, 0.06, 0.08, 0.22, 0.24)) and red(area(fr, 0.78, 0.76, 0.94, 0.92)),
      "moved to the top left", fr and (area(fr, 0.06, 0.08, 0.22, 0.24), area(fr, 0.78, 0.76, 0.94, 0.92)))
p.set(small["id"], inset={"border": 3})
r = engine.inset_rect(mb, small, 1280, 720)
out = render(p, "pip_border.mp4")
fr = frame(out, 1.0, 1280, 720) if out else None
edge = fr and fr[r[1] + r[3] // 2][r[0] + 2]
check(r and r[4] > 0 and edge and min(edge) > 200, "a thick border is white round the inset", (r, edge))
p.set(small["id"], inset={"border": 0, "x": 1.0, "y": 1.0})
# saved and opened again
f = os.path.join(T, "pip.reel")
p.save(f)
q = model.Project.load(f)
check(model.inset_of(q.track("overlay")[0]) == model.inset_of(small), "insets are saved with the project")
data = q.data
data["tracks"].pop("overlay")
old = model.check_project(data)
check(old["tracks"]["overlay"] == [] and len(old["tracks"]["video"]) == 1, "a project from before Overlay opens")

# ---------------------------------------------------------------- R10-04: Swap and Hide
nowbig, nowsmall = p.swap_inset(small["id"])
check(p.find(nowbig["id"])[0] == "video" and p.find(nowsmall["id"])[0] == "overlay"
      and nowbig["media"] == info["blue"]["uri"] and model.inset_of(nowbig) is None
      and model.inset_of(nowsmall)["size"] == 0.3, "Swap: the inset is the full picture, the full picture the inset")
out = render(p, "swapped.mp4")
fr = frame(out, 1.0) if out else None
check(fr and blue(area(fr, 0.3, 0.3, 0.6, 0.6)) and red(area(fr, 0.78, 0.76, 0.94, 0.92)),
      "the film shows them the other way round", fr and (area(fr, 0.3, 0.3, 0.6, 0.6), area(fr, 0.78, 0.76, 0.94, 0.92)))
p.undo()
check(p.track("video")[0]["media"] == info["red"]["uri"] and p.track("overlay")[0]["media"] == info["blue"]["uri"],
      "one Undo puts them back")
check(p.inset_partner(small["id"])["id"] == big["id"], "the inset knows the picture it swaps with")
lone = project("red")
lc = lone.add_clip("video", lone.media_by_uri(info["red"]["uri"]))
check(raises(lambda: lone.swap_inset(lc["id"])), "Swap with nothing on Overlay says why")
# a swap that would land a clip on another refuses, and changes nothing
p2 = project("red", "blue")
a = p2.add_clip("video", p2.media_by_uri(info["red"]["uri"]), at=0)
b = p2.add_clip("overlay", p2.media_by_uri(info["blue"]["uri"]), at=2.0)
p2.add_clip("video", p2.media_by_uri(info["blue"]["uri"]), at=model.end_of(a))
check(raises(lambda: p2.swap_inset(b["id"])) and p2.find(b["id"])[0] == "overlay", "a swap that would overlap a clip refuses")
# hide: the picture under shows instead
p.set(small["id"], hidden=True)
out = render(p, "hidden.mp4")
fr = frame(out, 1.0) if out else None
check(fr and red(area(fr, 0.78, 0.76, 0.94, 0.92)), "Hide: the inset's picture is left out",
      fr and area(fr, 0.78, 0.76, 0.94, 0.92))
p.set(small["id"], hidden=False)
p.set(big["id"], hidden=True)
out = render(p, "hidden_big.mp4")
fr = frame(out, 1.0) if out else None
check(fr and dark(area(fr, 0.3, 0.3, 0.6, 0.6)) and blue(area(fr, 0.78, 0.76, 0.94, 0.92))
      and mkmedia.loudness(out, 1.0) > 0.05, "a hidden full picture leaves black, the inset, and its sound",
      fr and (area(fr, 0.3, 0.3, 0.6, 0.6), area(fr, 0.78, 0.76, 0.94, 0.92)))

# ---------------------------------------------------------------- R10-03: the screen and the camera at once
if os.environ.get("DISPLAY"):
    from gi.repository import GLib
    from bpss_video import record
    os.environ.setdefault("BPSS_VIDEO_AUDIOSRC", "audiotestsrc is-live=true freq=500")
    loop = GLib.MainLoop()
    got = []

    def state(s, i):
        if s in ("done", "error"):
            got.append((s, i))
            loop.quit()
    rec = record.Recorder("screen+camera", state, device="test", sound=True)
    rec.start()
    GLib.timeout_add(2500, lambda: (rec.stop(), False)[1])
    GLib.timeout_add(30000, loop.quit)
    loop.run()
    ok = got and got[0][0] == "done"
    check(ok, "Screen and Camera: both recordings finish", got)
    if ok:
        scr, cam, off = got[0][1]
        ds, ss = mkmedia.media_duration(scr)
        dc, sc = mkmedia.media_duration(cam)
        check(os.path.exists(scr) and os.path.exists(cam) and scr != cam, "two files", (scr, cam))
        check(abs(ds - dc) < 0.25 and ds > 2.0, "of the same length", (ds, dc))
        check(abs(off) < 1.0, "their first frames within a second of each other, and how far apart is known", off)
        check(ss[0] >= 640 and sc[0] < ss[0], "the screen at its size, the camera at its own", (ss, sc))
        check(engine.probe(scr)["has_audio"] and not engine.probe(cam)["has_audio"],
              "the microphone goes with the screen")
        for f in (scr, cam):
            os.remove(f)
else:
    print("(no display: the recording checks are left out)")

shutil.rmtree(T, ignore_errors=True)
print("%d checks, %d failed" % (N[0], len(FAILS)))
print("all passed" if not FAILS else "FAILED")
sys.exit(1 if FAILS else 0)
