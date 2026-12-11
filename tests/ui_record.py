# Recording into the project (R3-07): voice-over, the screen, one window, the camera.
# The microphone and camera are stand-ins (BPSS_VIDEO_AUDIOSRC, BPSS_VIDEO_FAKE_CAMERA).
import os
import traceback

exec(open(os.path.join(os.environ.get("REEL_TESTS") or os.path.dirname(os.environ["BPSS_TEST_SCRIPT"]),
                       "uicommon.py")).read())


def record(cmd, secs=1.5, pick=False):
    if pick:
        respond("pick_dialog", Gtk.ResponseType.OK)
    rec = win.run(cmd)
    if rec is None:
        return None
    wait(lambda: rec.started is not None, 10)
    pump(secs)
    win.record_bar.stop()
    wait(lambda: win.recorder is None, 20)
    pump(0.3)
    return rec


try:
    pump(0.5)
    win.run("split-sound:off")      # not what this test is about (R5-05)
    win.import_uris([URI["red"]])
    win.add_media_to_timeline([URI["red"]])
    win.seek(1.0)
    win._do_seek()
    rec = record("record-voice")
    a = clips("audio")
    check(rec is not None and os.path.exists(rec.path) and rec.path.endswith(".wav"), "Voice-over: a sound file is made",
          rec and rec.path)
    check(len(a) == 1 and abs(a[0]["start"] - 1.0) < 0.01, "on the Audio track at the playhead", a)
    check(a and a[0]["duration"] > 1.0, "as long as the recording", a and a[0]["duration"])
    check(os.path.dirname(rec.path).endswith(os.path.join("Videos", "Recordings")), "kept in Videos/Recordings", rec.path)
    check(mkmedia.loudness(rec.path, 0.5) > 0.05, "with sound in it")
    rec = record("record-screen")
    v = clips("video")
    check(rec is not None and len(v) == 2 and v[1]["name"].startswith("Screen Recording"), "Record Screen: a clip on the Video track",
          [c["name"] for c in v])
    m = win.project.media_by_uri(v[1]["media"]) if len(v) > 1 else None
    check(m and m["has_video"] and m["width"] >= 1000 and m["duration"] > 1.0, "the whole screen, for as long as it ran", m)
    from bpss_video import record as rmod
    wins = rmod.x11_windows()
    check(any("Video Editor" in t for _x, t in wins), "the windows on the screen are listed", wins)
    rec = record("record-window", pick=True)
    v = clips("video")
    check(rec is not None and v[-1]["name"].startswith("Window Recording"), "Record Window", [c["name"] for c in v])
    m = win.project.media_by_uri(v[-1]["media"])
    check(m and m["width"] < 1600, "just the window", m and (m["width"], m["height"]))
    # one screen of several (0.20): two stand-in screens side by side on the 1600-wide display,
    # with a magenta window filling most of the right one
    check(len(rmod.monitors()) == 1 and win.screen_choices() == [], "one screen: no question about which", rmod.monitors())
    os.environ["BPSS_VIDEO_FAKE_MONITORS"] = "800x1000+0+0,800x1000+800+0"
    ch = win.screen_choices()
    check(len(ch) == 3 and ch[0][1] == (0, 0, 800, 1000) and ch[1][1] == (800, 0, 800, 1000) and ch[2][1] is None,
          "two screens: each one, then all of them", ch)
    check(ch and ch[0][0].startswith("Screen 1") and "main" in ch[0][0] and ch[2][0].startswith("All screens"),
          "named so they can be told apart", [c[0] for c in ch])
    mag = Gtk.Window(title="Magenta")
    mag.set_decorated(False)
    area = Gtk.DrawingArea()
    area.connect("draw", lambda _w, cr: (cr.set_source_rgb(1, 0, 1), cr.paint()))
    mag.add(area)
    mag.set_default_size(760, 960)
    mag.move(820, 20)
    mag.show_all()
    pump(0.8)

    def screen(i):
        def go(_d):
            got.append(win.pick_combo.get_active())
            win.pick_combo.set_active(i)
        got = []
        respond("pick_dialog", Gtk.ResponseType.OK, setup=go)
        rec = record("record-screen")
        m = win.project.media_by_uri(clips("video")[-1]["media"])
        col = mkmedia.frame_color(rec.path, 0.5) if rec else None
        return rec, m, col, got

    def magenta(c):
        return bool(c) and c[0] > 150 and c[2] > 150 and c[1] < 100
    rec, m, col, _g = screen(1)
    check(rec is not None and rec.area == (800, 0, 800, 1000), "Record Screen asks which: the second screen", rec and rec.area)
    check(m and (m["width"], m["height"]) == (800, 1000), "the recording is that screen's size",
          m and (m["width"], m["height"]))
    check(magenta(col), "and shows what's on that screen", col)
    rec, m, col, got = screen(0)
    check(got == [1], "the screen chosen last time comes first", got)
    check(m and m["width"] == 800 and not magenta(col), "the first screen: not the second one's picture", (m and m["width"], col))
    rec, m, _c, _g = screen(2)
    check(rec is not None and rec.area is None and m and m["width"] >= 1600, "All screens: the whole desktop",
          m and m["width"])
    # Screen and Camera offers the same choice
    os.environ["BPSS_VIDEO_FAKE_CAMERA"] = "1"
    seen = []

    def look(_d):
        w = win.screen_camera_controls["what"]
        seen.extend(r[0] for r in w.get_model())
        seen.append(w.get_active())
    respond("screen_camera_dialog", Gtk.ResponseType.CANCEL, setup=look)
    win.run("record-screen-camera")
    check(len(seen) > 3 and seen[0].startswith("Screen 1") and seen[1].startswith("Screen 2")
          and seen[2].startswith("All screens") and any(s.startswith("Window:") for s in seen[:-1]),
          "Screen and Camera lists each screen, all of them, then the windows", seen)
    check(seen and seen[-1] == 2, "starting at the choice made last", seen and seen[-1])
    mag.destroy()
    del os.environ["BPSS_VIDEO_FAKE_MONITORS"]
    pump(0.3)
    rec = record("record-camera", pick=len(rmod.cameras()) > 1)
    v = clips("video")
    check(rec is not None and v[-1]["name"].startswith("Camera Recording"), "Record Camera", [c["name"] for c in v])
    m = win.project.media_by_uri(v[-1]["media"])
    check(m and m["has_video"] and m["has_audio"], "picture and sound", m)
    # Cancel throws the recording away
    n = len(clips("audio"))
    r = win.run("record-voice")
    wait(lambda: r.started is not None, 10)
    pump(0.5)
    win.record_bar.cancel()
    pump(0.3)
    check(len(clips("audio")) == n and not os.path.exists(r.path), "Cancel keeps nothing")
    del os.environ["BPSS_VIDEO_FAKE_CAMERA"]
    shot("10_recorded")
except Exception:
    traceback.print_exc()
    FAILS.append("exception")
finish()
