"""the app's engine: a project (model.py) turned into a GStreamer Editing Services timeline, for the
preview (R3-02) and for export (R3-06). GES, GStreamer and their plugins come from the distro.

  probe(path)                  what a media file is (length, picture, sound, size)
  thumbnail(info, t, width)    a picture of it (GdkPixbuf)
  build(project, timeline, w, h)   the project's clips on the timeline's layers
  Preview(project)             a GES pipeline with a picture widget (gtksink); seek, play, rate
  Exporter(project, path, fmt, preset)  renders in its own pipeline, so editing goes on
"""
import copy
import os
import time

import gi
gi.require_version("Gst", "1.0")
gi.require_version("GES", "1.0")
gi.require_version("GstPbutils", "1.0")
gi.require_version("GstController", "1.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GES, GLib, GObject, Gst, GstController, GstPbutils  # noqa: E402

from . import model  # noqa: E402

SECOND = 1000000000
_ready = False


def init():
    global _ready
    if not _ready:
        Gst.init(None)
        GES.init()
        _ready = True
        # GStreamer before 1.22: vp9parse announces 4:4:4 before it has read a frame, the encoder's
        # filter is fixed to that, and an ordinary 4:2:0 film is then refused ("Internal data
        # stream error"). Nothing needs that parser: VP9 decodes and muxes without it (R9-08).
        if (Gst.version().major, Gst.version().minor) < (1, 22):
            f = Gst.Registry.get().find_feature("vp9parse", Gst.ElementFactory)
            if f is not None:
                f.set_rank(Gst.Rank.NONE)


def ns(secs):
    return int(round(max(0.0, secs) * SECOND))


# ------------------------------------------------------------------ media
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".svg")


def probe(path):
    """{"uri", "name", "duration", "has_video", "has_audio", "is_image", "width", "height"} or raises."""
    init()
    uri = model.path_to_uri(path) if "://" not in path else path
    name = os.path.basename(model.uri_to_path(uri) or uri)
    if name.lower().endswith(IMAGE_EXT):
        try:
            pb_info = GdkPixbuf.Pixbuf.get_file_info(model.uri_to_path(uri))
            w, h = pb_info[1], pb_info[2]
            if pb_info[0] is None:
                w, h = 0, 0
        except Exception:      # noqa: BLE001
            w, h = 0, 0
        if w <= 0 or h <= 0:
            # a kind of picture this desktop's image loaders don't know (WebP on 22.04): ask
            # GStreamer, which is what will draw it (R9-36)
            w, h = 0, 0
            try:
                vs = GstPbutils.Discoverer.new(15 * SECOND).discover_uri(uri).get_video_streams()
                if vs:
                    w, h = vs[0].get_width(), vs[0].get_height()
            except GLib.Error:
                pass
        return {"uri": uri, "name": name, "duration": model.IMAGE_SECONDS, "has_video": False, "has_audio": False,
                "is_image": True, "width": w, "height": h, "par": 1.0, "turn": 0}
    disc = GstPbutils.Discoverer.new(15 * SECOND)
    try:
        info = disc.discover_uri(uri)
    except GLib.Error as e:
        raise model.EditError("“%s” couldn't be read: %s" % (name, e.message))
    vids = info.get_video_streams()
    auds = info.get_audio_streams()
    is_image = bool(vids) and vids[0].is_image()
    if not vids and not auds:
        raise model.EditError("“%s” has no picture or sound Video Editor can use." % name)
    w = vids[0].get_width() if vids else 0
    h = vids[0].get_height() if vids else 0
    dur = info.get_duration() / SECOND if info.get_duration() and not is_image else model.IMAGE_SECONDS
    fps = 0.0
    if vids:
        num, den = vids[0].get_framerate_num(), vids[0].get_framerate_denom()
        if num and den:
            fps = float(num) / float(den)
    par, turn = 1.0, 0
    if vids:
        pn, pd = vids[0].get_par_num(), vids[0].get_par_denom()
        if pn and pd:
            par = round(float(pn) / float(pd), 6)
        tags = info.get_tags()
        ok, how = tags.get_string("image-orientation") if tags is not None else (False, "")
        if ok and how in ("rotate-90", "rotate-270"):
            turn = 90 if how == "rotate-90" else 270
    acodec = ""
    if auds:
        caps = auds[0].get_caps()
        acodec = caps.to_string().split(",")[0] if caps is not None else ""
        if acodec == "audio/mpeg":
            st = caps.get_structure(0)
            okv, ver = st.get_int("mpegversion")
            acodec = "aac" if okv and ver in (2, 4) else "mp3"
    out = {"uri": uri, "name": name, "duration": dur, "has_video": bool(vids) and not is_image,
           "has_audio": bool(auds), "is_image": is_image, "width": w, "height": h,
           "fps": round(fps, 3) or None, "par": par, "turn": turn, "acodec": acodec}
    off = late_start(model.uri_to_path(uri))
    if off:
        out["offset"] = off
    return out


LATE_EXT = (".mpg", ".mpeg", ".vob", ".m2p", ".mod", ".tod", ".dat")


def late_start(path):
    """An MPEG program stream keeps its recorder's clock: its first picture is stamped some way
    past zero, and played from zero the film starts on a frozen frame and loses that much off its
    end (R9-18). How far past zero, in seconds, or 0."""
    if not path or not path.lower().endswith(LATE_EXT):
        return 0.0
    exe = ffmpeg_path()
    probe_exe = os.path.join(os.path.dirname(exe), "ffprobe") if exe else None
    if not probe_exe or not os.path.exists(probe_exe):
        return 0.0
    import subprocess
    try:
        r = subprocess.run([probe_exe, "-v", "error", "-show_entries", "format=start_time", "-of",
                            "default=nw=1:nk=1", path], capture_output=True, text=True, timeout=20)
        v = float(r.stdout.strip().splitlines()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0.0
    return round(v, 3) if 0.02 < v < 3600 else 0.0


def shape(media):
    """What a re-read of old media adds (R9-17): {"par", "turn", "acodec", "offset"} for media
    that was put in the bin before the app kept them. Empty when it can't be read."""
    path = model.uri_to_path(media.get("uri") or "")
    if not path or not os.path.exists(path) or media.get("is_image"):
        return {"par": 1.0, "turn": 0}
    try:
        got = probe(path)
    except Exception:       # noqa: BLE001
        return {}
    return {k: got[k] for k in ("par", "turn", "acodec", "offset") if k in got}


# ------------------------------------------------- pictures GStreamer can't hold still (R9-03, R9-19, R9-34)
STILL_EXT = (".bmp", ".tif", ".tiff", ".gif", ".jpg", ".jpeg")
STILL_MAX = 3840


def still_dir():
    d = os.path.join(GLib.get_user_cache_dir(), "bpss-video", "stills")
    os.makedirs(d, exist_ok=True)
    return d


def still_copy(uri):
    """(path, width, height) of a PNG copy of a picture, or None when the picture is used as it
    is. BMP and TIFF never produce a frame through GES, and an animated GIF plays to its end and
    stops the film: each becomes a PNG of its first frame, made once and kept in the cache. A JPEG
    goes the same way, turned the way its camera says, so the bars beside it are black rather
    than the dark grey a full-range picture leaves."""
    import hashlib
    path = model.uri_to_path(uri) or ""
    if not path.lower().endswith(STILL_EXT):
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = hashlib.sha1(("%s|%d|%d" % (uri, st.st_size, int(st.st_mtime))).encode()).hexdigest()[:16]
    out = os.path.join(still_dir(), "%s.png" % key)
    hit = _stills.get(out)
    if hit is not None and os.path.exists(out):
        return hit
    try:
        if not os.path.exists(out) or os.path.getsize(out) == 0:
            pb = GdkPixbuf.Pixbuf.new_from_file(path)
            pb = pb.apply_embedded_orientation() or pb
            w, h = pb.get_width(), pb.get_height()
            if max(w, h) > STILL_MAX:
                k = STILL_MAX / float(max(w, h))
                pb = pb.scale_simple(max(2, int(w * k)), max(2, int(h * k)), GdkPixbuf.InterpType.BILINEAR)
            pb.savev(out + ".part", "png", ["compression"], ["1"])
            os.replace(out + ".part", out)
        info = GdkPixbuf.Pixbuf.get_file_info(out)
        got = (out, info[1], info[2])
    except GLib.Error:
        return None
    _stills[out] = got
    return got


_stills = {}


# ------------------------------------------------- sound that cuts clean (R9-11)
def sound_dir():
    d = os.path.join(GLib.get_user_cache_dir(), "bpss-video", "sound")
    os.makedirs(d, exist_ok=True)
    return d


def wants_sound_copy(media):
    """True for media whose sound is AAC, which is nearly every phone and camera film. Cut in the
    middle, AAC comes back from the decoder with its first few milliseconds missing, so every cut
    left 5 to 30 ms of silence. A lossless copy of the sound cuts to the sample."""
    if not media or media.get("is_image") or not media.get("has_audio"):
        return False
    kind = media.get("acodec")
    if kind is None:
        return bool(media.get("has_video"))         # read by an older version: most films are AAC
    return kind == "aac"


def sound_copy_path(uri):
    import hashlib
    path = model.uri_to_path(uri) or uri
    try:
        st = os.stat(path)
        stamp = "%d-%d" % (st.st_size, int(st.st_mtime))
    except OSError:
        stamp = "0-0"
    key = hashlib.sha1(("%s|%s" % (uri, stamp)).encode()).hexdigest()[:16]
    return os.path.join(sound_dir(), "%s.flac" % key)


def sound_copy(uri):
    """The lossless copy of this media's sound, if it has been made, else None."""
    p = sound_copy_path(uri)
    return p if os.path.exists(p) and os.path.getsize(p) > 0 else None


def make_sound_copy(info, on_progress=None, stop=None, timeout=3600):
    """Write the lossless copy of a film's sound. It starts at the film's own zero (sound that
    begins late in its file is padded, not pulled forward) and runs the film's whole length."""
    if not wants_sound_copy(info):
        return None
    out = sound_copy_path(info["uri"])
    if os.path.exists(out) and os.path.getsize(out) > 0:
        return out
    exe = ffmpeg_path()
    src = model.uri_to_path(info["uri"])
    if exe is None or not src or not os.path.exists(src):
        return None
    dur = float(info.get("duration") or 0) + float(info.get("offset") or 0)
    part = out + ".part"
    args = [exe, "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-i", src, "-vn", "-map", "0:a:0",
            "-af", "aresample=async=1:first_pts=0,apad=whole_dur=%.3f" % max(0.1, dur),
            "-c:a", "flac", "-compression_level", "2", "-f", "flac", part]
    ok = _ffmpeg_run(args, dur, on_progress, stop, timeout)
    if ok and os.path.exists(part) and os.path.getsize(part) > 0:
        os.replace(part, out)
        _assets.pop(GLib.filename_to_uri(out, None), None)
        return out
    if os.path.exists(part):
        os.remove(part)
    return None


def to_prepare(project):
    """What has to be made before this project can be rendered exactly: [("sound", media) or
    ("fix", media, settings)]. Lossless sound for clips on the sound tracks, and the corrected or
    retimed copies clips are waiting on (R9-09, R9-11)."""
    out, seen = [], set()
    have = have_ffmpeg()
    for name in model.TRACKS:
        for c in project.track(name):
            if c["kind"] != "media":
                continue
            m = project.media_by_uri(c["media"])
            path = model.uri_to_path(c["media"]) or ""
            if m is None or m.get("is_image") or not os.path.exists(path) or not have:
                continue
            st = fix_settings(c)
            if st is not None:
                if fixed_copy(c["media"], c) is None and ("fix", c["media"], st) not in seen:
                    seen.add(("fix", c["media"], st))
                    out.append(("fix", m, st))
            elif (name in ("audio", "music") or not c.get("sound_elsewhere")) and wants_sound_copy(m) \
                    and sound_copy(c["media"]) is None and ("sound", c["media"]) not in seen:
                seen.add(("sound", c["media"]))
                out.append(("sound", m))
    return out


def prepare(project, on_progress=None, stop=None):
    """Make everything to_prepare lists. on_progress(done so far, of how many, fraction of this
    one, name). Returns how many were made."""
    todo = to_prepare(project)
    made = 0
    for i, job in enumerate(todo):
        def prog(f, i=i, job=job):
            if on_progress is not None:
                on_progress(i, len(todo), f, job[1]["name"])
        prog(0.0)
        if stop and stop():
            break
        got = make_sound_copy(job[1], prog, stop) if job[0] == "sound" else make_fix(job[1], job[2], prog, stop)
        if got:
            made += 1
    return made


def thumbnail(info, t=None, width=160):
    """A picture of the media at time t (default: a tenth of the way in)."""
    init()
    path = model.uri_to_path(info["uri"])
    w0, h0 = info.get("width") or 16, info.get("height") or 9
    height = max(2, int(width * h0 / max(1, w0)) // 2 * 2)
    if info.get("is_image") and path:
        try:
            return GdkPixbuf.Pixbuf.new_from_file_at_scale(path, width, height, True)
        except GLib.Error:
            if not w0 or w0 <= 0:
                return None
            # no loader for it here (WebP on 22.04): let GStreamer draw the small picture
    if not info.get("has_video") and not info.get("is_image"):
        return None
    t = (0.0 if info.get("is_image") else info["duration"] * 0.1) if t is None else t
    pipe = Gst.parse_launch(
        "uridecodebin uri=%s ! videoconvert ! videoscale ! video/x-raw,format=RGB,width=%d,height=%d,pixel-aspect-ratio=1/1 "
        "! appsink name=sink" % (info["uri"], width, height))
    sink = pipe.get_by_name("sink")
    pb = None
    try:
        pipe.set_state(Gst.State.PAUSED)
        if pipe.get_state(10 * SECOND)[0] != Gst.StateChangeReturn.FAILURE:
            pipe.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT, ns(t))
            pipe.get_state(10 * SECOND)
            sample = sink.emit("pull-preroll")
            if sample is not None:
                buf = sample.get_buffer()
                ok, mi = buf.map(Gst.MapFlags.READ)
                if ok:
                    data = GLib.Bytes.new(bytes(mi.data))
                    buf.unmap(mi)
                    stride = (width * 3 + 3) // 4 * 4
                    pb = GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, False, 8, width, height, stride)
    finally:
        pipe.set_state(Gst.State.NULL)
    return pb


_thumb_jobs = None


def thumbnail_async(info, t, width, done):
    """thumbnail() on a worker thread; done(pixbuf or None) runs on the main loop. One worker, in
    the order asked: a long film cut into hundreds of clips no longer holds the window while their
    pictures are made (R9-37)."""
    global _thumb_jobs
    import queue
    import threading
    if _thumb_jobs is None:
        _thumb_jobs = queue.Queue()

        def work():
            while True:
                i, tt, w, cb = _thumb_jobs.get()
                try:
                    pb = thumbnail(i, tt, w)
                except Exception:           # noqa: BLE001
                    pb = None
                GLib.idle_add(lambda cb=cb, pb=pb: (cb(pb), False)[1])
        threading.Thread(target=work, daemon=True).start()
    _thumb_jobs.put((dict(info), t, width, done))


# ------------------------------------------------- looking at the film that came out (R5-02)
# Average brightness, 0..255, at or below which a frame has nothing to look at. Black is 0 in a
# full-range film and 16 in a studio-range one — both are black to the eye, so the line sits above
# both, well under the 49 that the first real picture of a dark scene reads.
DARK = 18.0


def brightness_at(uri, times, width=32, height=18):
    """The average brightness, 0..255, of the film at each of `times` seconds. None where a frame
    couldn't be read. One pipeline, seeking to each point: cheap even on a long film."""
    init()
    pipe = Gst.parse_launch(
        "uridecodebin uri=%s ! videoconvert ! videoscale ! video/x-raw,format=GRAY8,width=%d,height=%d,"
        "pixel-aspect-ratio=1/1 ! appsink name=sink" % (uri, width, height))
    sink = pipe.get_by_name("sink")
    stride = (width + 3) // 4 * 4
    out = []
    try:
        pipe.set_state(Gst.State.PAUSED)
        if pipe.get_state(10 * SECOND)[0] == Gst.StateChangeReturn.FAILURE:
            return [None] * len(times)
        for t in times:
            val = None
            if pipe.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT, ns(max(0.0, t))):
                pipe.get_state(10 * SECOND)
                sample = sink.emit("pull-preroll")
                if sample is not None:
                    buf = sample.get_buffer()
                    ok, mi = buf.map(Gst.MapFlags.READ)
                    if ok:
                        d = bytes(mi.data)
                        buf.unmap(mi)
                        val = sum(sum(d[y * stride:y * stride + width]) for y in range(height)) / (width * height)
            out.append(val)
    finally:
        pipe.set_state(Gst.State.NULL)
    return out


def look_at_film(path, duration, points=9):
    """Look at a film that has just been rendered: (how many points were read, how many of those had
    nothing to look at). Video Editor checks its own work this way, so an export with no picture in it says
    so instead of being handed over as if it were fine (R5-02)."""
    if not os.path.exists(path) or duration <= 0:
        return (0, 0)
    step = duration / (points + 1.0)
    times = [step * (i + 1) for i in range(points)]
    vals = [v for v in brightness_at(model.path_to_uri(path), times) if v is not None]
    return (len(vals), sum(1 for v in vals if v <= DARK))


_assets = {}


# ------------------------------------------------------------------ proxies (R4-04)
PROXY_WIDTH = 640


def proxy_dir():
    d = os.path.join(GLib.get_user_cache_dir(), "bpss-video", "proxies")
    os.makedirs(d, exist_ok=True)
    return d


def proxy_path(uri, width=PROXY_WIDTH):
    """Where the smaller copy of this media lives. Named after the file, its size and the time it
    was last changed, so editing the original makes a new one rather than using a stale copy."""
    import hashlib
    path = model.uri_to_path(uri) or uri
    try:
        st = os.stat(path)
        stamp = "%d-%d" % (st.st_size, int(st.st_mtime))
    except OSError:
        stamp = "0-0"
    key = hashlib.sha1(("%s|%s|%d" % (uri, stamp, width)).encode()).hexdigest()[:16]
    return os.path.join(proxy_dir(), "%s.mp4" % key)


def proxy_size(info, width=PROXY_WIDTH):
    w0 = int(info.get("width") or 0) or width
    h0 = int(info.get("height") or 0) or int(width * 9 / 16)
    if w0 <= width:
        return (w0 // 2 * 2, h0 // 2 * 2)
    h = int(round(width * h0 / w0))
    return (width // 2 * 2, max(2, h // 2 * 2))


def make_proxy(info, width=PROXY_WIDTH, on_progress=None, stop=None, timeout=1800):
    """A small copy of a video for editing with. Returns its path, or None if it has no picture
    or the copy couldn't be made. An existing copy is used as it is."""
    init()
    if not info.get("has_video") or info.get("is_image"):
        return None
    out = proxy_path(info["uri"], width)
    if os.path.exists(out) and os.path.getsize(out) > 0:
        return out
    w, h = proxy_size(info, width)
    part = out + ".part"
    # the film's own frame rate, not a fixed 25: a small copy at another rate puts every frame of
    # the preview on a different grid from the export (R5-05)
    prof = encoding_profile("mp4", w, h, int(round(info.get("fps") or 25)) or 25)
    pipe = Gst.ElementFactory.make("uritranscodebin")
    if pipe is None:
        return None
    pipe.set_property("source-uri", info["uri"])
    pipe.set_property("dest-uri", GLib.filename_to_uri(part, None))
    pipe.set_property("profile", prof)
    top = Gst.Pipeline.new("proxy")
    top.add(pipe)
    bus = top.get_bus()
    top.set_state(Gst.State.PLAYING)
    end = time.time() + timeout
    ok = False
    try:
        while time.time() < end:
            if stop and stop():
                break
            msg = bus.timed_pop_filtered(200 * Gst.MSECOND,
                                         Gst.MessageType.EOS | Gst.MessageType.ERROR | Gst.MessageType.ASYNC_DONE)
            if on_progress is not None:
                dur = top.query_duration(Gst.Format.TIME)[1] or 0
                pos = top.query_position(Gst.Format.TIME)[1] or 0
                if dur > 0:
                    on_progress(min(1.0, pos / dur))
            if msg is None:
                continue
            if msg.type == Gst.MessageType.EOS:
                ok = True
                break
            if msg.type == Gst.MessageType.ERROR:
                break
    finally:
        top.set_state(Gst.State.NULL)
    if ok and os.path.exists(part) and os.path.getsize(part) > 0:
        os.replace(part, out)
        if on_progress is not None:
            on_progress(1.0)
        return out
    if os.path.exists(part):
        os.remove(part)
    return None


def forget_proxies():
    """Throw the small copies away (they are rebuilt when asked for again)."""
    import shutil
    d = os.path.join(GLib.get_user_cache_dir(), "bpss-video", "proxies")
    n = len([f for f in os.listdir(d)]) if os.path.isdir(d) else 0
    shutil.rmtree(d, ignore_errors=True)
    return n


# ------------------------------------------------------------------ waveforms (R4-01)
WAVE_RATE = 25          # peaks a second: enough to cut on, cheap to read
WAVE_MAX = 30000        # and a ceiling, so an hour-long file still reads quickly

_waves = {}             # uri: [peak 0..1] for the whole media, or "reading"


def wave_points(duration):
    """How many peaks a media of this length gets."""
    return max(1, min(WAVE_MAX, int(round(max(0.1, duration) * WAVE_RATE))))


def waveform(info):
    """The loudest sample in each slice of the media's sound, 0..1. Decodes the whole file, so
    this belongs off the main loop; waveform_async does that."""
    init()
    n = wave_points(info.get("duration") or 0)
    rate = 8000
    pipe = Gst.parse_launch(
        "uridecodebin uri=%s ! audioconvert ! audioresample ! "
        "audio/x-raw,format=S16LE,channels=1,rate=%d,layout=interleaved ! appsink name=sink sync=false max-buffers=64"
        % (info["uri"], rate))
    sink = pipe.get_by_name("sink")
    peaks = [0.0] * n
    per = max(1, int(round(rate * (info.get("duration") or 1) / n)))   # samples a slice
    try:
        pipe.set_state(Gst.State.PLAYING)
        if pipe.get_state(10 * SECOND)[0] == Gst.StateChangeReturn.FAILURE:
            return []
        import array
        at = 0                      # samples read so far
        while True:
            sample = sink.emit("pull-sample")
            if sample is None:
                break
            buf = sample.get_buffer()
            ok, mi = buf.map(Gst.MapFlags.READ)
            if not ok:
                break
            try:
                vals = array.array("h")
                vals.frombytes(bytes(mi.data[: len(mi.data) // 2 * 2]))
            finally:
                buf.unmap(mi)
            for i, v in enumerate(vals):
                k = (at + i) // per
                if 0 <= k < n:
                    a = abs(v) / 32768.0
                    if a > peaks[k]:
                        peaks[k] = a
            at += len(vals)
    finally:
        pipe.set_state(Gst.State.NULL)
    return peaks


def waveform_async(info, done):
    """Read the waveform on a thread; done(peaks) runs on the main loop. Asked for twice, the
    second caller waits for the first."""
    uri = info["uri"]
    cached = _waves.get(uri)
    if isinstance(cached, list):
        done(cached)
        return None
    if cached == "reading":
        return None
    _waves[uri] = "reading"

    def work():
        try:
            peaks = waveform(info)
        except Exception:           # noqa: BLE001
            peaks = []
        _waves[uri] = peaks
        GLib.idle_add(lambda: (done(peaks), False)[1])
    import threading
    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t


def wave_cached(uri):
    """The peaks already read for this media, or None."""
    w = _waves.get(uri)
    return w if isinstance(w, list) else None


def forget_waves():
    _waves.clear()


# ------------------------------------------- steadying and straightening (R4-07)
# Taking the shake out of a clip means looking at the whole thing before deciding how far to move
# each frame, and straightening a bent lens bends every pixel: neither is something GStreamer can
# do while it plays. So Video Editor renders a corrected copy of the media once, with ffmpeg, and edits
# that instead. The copy lives in the cache under a name made from the settings, so asking for the
# same correction again is instant, and changing a setting makes a new one rather than using a
# stale copy. Without ffmpeg Video Editor says so and leaves the clip alone.
LENS_MAX = 0.9                      # the full slider, as ffmpeg lenscorrection's k1
STEADY_MIN, STEADY_MAX = 1, 10
RETIME_RATE = 48000                 # the sample rate a speed change is resampled around (R5-07)
RETIME_MAX_FPS = 120                # the most frames a second a sped-up copy is given
FFMPEG_MISSING = ("Steadying, straightening and exact speed need ffmpeg, which isn’t "
                  "installed on this computer. Install the ffmpeg package and try again.")
RETIME_AUTO = 180.0                 # footage up to this long is rendered as soon as its speed changes


def ffmpeg_path():
    """Where ffmpeg is, or None."""
    if os.name == "nt":
        import shutil
        return shutil.which("ffmpeg")
    for d in (os.environ.get("PATH") or "/usr/bin:/bin").split(os.pathsep):
        p = os.path.join(d, "ffmpeg")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def have_ffmpeg():
    return ffmpeg_path() is not None


def speed_of(c):
    """The clip’s speed, rounded so its sound can be resampled by a whole number of samples a
    second (R5-07). Every speed the ribbon offers already is."""
    try:
        sp = float(c.get("speed", 1.0) or 1.0)
    except (TypeError, ValueError):
        sp = 1.0
    sp = max(0.25, min(4.0, sp))
    return round(int(round(RETIME_RATE * sp)) / RETIME_RATE, 9)


def fix_settings(c):
    """(steady, amount, lens, speed, part) this clip wants rendered to a copy, or None if it wants
    nothing. `part` is the half of the film the clip actually uses — "v" picture, "a" sound, "av"
    both — so a clip whose sound plays from its own clip on a sound track (R5-05) renders only the
    half it shows, and the two halves of one piece of footage share one render when they can."""
    part = "a" if c.get("picture_clip") else ("v" if c.get("sound_elsewhere") else "av")
    steady = bool(c.get("steady")) and part != "a"
    try:
        lens = float(c.get("lens", 0.0) or 0.0)
    except (TypeError, ValueError):
        lens = 0.0
    lens = 0.0 if part == "a" else round(max(-1.0, min(1.0, lens)), 3)
    speed = speed_of(c)
    if not steady and abs(lens) < 1e-6 and abs(speed - 1.0) < 1e-9:
        return None
    try:
        amount = int(round(float(c.get("steady_amount", 5))))
    except (TypeError, ValueError):
        amount = 5
    amount = max(STEADY_MIN, min(STEADY_MAX, amount)) if steady else 5
    return (steady, amount, lens, speed, part)


def fix_dir():
    d = os.path.join(GLib.get_user_cache_dir(), "bpss-video", "fixed")
    os.makedirs(d, exist_ok=True)
    return d


def fix_path(uri, settings):
    """Where the corrected copy of this media with these settings lives."""
    import hashlib
    steady, amount, lens, speed, part = settings
    path = model.uri_to_path(uri) or uri
    try:
        st = os.stat(path)
        stamp = "%d-%d" % (st.st_size, int(st.st_mtime))
    except OSError:
        stamp = "0-0"
    # "alac": the copy's sound is lossless (R9-11), so copies made with AAC before are made again
    key = hashlib.sha1(("%s|%s|%d|%d|%.3f|%.6f|%s|alac"
                        % (uri, stamp, 1 if steady else 0, amount, lens, speed, part)).encode()).hexdigest()[:16]
    return os.path.join(fix_dir(), "%s.mp4" % key)


def lens_filter(lens):
    """ffmpeg's straightening. Positive takes the bulge out of a wide lens (barrel), negative
    takes the pinch out of a long one (pincushion)."""
    return "lenscorrection=k1=%.4f:k2=0:i=bilinear" % (lens * LENS_MAX)


def retime_filters(speed):
    """(picture, sound) ffmpeg filters that render a speed change into the copy itself (R5-07).

    The picture is restamped and the sound resampled: sound at time t lands at exactly t / speed,
    with nothing left to stretch at playing time, so picture and sound cannot drift apart. Measured
    against a clapperboard the sound sits within a sample of where it should, at every speed, and
    the gap does not wander along the clip the way a time-stretch’s does. The sound changes pitch
    with the speed, as tape does; that is the price of being exact.
    """
    rate = int(round(RETIME_RATE * speed))
    return ("setpts=PTS/%.9f" % speed,
            "aresample=%d,asetrate=%d,aresample=%d" % (RETIME_RATE, rate, RETIME_RATE))


def retime_fps(speed, fps):
    """The frames a second a sped-up copy is written at, so a fast-forward keeps its frames."""
    f = float(fps or 25) or 25.0
    return min(RETIME_MAX_FPS, round(f * speed, 3)) if speed > 1.0 else None


def steady_filters(amount, trf):
    """(the pass that looks, the pass that moves). amount 1..10: how much shake to take out."""
    a = max(STEADY_MIN, min(STEADY_MAX, int(amount)))
    smoothing = int(round(5 + a * 2.5))        # frames either side the camera path is averaged over
    return ("vidstabdetect=shakiness=%d:accuracy=15:result=%s" % (a, trf),
            "vidstabtransform=input=%s:smoothing=%d:optzoom=1:interpol=bilinear" % (trf, smoothing))


def _ffmpeg_run(args, duration, on_progress, stop, timeout, base=0.0, span=1.0):
    """Run ffmpeg, reporting how far through it is. True if it finished."""
    import subprocess
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, bufsize=1)
    end = time.time() + timeout
    try:
        for line in p.stdout:
            if stop and stop():
                p.terminate()
                return False
            if time.time() > end:
                p.terminate()
                return False
            if on_progress is not None and line.startswith("out_time_ms=") and duration > 0:
                try:
                    done = int(line.split("=", 1)[1]) / 1000000.0 / duration
                except ValueError:
                    continue
                on_progress(min(1.0, base + span * max(0.0, min(1.0, done))))
    finally:
        try:
            p.stdout.close()
        except OSError:
            pass
    try:
        return p.wait(timeout=30) == 0
    except Exception:       # noqa: BLE001
        p.kill()
        return False


def retime_in_preview():
    """Whether GES plays a clip's new speed itself. The GES of Ubuntu 22.04 (1.20) runs the
    picture at the new speed but stops reading the film at the clip's own length, so a 2× clip
    freezes halfway (R9-09); 1.22 and later get it right."""
    v = GES.version()
    return (v[0], v[1]) >= (1, 22)


def draft_path(uri, settings):
    """The quick, small copy at the new speed that the preview plays while the real one is made."""
    return fix_path(uri, settings)[:-4] + "-draft.mp4"


def draft_scale(info):
    w, h = float(info.get("width") or 0), float(info.get("height") or 0)
    return min(1.0, PROXY_WIDTH / max(w, h)) if w > 0 and h > 0 else 1.0


def make_fix(info, settings, on_progress=None, stop=None, timeout=3600, draft=False):
    """The corrected copy of this media: steadied, straightened, run at its new speed, or any mix
    of the three. Returns its path, or None if there is nothing to render, ffmpeg isn’t there or
    the copy couldn’t be made. An existing copy is used as it is.

    draft=True makes the preview's stand-in instead (R9-09): small, quickly encoded, and not
    steadied, which is the slow part. Exports never use it."""
    if settings is None or info.get("is_image"):
        return None
    exe = ffmpeg_path()
    if exe is None:
        return None
    steady, amount, lens, speed, part = settings
    picture = part != "a" and bool(info.get("has_video"))
    sound = part != "v" and bool(info.get("has_audio"))
    if not picture and not sound:
        return None
    out = draft_path(info["uri"], settings) if draft else fix_path(info["uri"], settings)
    if draft:
        steady = False
    if os.path.exists(out) and os.path.getsize(out) > 0:
        if on_progress is not None:
            on_progress(1.0)
        return out
    src = model.uri_to_path(info["uri"])
    if not src or not os.path.exists(src):
        return None
    retimed = abs(speed - 1.0) > 1e-9
    vmove, amove = retime_filters(speed)
    dur = float(info.get("duration") or 0) / (speed if retimed else 1.0)
    part_file = out + ".part"
    trf = out + ".trf"
    look_share = 0.5 if (steady and picture) else 0.0
    ok = True
    if steady and picture:
        look, move = steady_filters(amount, trf)
        ok = _ffmpeg_run([exe, "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1",
                          "-i", src, "-vf", look, "-an", "-f", "null", "-"],
                         float(info.get("duration") or 0), on_progress, stop, timeout, 0.0, look_share)
    args = [exe, "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-i", src]
    chains, maps = [], []
    if picture:
        v = []
        if steady:
            v.append(steady_filters(amount, trf)[1])
        if abs(lens) > 1e-6:
            v.append(lens_filter(lens))
        if retimed:
            v.append(vmove)
        if draft and draft_scale(info) < 1.0:
            v.append("scale=trunc(iw*%f/2)*2:trunc(ih*%f/2)*2" % (draft_scale(info), draft_scale(info)))
        v.append("format=yuv420p")
        chains.append("[0:v]%s[v]" % ",".join(v))
        maps += ["-map", "[v]"]
        rate = retime_fps(speed, info.get("fps")) if retimed else None
        if rate:
            maps += ["-r", "%g" % rate]
    else:
        maps.append("-vn")
    if sound:
        chains.append("[0:a]%s[a]" % (amove if retimed else "anull"))
        maps += ["-map", "[a]"]
    else:
        maps.append("-an")
    args += ["-filter_complex", ";".join(chains)] + maps
    if picture:
        args += ["-c:v", "libx264", "-preset", "ultrafast" if draft else "veryfast", "-crf", "30" if draft else "20"]
    if sound:
        # lossless sound (ALAC), so a cut inside a sped-up clip lands on the sample rather than on an
        # AAC frame that comes back with its first milliseconds missing (R9-11)
        args += ["-c:a", "alac"]
    args += ["-movflags", "+faststart", "-f", "mp4", part_file]
    if ok:
        ok = _ffmpeg_run(args, dur, on_progress, stop, timeout, look_share, 1.0 - look_share)
    if os.path.exists(trf):
        os.remove(trf)
    if ok and os.path.exists(part_file) and os.path.getsize(part_file) > 0:
        os.replace(part_file, out)
        if on_progress is not None:
            on_progress(1.0)
        return out
    if os.path.exists(part_file):
        os.remove(part_file)
    return None


def fixed_copy(uri, c):
    """The corrected copy to play for this clip, if one has been made, else None."""
    want = fix_settings(c)
    if want is None:
        return None
    p = fix_path(uri, want)
    return p if os.path.exists(p) and os.path.getsize(p) > 0 else None


def draft_copy(uri, c):
    """The preview's quick copy of this clip at its new speed, if one has been made (R9-09)."""
    want = fix_settings(c)
    if want is None:
        return None
    p = draft_path(uri, want)
    return p if os.path.exists(p) and os.path.getsize(p) > 0 else None


def forget_fixes():
    """Throw the corrected copies away (they are rendered again when asked for)."""
    import shutil
    d = os.path.join(GLib.get_user_cache_dir(), "bpss-video", "fixed")
    n = len([f for f in os.listdir(d) if f.endswith(".mp4")]) if os.path.isdir(d) else 0
    shutil.rmtree(d, ignore_errors=True)
    return n


def asset(uri):
    a = _assets.get(uri)
    if a is None:
        a = _assets[uri] = GES.UriClipAsset.request_sync(uri)
    return a


# ------------------------------------------------------------------ building a timeline
VTYPES = {"crossfade": ("CROSSFADE", False), "wipe-right": ("BAR_WIPE_LR", False), "wipe-left": ("BAR_WIPE_LR", True),
          "wipe-down": ("BAR_WIPE_TB", False), "wipe-up": ("BAR_WIPE_TB", True), "box": ("BOX_WIPE_TL", False),
          "clock": ("CLOCK_CW12", False), "iris": ("IRIS_RECT", False)}
HALIGN = {"left": "LEFT", "center": "CENTER", "right": "RIGHT"}
VALIGN = {"top": "TOP", "center": "CENTER", "bottom": "BOTTOM"}


def argb(hexstr):
    """'#aarrggbb' (or '#rrggbb') as the 32-bit ARGB number GES wants."""
    h = hexstr.lstrip("#")
    if len(h) == 6:
        h = "ff" + h
    return GObject.Value(GObject.TYPE_UINT, int(h, 16) & 0xFFFFFFFF)   # a plain int overflows gint


def make_timeline(width, height, fps):
    init()
    tl = GES.Timeline.new_audio_video()
    for t in tl.get_tracks():
        if t.get_property("track-type") == GES.TrackType.VIDEO:
            t.set_restriction_caps(Gst.Caps.from_string(
                "video/x-raw,width=%d,height=%d,framerate=%d/1" % (width, height, int(fps))))
    return tl


def _children(clip, kind):
    return [e for e in clip.get_children(False) if isinstance(e, kind)]


def _control(element, prop, points, absolute=True):
    """Keyframes [(time ns from the element's in point, value)] on a child property."""
    cs = GstController.InterpolationControlSource()
    cs.set_property("mode", GstController.InterpolationMode.LINEAR)
    for t, v in points:
        cs.set(int(t), float(v))
    element.set_control_source(cs, prop, "direct-absolute" if absolute else "direct")
    return cs


def _piecewise(points, t):
    """Value of a piecewise-linear function [(t, v)] at t (flat outside)."""
    if not points:
        return 1.0
    if t <= points[0][0]:
        return points[0][1]
    for (a, va), (b, vb) in zip(points, points[1:]):
        if a <= t <= b:
            return va if b - a < 1e-9 else va + (vb - va) * (t - a) / (b - a)
    return points[-1][1]


def gain_points(project, c, cross_in=0.0, cross_out=0.0):
    """The clip's loudness through time: its volume × volume points × fades (and crossfades) × the
    music-bed dip. [(seconds into the clip, gain)]."""
    d = c["duration"]
    fade = []
    fi, fo = max(c.get("fade_in", 0), cross_in), max(c.get("fade_out", 0), cross_out)
    if fi > 0:
        fade += [(0.0, 0.0), (min(fi, d), 1.0)]
    if fo > 0:
        fade += [(max(0.0, d - fo), 1.0), (d, 0.0)]
    fade.sort()
    kf = [tuple(p) for p in c.get("keyframes", [])]
    duck = project.duck_points(c) if c.get("music_bed") else []
    times = {0.0, d}
    for pts in (fade, kf, duck):
        times.update(t for t, _v in pts if 0 <= t <= d)
    out = []
    for t in sorted(times):
        g = c.get("volume", 1.0) * _piecewise(fade, t) * (_piecewise(kf, t) if kf else 1.0) * \
            (_piecewise(duck, t) if duck else 1.0)
        out.append((t, g))
    return out


def alpha_points(c, dip_in=0.0, dip_out=0.0):
    d = c["duration"]
    fi = max(c.get("fade_in", 0.0), dip_in)
    fo = max(c.get("fade_out", 0.0), dip_out)
    if fi <= 0 and fo <= 0:
        return None
    pts = []
    if fi > 0:
        pts += [(0.0, 0.0), (fi, 1.0)]
    else:
        pts += [(0.0, 1.0)]
    if fo > 0:
        pts += [(max(fi, d - fo), 1.0), (d, 0.0)]
    else:
        pts += [(d, 1.0)]
    return pts


def crop_of(c):
    """The clip's crop as fractions (left, right, top, bottom), never more than leaves a picture."""
    cr = c.get("crop") or {}
    try:
        v = [max(0.0, min(0.9, float(cr.get(k, 0) or 0))) for k in "lrtb"]
    except (TypeError, ValueError):
        return (0.0, 0.0, 0.0, 0.0)
    if v[0] + v[1] > 0.9:
        v[1] = max(0.0, 0.9 - v[0])
    if v[2] + v[3] > 0.9:
        v[3] = max(0.0, 0.9 - v[2])
    return tuple(v)


def shown_size(media):
    """(w, h) of the picture as it is shown: at the width its pixels are meant to be shown, and
    turned the way its camera says. A crop is of this picture (its sides are the sides you see)."""
    mw, mh = float(media.get("width") or 0), float(media.get("height") or 0)
    mw *= float(media.get("par") or 1.0)
    if media.get("turn") in (90, 270):
        return (mh, mw)
    return (mw, mh)


def picture_size(media, c):
    """(w, h) of what the clip shows: the picture after its crop, at the width its pixels are meant
    to be shown and turned upright. None when the media's size isn't known."""
    mw, mh = float((media or {}).get("width") or 0), float((media or {}).get("height") or 0)
    if mw <= 0 or mh <= 0:
        return None
    l, r, t, b = crop_of(c)
    sw, sh = shown_size(media)
    return (sw * (1.0 - l - r), sh * (1.0 - t - b))


def fitted(media, c, width, height):
    """(w, h) of the clip's picture in the frame, keeping its own shape (R9-17, R9-20): fitted
    whole, or with framing "fill" (R10-01) covering the frame, its overhang cut off at the edges.
    None when the media's size isn't known."""
    ps = picture_size(media, c)
    if ps is None:
        return None
    dw, dh = ps
    pick = max if c.get("framing") == "fill" else min
    k = pick(width / dw, height / dh)
    return (dw * k, dh * k)


INSET_BORDERS = {0: 0.0, 1: 0.004, 2: 0.008, 3: 0.014}      # of the frame's short side


def inset_rect(media, c, width, height):
    """(x, y, w, h, border) of an inset clip in the frame (R10-02), border in the picture's own
    pixels; None when the clip fills the frame or its size isn't known. The inset keeps the
    picture's shape inside a box `size` of the frame each way, and sits at x, y in the room
    left inside a margin."""
    ins = model.inset_of(c)
    ps = picture_size(media, c) if c["kind"] == "media" else None
    if ins is None or ps is None:
        return None
    dw, dh = ps
    k = min(ins["size"] * width / dw, ins["size"] * height / dh)
    out_b = INSET_BORDERS.get(ins["border"], 0.0) * min(width, height)
    b = 0
    if out_b > 0:
        b = max(1, int(round(out_b / k)))
        k = min(ins["size"] * width / (dw + 2 * b), ins["size"] * height / (dh + 2 * b))
    w, h = (dw + 2 * b) * k, (dh + 2 * b) * k
    m = 0.03 * min(width, height) if ins["size"] < 0.999 else 0.0
    x = m + (width - 2 * m - w) * ins["x"]
    y = m + (height - 2 * m - h) * ins["y"]
    return (int(round(x)), int(round(y)), max(2, int(round(w))), max(2, int(round(h))), b)


def _place(project, c, vs, width, height, media=None):
    """Zoom, crop and pan-and-zoom (R3-03) through the picture's position and size; an inset
    (R10-02) has its own place and size, and no zoom."""
    ins = inset_rect(media, c, width, height) if c["kind"] == "media" else None
    if ins is not None:
        for prop, v in zip(("posx", "posy", "width", "height"), ins[:4]):
            vs.set_child_property(prop, v)
        return
    z = max(1.0, float(c.get("zoom", 1.0)))
    pz = c.get("panzoom")
    fit = fitted(media, c, width, height) if c["kind"] == "media" else None
    shaped = fit is not None and (any(crop_of(c)) or abs(float(media.get("par") or 1.0) - 1.0) > 1e-3
                                  or (media.get("upright") is False and media.get("turn") in (90, 270))
                                  or c.get("framing") == "fill")
    if z == 1.0 and not pz and not shaped:
        return
    # the box the picture is drawn in is the picture's own shape: handed the frame's shape, a photo
    # that isn't 16:9 was stretched to it the moment it was zoomed or cropped
    bw, bh = fit if fit is not None else (float(width), float(height))

    def rect(zoom, fx=0.5, fy=0.5):
        w, h = int(round(bw * zoom)), int(round(bh * zoom))
        return (int(round((width - w) * fx)), int(round((height - h) * fy)), w, h)
    inp = ns(c["inpoint"]) if c["kind"] == "media" else 0
    if pz:
        a, b = {"in": (rect(z), rect(z * 1.3)), "out": (rect(z * 1.3), rect(z)),
                "left": (rect(z * 1.2, 1.0), rect(z * 1.2, 0.0)), "right": (rect(z * 1.2, 0.0), rect(z * 1.2, 1.0))}[pz]
        end = inp + ns(c["duration"] * c.get("speed", 1.0))
        for i, prop in enumerate(("posx", "posy", "width", "height")):
            _control(vs, prop, [(inp, a[i]), (end, b[i])])
    else:
        x, y, w, h = rect(z)
        for prop, v in (("posx", x), ("posy", y), ("width", w), ("height", h)):
            vs.set_child_property(prop, v)


# ---------------------------------------------------------------- chroma key (R4-02)
CHROMA_COLORS = [("Green", "green"), ("Blue", "blue")]


def chroma_target(name):
    """The colour being keyed out, as (r, g, b) 0..255."""
    if isinstance(name, str) and name.startswith("#") and len(name) == 7:
        return tuple(int(name[i:i + 2], 16) for i in (1, 3, 5))
    return (0, 0, 255) if name == "blue" else (0, 255, 0)


def chroma_effect(c):
    """The alpha element that keys this clip's background out, or None."""
    if not c.get("chroma"):
        return None
    r, g, b = chroma_target(c.get("chroma_color", "green"))
    tol = float(c.get("chroma_tolerance", 20.0))
    soft = float(c.get("chroma_softness", 2.0))
    edge = int(c.get("chroma_edges", 100))
    # custom with the exact colour: green and blue are the same element's own presets
    key = ("alpha method=custom target-r=%d target-g=%d target-b=%d angle=%g noise-level=%g "
           "black-sensitivity=%d white-sensitivity=%d" % (r, g, b, tol, soft, edge, edge))
    try:
        spill = max(0.0, min(1.0, float(c.get("chroma_spill", 0.0) or 0.0)))
    except (TypeError, ValueError):
        spill = 0.0
    if spill > 0.0:
        from . import despill
        if despill.available():
            # after the key, so the screen is keyed on its own colour first (R4-02)
            key += " ! " + despill.description(max(range(3), key=lambda i: (r, g, b)[i]), spill)
    return key


def speed_filter(sp):
    """How a clip’s sound is sped up or slowed down while nothing has been rendered (R5-05).

    `pitch` stretches the sound with WSOLA and holds its pitch. Its time map is not quite linear:
    measured against a clapperboard it wanders by 12 ms at 2x and 25 ms at half speed, so a
    speed-changed clip’s sound and picture disagree by up to about half a frame, and not always in
    the same direction. Two exact alternatives were measured and neither survives a render. `speed`
    resamples exactly but stalls inside GES: an export never reaches the end. Declaring a lower
    sample rate and resampling back is exact in a plain pipeline too, but GES cuts the clip’s sound
    to the clip’s own length, so the sound ends early instead of stretching — a spread of 1.2 s.

    So the exact answer is not a filter at all: the speed is rendered into a copy of the footage
    and that copy plays at its own pace, which is R5-07 and what a clip normally gets. This is what
    the preview falls back on in the moments before that copy exists, and where ffmpeg is missing.
    """
    return "pitch tempo=%f" % sp


def title_markup(c):
    """A title's words as the markup GES draws. The words are escaped: an ampersand or an angle
    bracket in them used to make the whole title vanish (R9-06). A see-through background colour
    becomes a box behind the words, which lower thirds and captions never had (R9-21)."""
    text = c.get("text", "") or ""
    bgs = (c.get("bg_color") or "#ff000000").lstrip("#")
    alpha = int(bgs[:2], 16) if len(bgs) == 8 else 255
    rgb = bgs[2:] if len(bgs) == 8 else bgs
    lines = text.split("\n")
    if 0 < alpha < 255 and text.strip():
        pct = max(1, min(100, int(round(alpha * 100.0 / 255.0))))
        return "\n".join('<span background="#%s" bgalpha="%d%%"> %s </span>' % (rgb, pct, GLib.markup_escape_text(ln))
                         if ln.strip() else "" for ln in lines)
    return GLib.markup_escape_text(text)


def _effects(project, c, clip, media):
    key = chroma_effect(c)
    if key:
        clip.add(GES.Effect.new(key))
    col = c.get("color") or {}
    if any(abs(col.get(k, d) - d) > 1e-6 for k, d in (("brightness", 0.0), ("contrast", 1.0), ("saturation", 1.0), ("hue", 0.0))):
        clip.add(GES.Effect.new("videobalance brightness=%f contrast=%f saturation=%f hue=%f" % (
            col.get("brightness", 0.0), col.get("contrast", 1.0), col.get("saturation", 1.0), col.get("hue", 0.0))))
    l, r, t, b = crop_of(c)
    if media and (l or r or t or b) and (media.get("width") or 0) > 0:
        # the crop works on the picture after it has been turned upright: on a phone film shot
        # upright its sides are the sides you see, and its pixels are counted that way round
        mw, mh = media["width"], media["height"]
        if media.get("turn") in (90, 270):
            mw, mh = mh, mw
        clip.add(GES.Effect.new("videocrop left=%d right=%d top=%d bottom=%d" % (
            int(l * mw), int(r * mw), int(t * mh), int(b * mh))))


def build(project, tl, width=None, height=None, proxies=False, preview=False):
    """Put the project's tracks on the timeline (replacing what was there). Returns {clip id: GES
    clip}. proxies=True uses the small copies where they have been made (R4-04): the preview asks
    for that, an export never does. preview=True also plays the quick copy of a new speed that is
    still being rendered (R9-09)."""
    init()
    width = width or project.width
    height = height or project.height
    for layer in list(tl.get_layers()):
        tl.remove_layer(layer)
    # Picture tracks get two layers. A crossfade puts the second clip on the other layer and fades
    # the upper one's opacity across the overlap: an even mix all the way (GES's own crossfade dips
    # the outgoing picture). Wipes stay on one layer, where GES draws them where clips overlap.
    layers = {}
    for name in model.TRACKS:          # first track = top layer
        layers[name] = [tl.append_layer() for _ in range(2 if name in model.PICTURE_TRACKS else 1)]
        for layer in layers[name]:
            layer.set_auto_transition(name in model.PICTURE_TRACKS)
    made = {}
    build.bad = []          # names of clips left out because their file couldn't be read (R9-03)
    for name in model.TRACKS:
        clips = project.track(name)
        extra, slot, prev = {}, {}, None
        for c in clips:
            e = extra.setdefault(c["id"], {"alpha_in": 0.0, "alpha_out": 0.0, "gain_in": 0.0, "gain_out": 0.0})
            s = slot[prev["id"]] if prev else 0
            tr = c.get("transition")
            if tr and prev is not None and name in model.PICTURE_TRACKS:
                d, pe = tr["duration"], extra[prev["id"]]
                if tr["type"] == "dip-black":
                    e["alpha_in"] = max(e["alpha_in"], d / 2)
                    pe["alpha_out"] = max(pe["alpha_out"], d / 2)
                elif tr["type"] == "crossfade":
                    s = 1 - s
                    if s == 0:
                        e["alpha_in"] = d          # on top: fades in over the clip before
                    else:
                        pe["alpha_out"] = d        # the clip before is on top: it fades out
                    e["gain_in"], pe["gain_out"] = d, d
            if prev is not None and name in ("audio", "music"):
                # sounds that overlap cross over: under a picture's crossfade or wipe the two
                # sounds used to play on top of each other at full level (R9-12)
                over = model.end_of(prev) - c["start"]
                if over > 0.02:
                    over = min(over, c["duration"], prev["duration"])
                    e["gain_in"] = max(e["gain_in"], over)
                    extra[prev["id"]]["gain_out"] = max(extra[prev["id"]]["gain_out"], over)
            slot[c["id"]] = s
            prev = c
        for c in clips:
            layer = layers[name][slot[c["id"]]]
            try:
                g = _add(project, layer, name, c, width, height, extra[c["id"]], proxies, preview)
            except GLib.Error:
                g = None
                build.bad.append(c.get("name") or "a clip")
            if g is not None:
                made[c["id"]] = g
        # wipes and the like: the transition GES made where two clips overlap
        trans = [x for lay in layers[name] for x in lay.get_clips() if isinstance(x, GES.TransitionClip)]
        for c in clips:
            tr = c.get("transition")
            if not tr or tr["type"] in ("dip-black", "crossfade"):
                continue
            vname, invert = VTYPES.get(tr["type"], ("CROSSFADE", False))
            vtype = getattr(GES.VideoStandardTransitionType, vname, GES.VideoStandardTransitionType.CROSSFADE)
            for t in trans:
                if abs(t.get_start() - ns(c["start"])) < SECOND // 50:
                    t.set_property("vtype", vtype)
                    for el in t.get_children(False):
                        if isinstance(el, GES.VideoTransition):
                            el.set_inverted(invert) if hasattr(el, "set_inverted") else None
    tl.commit()
    return made


def _add(project, layer, track, c, width, height, ex, proxies=False, preview=False):
    if c["kind"] == "media":
        media = project.media_by_uri(c["media"])
        if media is None or not os.path.exists(model.uri_to_path(c["media"]) or ""):
            return None
        uri = c["media"]
        want = fix_settings(c)
        fixed = fixed_copy(uri, c)
        if fixed is None and preview and not media.get("is_image"):
            fixed = draft_copy(uri, c)
            if fixed is not None:
                k = draft_scale(media)
                media = dict(media, width=int(media.get("width") or 0) * k, height=int(media.get("height") or 0) * k)
        late = float(media.get("offset") or 0.0)        # an MPEG file's clock starts past zero (R9-18)
        if media.get("is_image"):
            still = still_copy(uri)
            if still is not None:
                uri = GLib.filename_to_uri(still[0], None)
                media = dict(media, width=still[1], height=still[2], turn=0)
        elif fixed is None and track in ("audio", "music") and wants_sound_copy(media):
            sc = sound_copy(uri)
            if sc is not None:
                uri = GLib.filename_to_uri(sc, None)     # the lossless copy: cuts to the sample (R9-11)
        # a copy that was rendered at the clip’s speed already runs at it, so nothing stretches it
        # again at playing time (R5-07)
        retimed = fixed is not None and want is not None and abs(want[3] - 1.0) > 1e-9
        if fixed is not None:
            # steadied, straightened, retimed (R4-07, R5-07): that copy is the film now, so no small copy
            uri = GLib.filename_to_uri(fixed, None)
        elif proxies and media.get("has_video") and not media.get("is_image"):
            # the small copy, where one has been made: same film, fewer pixels to push (R4-04)
            pp = proxy_path(uri)
            if os.path.exists(pp):
                uri = GLib.filename_to_uri(pp, None)
                pw, ph = proxy_size(media)
                media = dict(media, width=pw, height=ph, upright=False)
        a = asset(uri)
        if track in model.PICTURE_TRACKS and c.get("hidden"):
            # a hidden picture (R10-04) is left out; its sound, if it has its own, still plays
            if not media.get("has_audio") or c.get("sound_elsewhere") or media.get("is_image"):
                return None
            track = "audio"
        if track in ("audio", "music"):
            types = GES.TrackType.AUDIO
        elif c.get("sound_elsewhere"):
            types = GES.TrackType.VIDEO       # its sound is its own clip on a sound track (R5-05)
        else:
            types = GES.TrackType.UNKNOWN
        sp = float(c.get("speed", 1.0))
        inpoint, mdur = c["inpoint"], float(media["duration"])
        if fixed is None:
            inpoint, mdur = inpoint + late, mdur + late
        if retimed:
            sp = want[3]
            inpoint, mdur, sp = c["inpoint"] / sp, mdur / sp, 1.0
        span = c["duration"] * sp
        if not media.get("is_image"):
            span = min(span, max(0.04, mdur - inpoint))
        # A film whose sound stays with its picture still gets its sound from the lossless copy,
        # as a sound-only clip beside the picture, so its cuts are clean too (R9-11).
        apart = None
        if (fixed is None and track in model.PICTURE_TRACKS and types == GES.TrackType.UNKNOWN
                and media.get("has_video") and wants_sound_copy(media) and abs(sp - 1.0) < 1e-6):
            sc = sound_copy(c["media"])
            if sc is not None:
                apart, types = GLib.filename_to_uri(sc, None), GES.TrackType.VIDEO
        clip = layer.add_asset(a, ns(c["start"]), 0 if media.get("is_image") else ns(inpoint), ns(span), types)
        if clip is None:
            return None
        sound_of = clip
        if apart is not None:
            sound_of = layer.add_asset(asset(apart), ns(c["start"]), ns(inpoint), ns(span), GES.TrackType.AUDIO) or clip
        if abs(sp - 1.0) > 1e-6:
            if media.get("has_video") and track in model.PICTURE_TRACKS:
                clip.add(GES.Effect.new("videorate rate=%f" % sp))
            if media.get("has_audio"):
                clip.add(GES.Effect.new(speed_filter(sp)))
            clip.set_duration(ns(c["duration"]))
        if track in model.PICTURE_TRACKS:
            ir = inset_rect(media, c, width, height)
            if ir is not None and ir[4] > 0:
                # the inset's border (R10-02): added first, so it frames the picture after its
                # crop and key
                b = ir[4]
                clip.add(GES.Effect.new("videobox left=%d right=%d top=%d bottom=%d fill=white" % (-b, -b, -b, -b)))
            _effects(project, c, clip, media)
            if media.get("upright") is False and media.get("turn") in (90, 270):
                # the small copy is stored the way the camera held it and doesn't say which way is
                # up, so the preview of a phone film shot upright turns it here. The effect added
                # last works on the picture first, so the crop is of the upright picture.
                clip.add(GES.Effect.new("videoflip method=%s" % ("clockwise" if media["turn"] == 90 else "counterclockwise")))
        inp = 0 if media.get("is_image") else ns(inpoint)
        for vs in _children(clip, GES.VideoSource):
            ap = alpha_points(c, ex["alpha_in"], ex["alpha_out"])
            if ap:
                _control(vs, "alpha", [(inp + ns(t * sp), v) for t, v in ap], absolute=False)
            _place(project, c, vs, width, height, media)
        for au in _children(sound_of, GES.AudioSource):
            if c.get("muted"):
                au.set_child_property("mute", True)
            pts = gain_points(project, c, ex["gain_in"], ex["gain_out"])
            if len(pts) > 1 and any(abs(v - 1.0) > 1e-6 for _t, v in pts):
                _control(au, "volume", [(inp + ns(t * sp), v) for t, v in pts])
        return clip
    # titles, lower thirds, captions: text drawn by GES over what's below (R3-04)
    clip = GES.TitleClip()
    clip.set_start(ns(c["start"]))
    clip.set_duration(ns(c["duration"]))
    layer.add_clip(clip)
    clip.set_child_property("text", title_markup(c))
    clip.set_child_property("font-desc", c.get("font", "Sans Bold 48"))
    clip.set_child_property("color", argb(c.get("text_color", "#ffffffff")))
    bgs = c.get("bg_color", "#ff000000").lstrip("#")
    bg_alpha = int(bgs[:2], 16) if len(bgs) == 8 else 255
    if bg_alpha >= 255:
        # a title card: the colour fills the frame
        clip.set_child_property("foreground-color", argb("#" + bgs))
    else:
        # lower thirds and captions: the picture shows through; a shaded box sits behind the words
        # lower thirds and captions: the picture shows through; title_markup puts a box of the
        # background colour behind the words
        clip.set_child_property("foreground-color", argb("#00000000"))
    try:
        clip.set_child_property("pattern", 17)       # videotestsrc solid-color: the background
    except Exception:       # noqa: BLE001
        pass
    clip.set_child_property("halignment", getattr(GES.TextHAlign, HALIGN.get(c.get("halign", "center"), "CENTER")))
    clip.set_child_property("valignment", getattr(GES.TextVAlign, VALIGN.get(c.get("valign", "center"), "CENTER")))
    clip.set_child_property("draw-shadow", c["kind"] != "title")
    for vs in _children(clip, GES.VideoSource):
        ap = alpha_points(c, ex["alpha_in"], ex["alpha_out"])
        if ap:
            _control(vs, "alpha", [(ns(t), v) for t, v in ap], absolute=False)
    return clip


# ------------------------------------------------------------------ preview
def level_values(st):
    """A level message as (peak dB, rms dB) for each channel, loudest first channel order kept."""
    out = []
    peak = st.get_value("peak") or []
    rms = st.get_value("rms") or []
    for i in range(max(len(peak), len(rms))):
        p = float(peak[i]) if i < len(peak) else -100.0
        r = float(rms[i]) if i < len(rms) else -100.0
        out.append((p, r))
    return out


def db_to_bar(db):
    """A decibel reading as 0..1 for a meter: -60 dB and below is nothing, 0 dB is full."""
    if db is None or db <= -60.0:
        return 0.0
    return min(1.0, (db + 60.0) / 60.0)


class Preview:
    """A pipeline that plays the project; widget is the picture (or None without gtksink)."""

    def __init__(self, project, on_event=None, on_widget=None):
        init()
        self.project = project
        self.on_event = on_event or (lambda ev, val=None: None)
        self.timeline = make_timeline(project.width, project.height, project.fps)
        self.pipeline = GES.Pipeline()
        self.pipeline.set_timeline(self.timeline)
        self.pipeline.set_mode(GES.PipelineFlags.FULL_PREVIEW)
        sink_name = os.environ.get("BPSS_VIDEO_VIDEOSINK", "gtksink")
        self.sink = Gst.ElementFactory.make(sink_name) or Gst.ElementFactory.make("gtksink")
        self.widget = None
        if self.sink is not None:
            if self.sink.find_property("sync"):
                self.sink.set_property("sync", True)
            self.pipeline.preview_set_video_sink(self.sink)
            if self.sink.find_property("widget"):
                self.widget = self.sink.get_property("widget")
        # The picture widget goes into the window before the pipeline starts. Started first, with a
        # film already on the timeline, the sink found its widget homeless and opened a window of
        # its own for it: the preview in the editor then stayed black (R9-30).
        if on_widget is not None:
            on_widget(self.widget)
        # the sound goes through a level meter, so the window can show how loud it is (R4-01)
        a = os.environ.get("BPSS_VIDEO_AUDIOSINK") or "autoaudiosink"
        self.level = None
        try:
            abin = Gst.parse_bin_from_description(
                "level name=lvl interval=50000000 post-messages=true ! audioconvert ! %s name=asink" % a, True)
        except GLib.Error:
            abin = None
        if abin is not None:
            asink = abin.get_by_name("asink")
            if asink is not None and asink.find_property("sync"):
                asink.set_property("sync", True)      # a stand-in sink still plays in real time
            self.level = abin.get_by_name("lvl")
            self.pipeline.preview_set_audio_sink(abin)
        elif os.environ.get("BPSS_VIDEO_AUDIOSINK"):
            asink = Gst.ElementFactory.make(a)
            if asink is not None and asink.find_property("sync"):
                asink.set_property("sync", True)
            self.pipeline.preview_set_audio_sink(asink)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._message)
        self.rate = 1.0
        self._pos = 0.0
        self.state = "paused"
        # loading media runs the main loop for a moment: a seek that comes in then waits for the rebuild
        self.building = False
        self._pending_seek = None
        self.quality = 1
        self.proxies = False
        self.bad = []
        self._size = (project.width, project.height, 1)
        self.refresh()
        self.pipeline.set_state(Gst.State.PAUSED)

    def _message(self, bus, msg):
        t = msg.type
        if t == Gst.MessageType.EOS:
            self.pause()
            self.on_event("eos")
        elif t == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            self.on_event("error", err.message)
        elif t == Gst.MessageType.ELEMENT:
            st = msg.get_structure()
            if st is not None and st.get_name() == "level":
                self.on_event("level", level_values(st))

    def set_proxies(self, on):
        """Edit through the small copies, or the originals (R4-04)."""
        on = bool(on)
        if on == getattr(self, "proxies", False):
            return on
        self.proxies = on
        self.refresh()
        return on

    def set_quality(self, divisor):
        """Play the preview at full size (1), half (2) or quarter (4). The project and every
        export keep their own size; only what the pipeline has to draw gets smaller (R4-04)."""
        if divisor not in (1, 2, 4):
            return getattr(self, "quality", 1)       # anything else: leave it as it is
        d = divisor
        if d == getattr(self, "quality", 1):
            return d
        self.quality = d
        self._size = None       # make _refresh set the caps again
        self.refresh()
        return d

    def preview_size(self):
        """The size the preview is drawing at."""
        d = max(1, getattr(self, "quality", 1))
        w = max(16, (self.project.width // d) // 2 * 2)
        h = max(16, (self.project.height // d) // 2 * 2)
        return w, h

    def refresh(self):
        """The project changed: rebuild the timeline in place and stay where we were."""
        if self.building:
            return
        self.building = True
        try:
            self._refresh()
        finally:
            self.building = False
        if self._pending_seek is not None:
            target, self._pending_seek = self._pending_seek, None
            self.seek(*target)

    def _refresh(self):
        pos = self.position()
        want = (self.project.width, self.project.height, getattr(self, "quality", 1))
        if want != self._size:
            self._size = want
            pw, ph = self.preview_size()
            for t in self.timeline.get_tracks():
                if t.get_property("track-type") == GES.TrackType.VIDEO:
                    t.set_restriction_caps(Gst.Caps.from_string(
                        "video/x-raw,width=%d,height=%d,framerate=%d/1" % (pw, ph, int(self.project.fps))))
        # The old clips are freed by the rebuild: the pipeline stops first (READY) so no streaming
        # thread is still using them, then prerolls the new timeline.
        if self.state == "playing":
            self.pause()
        self.pipeline.set_state(Gst.State.READY)
        self.pipeline.get_state(5 * SECOND)
        build(self.project, self.timeline, proxies=self.proxies, preview=True)
        self.bad = list(build.bad)
        self.timeline.commit()
        self.pipeline.set_state(Gst.State.PAUSED)
        # not a blocking wait: GTK's video sink shows frames through the main loop
        self._wait_ready()
        self.building = False
        self.seek(min(pos, max(0.0, self.duration())))
        self.building = True

    def duration(self):
        return self.timeline.get_duration() / SECOND

    def position(self):
        """The playhead. While paused it is where we last put it (GES answers a position query late
        after a seek); while playing it is what the pipeline says."""
        if self.state != "playing":
            return self._pos
        try:
            ok, p = self.pipeline.query_position(Gst.Format.TIME)
        except Exception:       # noqa: BLE001
            return 0.0
        if ok and p >= 0:
            self._pos = p / SECOND
        return self._pos

    def _wait_ready(self, timeout=3.0, async_done=False):
        """Wait for the pipeline to settle (or a seek to finish) while letting the main loop run:
        GTK's video sink hands each frame to the main thread, so blocking it would deadlock."""
        ctx = GLib.MainContext.default()
        bus = self.pipeline.get_bus()
        end = GLib.get_monotonic_time() + int(timeout * 1e6)
        while GLib.get_monotonic_time() < end:
            if async_done:
                if bus.pop_filtered(Gst.MessageType.ASYNC_DONE) is not None:
                    return True
            elif self.pipeline.get_state(0)[0] != Gst.StateChangeReturn.ASYNC:
                return True
            if not ctx.iteration(False):
                GLib.usleep(2000)
        return False

    def seek(self, secs, accurate=True):
        if self.building:
            self._pending_seek = (secs, accurate)
            self._pos = secs
            return
        secs = max(0.0, min(secs, self.duration()))
        self._wait_ready()                              # a seek before the pipeline is ready is lost
        flags = Gst.SeekFlags.FLUSH | (Gst.SeekFlags.ACCURATE if accurate else Gst.SeekFlags.KEY_UNIT)
        bus = self.pipeline.get_bus()
        while bus.pop_filtered(Gst.MessageType.ASYNC_DONE) is not None:    # old ones from earlier seeks
            pass
        if abs(self.rate - 1.0) > 1e-6 and self.state == "playing":
            self.pipeline.seek(self.rate, Gst.Format.TIME, flags, Gst.SeekType.SET, ns(secs), Gst.SeekType.NONE, -1)
        else:
            self.pipeline.seek_simple(Gst.Format.TIME, flags, ns(secs))
        if self.state != "playing":
            # paused: wait for the new frame to be ready, so the picture and a snapshot match the playhead
            self._wait_ready(async_done=True)
        self._pos = secs
        self.on_event("position", secs)

    def step(self, frames):
        self.pause()
        self.seek(self.position() + frames / float(self.project.fps))

    def play(self, rate=1.0):
        if self.position() >= self.duration() - 0.05:
            self.seek(0)
        at = self.position()
        self.rate = rate
        if abs(rate - 1.0) > 1e-6:
            # Set the speed while still paused. Going to PLAYING first would play at normal speed
            # until the seek landed, and the wait for it lets the main loop in: an event arriving
            # then (the end of the project, a key) would find the window half started.
            self._wait_ready()                          # a seek before the pipeline is ready is lost
            bus = self.pipeline.get_bus()
            while bus.pop_filtered(Gst.MessageType.ASYNC_DONE) is not None:
                pass
            self.pipeline.seek(rate, Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
                               Gst.SeekType.SET, ns(at), Gst.SeekType.NONE, -1)
            self._wait_ready(async_done=True)
            self._pos = at
        self.state = "playing"
        self.pipeline.set_state(Gst.State.PLAYING)
        self.on_event("state", "playing")

    def pause(self):
        self.position()                                 # remember where playing got to
        self.pipeline.set_state(Gst.State.PAUSED)
        if abs(self.rate - 1.0) > 1e-6:
            self.rate = 1.0
            self._wait_ready()
            self.pipeline.seek(1.0, Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
                               Gst.SeekType.SET, ns(self.position()), Gst.SeekType.NONE, -1)
        self.state = "paused"
        self.on_event("state", "paused")

    def toggle(self):
        self.pause() if self.state == "playing" else self.play()

    def snapshot(self, path=None):
        """The picture at the playhead (GdkPixbuf), or saved as PNG."""
        caps = Gst.Caps.from_string("video/x-raw,format=RGB,pixel-aspect-ratio=1/1")
        try:
            sample = self.pipeline.get_thumbnail(caps)
        except Exception:       # noqa: BLE001
            sample = None
        if sample is None:
            return None
        s = sample.get_caps().get_structure(0)
        w, h = s.get_value("width"), s.get_value("height")
        buf = sample.get_buffer()
        ok, mi = buf.map(Gst.MapFlags.READ)
        if not ok:
            return None
        data = GLib.Bytes.new(bytes(mi.data))
        buf.unmap(mi)
        pb = GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, False, 8, w, h, (w * 3 + 3) // 4 * 4)
        if path:
            pb.savev(path, "png", [], [])
        return pb

    def close(self):
        self.pipeline.set_state(Gst.State.NULL)


# ------------------------------------------------------------------ export (R3-06)
FORMATS = {"mp4": "MP4 (H.264 / AAC)",
           "mp4-av1": "MP4 (AV1 / AAC): smaller, slower to make",
           "webm": "WebM (VP9 / Opus)",
           "mov": "MOV (H.264 / AAC), for Apple and Final Cut",
           "mkv": "MKV (H.264 / AAC)",
           "avi": "AVI (MPEG-4 / MP3), for older players"}
EXTENSIONS = {"mp4": ".mp4", "mp4-av1": ".mp4", "webm": ".webm", "mov": ".mov", "mkv": ".mkv", "avi": ".avi"}
# The container each format is written in: what GStreamer calls it, and the muxer that writes it.
_CONTAINERS = {"mp4": ("video/quicktime,variant=iso", "mp4mux"), "mp4-av1": ("video/quicktime,variant=iso", "mp4mux"),
               "mov": ("video/quicktime,variant=apple", "qtmux"), "mkv": ("video/x-matroska", "matroskamux"),
               "avi": ("video/x-msvideo", "avimux"), "webm": ("video/webm", "webmmux")}
_AAC = ("avenc_aac", "voaacenc", "fdkaacenc", "faac")


def format_of(path, default="mp4"):
    """The format a file name asks for, by its ending (.mp4 is H.264; AV1 is asked for by name)."""
    ext = os.path.splitext(path)[1].lower()
    for k in ("mp4", "webm", "mov", "mkv", "avi"):
        if EXTENSIONS[k] == ext:
            return k
    return default


def _pick(*names):
    for n in names:
        if Gst.ElementFactory.find(n):
            return n
    return None


_ff_encoders = {}


def ffmpeg_has(encoder):
    """Whether this computer's ffmpeg has an encoder, such as libsvtav1."""
    exe = ffmpeg_path()
    if not exe:
        return False
    if exe not in _ff_encoders:
        import subprocess
        try:
            out = subprocess.run([exe, "-hide_banner", "-encoders"], stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        _ff_encoders[exe] = {ln.split()[1] for ln in out.splitlines() if len(ln.split()) > 1 and ln.startswith(" V")}
    return encoder in _ff_encoders[exe]


def av1_via_ffmpeg():
    """How an AV1 film is made. GStreamer's SVT-AV1 encoder (24.04 on) is quick and is used directly.
    Without it, GStreamer's only AV1 encoder is libaom, which on 22.04 takes 25 seconds a second
    of 1080p, so the film is rendered first and ffmpeg's AV1 encoder, near real time, makes the
    AV1 copy. BPSS_VIDEO_AV1_VIA_FFMPEG=1 takes that road anyway (tests)."""
    if os.environ.get("BPSS_VIDEO_AV1_VIA_FFMPEG") == "1":
        return True
    return not _pick("svtav1enc")


def encoding_profile(fmt, width, height, fps):
    init()
    # The encoder is handed plain 4:2:0, which is what it wants anyway. Left unsaid, the mixer's
    # four bytes a pixel were queued up in front of it, and a title or a photo at 4K took over
    # 5 GB to render (R9-10). Asked of the mixer itself instead, GStreamer 1.24 refuses to mix a
    # caption over a film, so it is asked here.
    # One colour description for the whole film as well: a film whose clips are described
    # differently changed the encoder's input part-way, and 1.24 stops a render there.
    raw_v = Gst.Caps.from_string("video/x-raw,format=I420,colorimetry=(string)bt709,chroma-site=(string)mpeg2,"
                                 "width=%d,height=%d,framerate=%d/1" % (width, height, int(fps)))
    raw_a = Gst.Caps.from_string("audio/x-raw,channels=2,rate=48000")
    venc = None     # the encoder to use, where GStreamer would otherwise pick another
    if fmt == "av1-stage":
        # the film on its way to AV1 (av1_via_ffmpeg): close to lossless, quick to make
        ccaps, vcaps, acaps = "video/x-matroska", "video/x-h264", "audio/x-flac"
    elif fmt == "webm":
        ccaps = _CONTAINERS[fmt][0]
        vcaps = "video/x-vp9" if _pick("vp9enc") else "video/x-vp8"
        acaps = "audio/x-opus" if _pick("opusenc") else "audio/x-vorbis"
    elif fmt == "avi":
        ccaps, vcaps, acaps = _CONTAINERS[fmt][0], "video/mpeg,mpegversion=4,systemstream=false", "audio/mpeg,mpegversion=1,layer=3"
        venc = "avenc_mpeg4"
    elif fmt == "mp4-av1":
        # SVT-AV1 by name: GStreamer ranks libaom above it, and libaom is many times slower
        ccaps, vcaps, acaps = _CONTAINERS[fmt][0], "video/x-av1", "audio/mpeg,mpegversion=4"
        venc = _pick("svtav1enc")
    else:
        ccaps, vcaps, acaps = _CONTAINERS.get(fmt, _CONTAINERS["mp4"])[0], "video/x-h264", "audio/mpeg,mpegversion=4"
    cont = GstPbutils.EncodingContainerProfile.new(fmt, None, Gst.Caps.from_string(ccaps), None)
    vp = GstPbutils.EncodingVideoProfile.new(Gst.Caps.from_string(vcaps), None, raw_v, 0)
    if venc:
        vp.set_preset_name(venc)
    ap = GstPbutils.EncodingAudioProfile.new(Gst.Caps.from_string(acaps), None, raw_a, 0)
    cont.add_profile(vp)
    cont.add_profile(ap)
    return cont


def missing_encoders(fmt):
    """What this computer lacks to make a format, in words; empty when it can."""
    out = []
    mux = _CONTAINERS.get(fmt, _CONTAINERS["mp4"])[1]
    if not _pick(mux):
        out.append(mux)
    if fmt in ("mp4", "mov", "mkv") and not _pick("x264enc"):
        out.append("x264enc")
    if fmt in ("mp4", "mov", "mkv", "mp4-av1") and not _pick(*_AAC):
        out.append("an AAC encoder")
    if fmt == "webm" and not _pick("vp9enc", "vp8enc"):
        out.append("a VP9 or VP8 encoder")
    if fmt == "avi":
        if not _pick("avenc_mpeg4"):
            out.append("an MPEG-4 encoder (gstreamer1.0-libav)")
        if not _pick("lamemp3enc"):
            out.append("an MP3 encoder")
    if fmt == "mp4-av1" and av1_via_ffmpeg():
        if not (ffmpeg_has("libsvtav1") or ffmpeg_has("libaom-av1")):
            out.append("an AV1 encoder")
        out += [n for n in ("x264enc", "matroskamux", "flacenc") if not _pick(n)]
    return out


# AV1's ceiling, as a share of H.264's: quality alone let a grainy film come out four times the
# size of the H.264 one, which is held to its ceiling
AV1_CEILING = 0.6


def _av1_args(exe, src, dst, kbps):
    """ffmpeg's arguments for the AV1 copy of a rendered film (av1_via_ffmpeg), held to kbps."""
    if ffmpeg_has("libsvtav1"):
        v = ["-c:v", "libsvtav1", "-preset", "10", "-crf", "32", "-maxrate", "%dk" % kbps, "-bufsize", "%dk" % (kbps * 2)]
    else:
        # libaom's real-time mode: near real time where its ordinary mode takes minutes a second.
        # A quality with a bitrate beside it is libaom's "constrained quality": the bitrate is the ceiling.
        v = ["-c:v", "libaom-av1", "-usage", "realtime", "-cpu-used", "8", "-row-mt", "1", "-tiles", "2x2",
             "-crf", "32", "-b:v", "%dk" % kbps]
    return ([exe, "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-i", src, "-map", "0:v:0",
             "-map", "0:a:0?"] + v + ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                                      "-movflags", "+faststart", "-f", "mp4", dst])


def export_size(project, preset):
    """The size a film is rendered at: the preset sets the short side, the project its shape. A
    4:3 project used to come out 16:9 (R9-16)."""
    short = {"720p": 720, "1080p": 1080, "4k": 2160}.get(preset)
    pw, ph = int(project.width), int(project.height)
    if not short or pw <= 0 or ph <= 0:
        return (pw // 2 * 2, ph // 2 * 2)
    if pw >= ph:
        return (int(round(short * pw / float(ph) / 2.0)) * 2, short)
    return (short, int(round(short * ph / float(pw) / 2.0)) * 2)


def used_by(project, path):
    """The media entry whose file is `path`, if the project uses that very file (R9-01)."""
    try:
        want = os.path.realpath(path)
    except OSError:
        return None
    for m in project.media:
        p = model.uri_to_path(m["uri"])
        if p and os.path.realpath(p) == want:
            return m
    return None


class Exporter:
    """Renders a copy of the project to a file. on_progress(fraction), on_done(path or None, error).

    The film is written beside its target under another name and moved into place when it is
    whole: before this the target was deleted first, so an export onto a file the project used
    destroyed the footage, and a cancelled or failed export left nothing where a good film had
    been (R9-01, R9-23)."""

    def __init__(self, project, path, fmt="mp4", preset="1080p", on_progress=None, on_done=None):
        init()
        self.path = path
        self.on_progress = on_progress or (lambda f: None)
        self.on_done = on_done or (lambda p, e: None)
        m = used_by(project, path)
        if m is not None:
            raise model.EditError("“%s” is a file this project uses. Give the film another name, or it "
                                  "would replace its own footage." % m["name"])
        w, h = export_size(project, preset)
        self.size = (w, h)
        self.fps = project.fps
        snap = model.Project(copy.deepcopy(project.data))
        self.timeline = make_timeline(w, h, project.fps)
        build(snap, self.timeline, w, h)
        self.bad = list(build.bad)
        self.timeline.commit_sync()
        self.duration = self.timeline.get_duration()
        self.pipeline = GES.Pipeline()
        self.pipeline.set_timeline(self.timeline)
        self.fmt = fmt
        # AV1 without GStreamer's SVT-AV1: rendered first, then made AV1 by ffmpeg (av1_via_ffmpeg)
        self.two_step = fmt == "mp4-av1" and av1_via_ffmpeg()
        self.converting = False
        self._stop = False
        self.elements = []      # what the render was made with, by factory name (tests)
        prof = encoding_profile("av1-stage" if self.two_step else fmt, w, h, project.fps)
        self.tmp = os.path.join(os.path.dirname(os.path.abspath(path)), ".%s.part" % os.path.basename(path))
        self.stage = self.tmp + "-stage.mkv"
        for f in (self.tmp, self.stage):
            if os.path.exists(f):
                os.remove(f)
        # watched before the encoder is made, or the settings below never reach it
        self.pipeline.connect("deep-element-added", self._element_added)
        if not self.pipeline.set_render_settings(model.path_to_uri(self.stage if self.two_step else self.tmp), prof):
            raise model.EditError("This computer can't make %s files." % FORMATS.get(fmt, fmt))
        self.pipeline.set_mode(GES.PipelineFlags.RENDER)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        self._bus_id = bus.connect("message", self._message)
        self._timer = None
        self.done = False
        self.error = None
        self.fraction = 0.0

    def _element_added(self, _bin, _sub, el):
        f = el.get_factory()
        name = f.get_name() if f is not None else ""
        self.elements.append(name)
        # the most a second of film may take: roughly 0.4 bits a pixel, which quality never reaches
        # except on noise, so it is a ceiling rather than a target
        w, h = self.size
        cap = int(w * h * max(1, int(self.fps)) * 0.4)
        if name == "x264enc":
            # quality, not a bitrate: left to itself the encoder held every film to 2 Mbit/s
            # whatever its size, which is blocky at 1080p and worse at 4K. A quicker preset too:
            # rendering a long film shouldn't take all afternoon. Its look-ahead is 10 frames (the
            # "veryfast" preset's), not the 40 GStreamer asks for: at 4K that saved half a gigabyte (R9-10).
            # In quality mode GStreamer keeps "bitrate" as the ceiling, so that is raised as well.
            # On its way to AV1 the film is kept close to lossless instead: the AV1 copy is the
            # one people see, and it shouldn't inherit H.264's blur.
            stage = self.two_step
            for prop, val in (("speed-preset", "superfast" if stage else "faster"), ("pass", "qual"),
                              ("quantizer", "12" if stage else "20"), ("rc-lookahead", "10"),
                              ("bitrate", str(min(2048000, (cap * 4 if stage else cap) // 1000)))):
                Gst.util_set_object_arg(el, prop, val)
        elif name == "svtav1enc":
            # its quickest presets look worse than H.264 at the same size; 10 is quick and still smaller
            el.set_property("preset", 10)
            el.set_property("crf", 32)
            # its ceiling as SVT's own "mbr": GStreamer's max-bitrate only counts beside a target bitrate
            el.set_property("parameters-string", "mbr=%d" % min(100000, int(cap * AV1_CEILING) // 1000))
        elif name == "avenc_mpeg4":
            # a fixed quality, as Xvid's own "quantizer 3 to 4" advice; its default is 200 kbit/s
            Gst.util_set_object_arg(el, "pass", "quant")
            el.set_property("quantizer", 3.5)
        elif name == "lamemp3enc":
            # a constant 192 kbit/s: some older players lose sync on variable-rate MP3 in AVI
            Gst.util_set_object_arg(el, "target", "bitrate")
            el.set_property("bitrate", 192)
            el.set_property("cbr", True)
        elif name in ("vp9enc", "vp8enc"):
            # set here rather than through the profile: GStreamer 1.20 can't read those settings
            # from a profile, and VP9 at its defaults takes all afternoon (R9-08). Quality rather
            # than its default 256 kbit/s, as for H.264.
            for prop, val in (("deadline", "1"), ("cpu-used", "8" if name == "vp9enc" else "4"), ("row-mt", "true"),
                              ("end-usage", "cq"), ("cq-level", "30" if name == "vp9enc" else "12"),
                              ("target-bitrate", str(cap)), ("min-quantizer", "0"), ("max-quantizer", "63")):
                if el.find_property(prop) is not None:
                    Gst.util_set_object_arg(el, prop, val)
        elif name == "opusenc":
            el.set_property("bitrate", 128000)
        elif name == "queue" and el.get_property("max-size-buffers") == 0 and el.get_property("max-size-bytes") == 0:
            # the encoder's own queue holds three seconds of raw picture: at 4K that is over a
            # gigabyte (R9-10). A dozen frames keep it busy just as well.
            el.set_property("max-size-buffers", 12)

    def start(self):
        if self.duration <= 0:
            raise model.EditError("There's nothing on the timeline to export.")
        self.pipeline.set_state(Gst.State.PLAYING)
        self._timer = GLib.timeout_add(250, self._tick)

    # the share of the progress bar the rendering takes when ffmpeg then makes the AV1 copy:
    # the rendering is several times quicker than the AV1 encoding
    STAGE_SHARE = 0.25

    def _tick(self):
        if self.done:
            return False
        if self.converting:
            return True     # the converter reports its own progress
        ok, p = self.pipeline.query_position(Gst.Format.TIME)
        if ok and self.duration:
            self.fraction = max(0.0, min(1.0, p / self.duration)) * (self.STAGE_SHARE if self.two_step else 1.0)
            self.on_progress(self.fraction)
        return True

    def _convert(self):
        """The second step of an AV1 film: ffmpeg turns the rendered film into AV1, in a thread so
        the window keeps working; its progress and its end come back to the main loop."""
        import threading
        self.converting = True
        self.pipeline.set_state(Gst.State.NULL)
        dur = self.duration / float(Gst.SECOND)

        def progress(f):
            def show():
                if not self.done:
                    self.fraction = f
                    self.on_progress(f)
                return False
            GLib.idle_add(show)

        def work():
            w, h = self.size
            kbps = int(w * h * max(1, int(self.fps)) * 0.4 * AV1_CEILING) // 1000
            ok = _ffmpeg_run(_av1_args(ffmpeg_path(), self.stage, self.tmp, kbps), dur, progress,
                             lambda: self._stop, 24 * 3600, self.STAGE_SHARE, 1.0 - self.STAGE_SHARE)
            if self._stop:
                # cancelled while ffmpeg was still writing: what it left goes too
                for f in (self.tmp, self.stage):
                    try:
                        os.remove(f)
                    except OSError:
                        pass
                return
            GLib.idle_add(lambda: (self._finish(None if ok else "The AV1 copy couldn't be made."), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def _finish(self, error=None):
        if self.done:
            return
        self.done = True
        self.error = error
        self._stop = True
        self.pipeline.set_state(Gst.State.NULL)
        bus = self.pipeline.get_bus()
        bus.disconnect(self._bus_id)
        bus.remove_signal_watch()
        if os.path.exists(self.stage):
            try:
                os.remove(self.stage)
            except OSError:
                pass
        if not error:
            try:
                if not os.path.exists(self.tmp) or os.path.getsize(self.tmp) == 0:
                    raise OSError("nothing was written")
                os.replace(self.tmp, self.path)
            except OSError as e:
                error = self.error = "The film couldn't be written: %s" % e
        if error and os.path.exists(self.tmp):
            try:
                os.remove(self.tmp)
            except OSError:
                pass
        self.fraction = 1.0 if not error else 0.0
        self.on_progress(self.fraction)
        self.on_done(None if error else self.path, error)

    def _message(self, bus, msg):
        if msg.type == Gst.MessageType.EOS:
            if self.two_step and not self.converting:
                self._convert()
            else:
                self._finish()
        elif msg.type == Gst.MessageType.ERROR:
            err, _dbg = msg.parse_error()
            self._finish(err.message)

    def cancel(self):
        self._finish("cancelled")

    def run_sync(self, timeout=600):
        """For tests and the command line: render and wait."""
        self.start()
        ctx = GLib.MainContext.default()
        import time
        end = time.time() + timeout
        while not self.done and time.time() < end:
            ctx.iteration(False)
            time.sleep(0.01)
        if not self.done:
            self.cancel()
        return self.error is None
