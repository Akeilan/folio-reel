# Backlog 10 in the window: the shape (R10-01), picture in picture by the ribbon, Clip Settings and
# dragging in the preview (R10-02), Screen and Camera (R10-03), Swap and Hide (R10-04).
# The camera and microphone are stand-ins (FOLIO_REEL_FAKE_CAMERA, FOLIO_REEL_AUDIOSRC).
import os
import traceback

exec(open(os.path.join(os.environ.get("REEL_TESTS") or os.path.dirname(os.environ["FOLIO_TEST_SCRIPT"]),
                       "uicommon.py")).read())
from folio_reel import model  # noqa: E402


def preview_at(fx, fy, t=1.0):
    """The preview's colour around (fx, fy), fractions of the picture."""
    win.pause()
    win.seek(t)
    win._do_seek()
    pump(0.3)
    pb = win.preview.snapshot()
    if pb is None:
        return None
    small = pb.scale_simple(32, 18, 2)
    px, rs, n = small.get_pixels(), small.get_rowstride(), small.get_n_channels()
    x, y = int(fx * 31), int(fy * 17)
    return tuple(px[y * rs + x * n + k] for k in range(3))


def is_red(c):
    return c is not None and c[0] > 150 and c[1] < 90 and c[2] < 90


def is_blue(c):
    return c is not None and c[2] > 150 and c[0] < 90 and c[1] < 90


def press(h, x, y, kind=Gdk.EventType.BUTTON_PRESS):
    return h._press(h, Ev(type=kind, x=float(x), y=float(y), button=1, state=Gdk.ModifierType(0)))


def drag(h, x0, y0, x1, y1):
    press(h, x0, y0)
    for k in range(1, 6):
        h._motion(h, Ev(type=Gdk.EventType.MOTION_NOTIFY, x=x0 + (x1 - x0) * k / 5.0, y=y0 + (y1 - y0) * k / 5.0,
                        state=Gdk.ModifierType.BUTTON1_MASK))
    h._release(h, Ev(type=Gdk.EventType.BUTTON_RELEASE, x=float(x1), y=float(y1), button=1, state=Gdk.ModifierType(0)))
    pump(0.1)


try:
    pump(0.5)
    win.run("split-sound:off")      # not what this test is about (R5-05)
    win.import_uris([URI["red"], URI["blue"], URI["photo"]])
    # ---- R10-01: the shape
    from folio_reel.ribbon_defs import Cmd
    shapes = [it[1].cmd for c in win.ribbon.controls for it in (getattr(c, "menu", None) or [])
              if isinstance(it, tuple) and len(it) >= 2 and isinstance(it[1], Cmd) and it[1].cmd.startswith("aspect:")]
    check(len(shapes) >= 8 and "aspect:21:9" in shapes and "aspect:4:5" in shapes and "aspect:custom" in shapes,
          "Shape: seven shapes and Custom Shape on the menu", shapes)
    win.run("aspect:21:9")
    settle()
    check((win.project.width, win.project.height) == (2520, 1080), "Cinema 21:9", (win.project.width, win.project.height))
    check(abs(win.preview_frame.get_property("ratio") - 21 / 9.0) < 0.01, "and the preview takes that shape",
          win.preview_frame.get_property("ratio"))

    def custom(d):
        _dlg, sw, sh = d
        sw.set_value(2.39)
        sh.set_value(1)
    respond("shape_dialog", Gtk.ResponseType.OK, setup=custom)
    got = win.run("aspect:custom")
    check(got and got[1] == 1080 and abs(got[0] / 1080.0 - 2.39) < 0.01, "Custom Shape: any ratio (2.39:1)", got)
    win.project.undo()
    respond("shape_dialog", Gtk.ResponseType.CANCEL)
    check(win.run("aspect:custom") is None and win.project.width == 2520, "Cancel keeps the shape it was")
    win.run("aspect:16:9")
    settle()
    # ---- R10-02: picture in picture
    win.add_media_to_timeline([URI["red"]], track="video", at=0)
    win.add_media_to_timeline([URI["blue"]], track="overlay", at=0)
    settle()
    ov = clips("overlay")
    check(len(ov) == 1 and model.inset_of(ov[0]) == model.DEFAULT_INSET, "a clip put on Overlay is an inset", ov)
    y, h = win.timeline.track_rect("overlay")
    check(h > 30 and model.TRACK_NAMES["overlay"] == "Overlay", "the timeline has an Overlay lane", (y, h))
    check(is_red(preview_at(0.4, 0.4)) and is_blue(preview_at(0.85, 0.85)),
          "the preview: red full frame, blue inset in the corner", (preview_at(0.4, 0.4), preview_at(0.85, 0.85)))
    shot("r10_01_inset")
    win.timeline.select([ov[0]["id"]])
    win.seek(1.0)
    pump(0.3)
    cs = win.clipset.controls
    check(all(k in cs for k in ("inset", "inset_size", "inset_corner", "inset_x", "inset_y", "inset_border", "swap", "hidden", "framing")),
          "Clip Settings: inset, size, where, border, Swap, Hide, Fit or Fill", sorted(k for k in cs if k.startswith(("inset", "swap", "hid", "fram"))))
    cs["inset_size"].set_value(45)
    pump(0.2)
    check(abs(model.inset_of(clips("overlay")[0])["size"] - 0.45) < 1e-6, "the size slider", clips("overlay")[0]["inset"])
    cs["inset_corner"].set_active(0)
    pump(0.2)
    i = model.inset_of(clips("overlay")[0])
    check(i["x"] == 0.0 and i["y"] == 0.0, "the corner: top left", i)
    settle()
    check(is_blue(preview_at(0.1, 0.15)) and is_red(preview_at(0.85, 0.85)), "and the preview follows",
          (preview_at(0.1, 0.15), preview_at(0.85, 0.85)))
    cs = win.clipset.controls
    cs["inset"].set_active(False)
    pump(0.2)
    check(model.inset_of(clips("overlay")[0]) is None, "unticked, it fills the frame")
    settle()
    check(is_blue(preview_at(0.85, 0.85)), "covering the picture under it", preview_at(0.85, 0.85))
    win.project.undo()
    pump(0.2)
    # the ribbon
    win.timeline.select([clips("overlay")[0]["id"]])
    win.run("inset:1:1")
    win.run("inset-size:0.3")
    win.run("inset-border:2")
    i = model.inset_of(clips("overlay")[0])
    check(i == {"size": 0.3, "x": 1.0, "y": 1.0, "border": 2}, "Inset on the ribbon: corner, size, border", i)
    win.run("framing:fill")
    check(clips("overlay")[0]["framing"] == "fill", "Fit or Fill on the ribbon")
    win.run("framing:fit")
    win.run("inset-border:0")
    settle()
    # ---- dragging it in the preview
    hd = win.inset_handles
    win.timeline.select([clips("overlay")[0]["id"]])
    win.seek(1.0)
    pump(0.3)
    r = hd.frame_rect()
    check(r is not None and hd.get_allocated_width() > 100, "the selected inset is outlined on the preview", r)
    x, y, w, h = hd.widget_rect(r)
    n = len(win.project.undo_stack)
    drag(hd, x + w / 2, y + h / 2, x + w / 2 - hd.get_allocated_width() * 0.6, y + h / 2 - hd.get_allocated_height() * 0.5)
    i = model.inset_of(clips("overlay")[0])
    check(i["x"] < 0.4 and i["y"] < 0.4 and abs(i["size"] - 0.3) < 1e-6, "dragged towards the top left", i)
    check(len(win.project.undo_stack) == n + 1, "one step for Undo", len(win.project.undo_stack) - n)
    r = hd.frame_rect()
    x, y, w, h = hd.widget_rect(r)
    drag(hd, x + w, y + h, x + w + w * 0.5, y + h + h * 0.5)
    i2 = model.inset_of(clips("overlay")[0])
    r2 = hd.frame_rect()
    check(abs(i2["size"] - 0.45) < 0.03 and abs(r2[0] - r[0]) <= 2 and abs(r2[1] - r[1]) <= 2,
          "its corner sizes it, the opposite corner staying put", (i2, r, r2))
    win.project.undo()
    win.project.undo()
    pump(0.2)
    i3 = model.inset_of(clips("overlay")[0])
    check(i3["x"] == 1.0 and i3["y"] == 1.0 and abs(i3["size"] - 0.3) < 1e-6, "Undo twice: back where it was", i3)
    r = hd.frame_rect()
    x, y, w, h = hd.widget_rect(r)
    check(hd.hit(x + 3, y + 3) == "corner:0" and hd.hit(x + w / 2, y + h / 2) == "move" and hd.hit(2, 2) is None,
          "corners size it, inside moves it, elsewhere is left alone")
    full = []
    win.cmd_full_screen = lambda *a: full.append(1)
    press(hd, 5, 5, Gdk.EventType._2BUTTON_PRESS)
    check(full, "a double click on the preview still goes full screen")
    del win.cmd_full_screen
    win.timeline.select([])
    pump(0.2)
    check(hd.frame_rect() is None, "with no inset selected there is no outline")
    shot("r10_02_handles")
    # ---- R10-04: Swap and Hide
    win.timeline.select([clips("overlay")[0]["id"]])
    got = win.run("swap-inset")
    settle()
    check(got and clips("video")[0]["media"] == URI["blue"] and clips("overlay")[0]["media"] == URI["red"],
          "Swap: blue is the full picture, red the inset")
    check(is_blue(preview_at(0.4, 0.4)) and is_red(preview_at(0.85, 0.85)), "and the preview shows it",
          (preview_at(0.4, 0.4), preview_at(0.85, 0.85)))
    win.run("swap-inset")
    settle()
    check(clips("video")[0]["media"] == URI["red"], "Swap again: back")
    win.timeline.select([])
    win.seek(1.0)
    win._do_seek()
    key("r", ctrl=True)
    settle()
    check(clips("video")[0]["media"] == URI["blue"], "Ctrl+R with nothing selected swaps the inset at the playhead")
    win.run("full-screen")
    pump(0.4)
    key("r", ctrl=True, w=win.full)
    pump(0.2)
    check(clips("video")[0]["media"] == URI["red"], "and from the full-screen preview")
    key("Escape", w=win.full)
    pump(0.3)
    win.add_media_to_timeline([URI["photo"]], track="video", at=model.end_of(clips("video")[0]))
    win.timeline.select([])
    win.seek(model.end_of(clips("video")[0]) + 1.0)
    win._do_seek()
    n = len(win.project.undo_stack)
    key("r", ctrl=True)
    check(len(win.project.undo_stack) == n and clips("video")[0]["media"] == URI["red"],
          "with no inset at the playhead it changes nothing")
    win.seek(1.0)
    win._do_seek()
    n = len(win.project.undo_stack)
    key("q", ctrl=True)
    pump(0.2)
    check(len(win.project.undo_stack) == n and win.get_visible(), "Ctrl+Q does nothing in Reel (it isn't the swap key)")
    win.project.undo()
    settle()
    win.timeline.select([clips("overlay")[0]["id"]])
    on = win.run("hide-picture")
    settle()
    check(on and clips("overlay")[0]["hidden"] and is_red(preview_at(0.85, 0.85)), "Hide Picture: the inset is gone",
          preview_at(0.85, 0.85))
    check(win.clipset.controls["hidden"].get_active(), "Clip Settings shows it hidden")
    win.run("hide-picture")
    settle()
    check(not clips("overlay")[0]["hidden"] and is_blue(preview_at(0.85, 0.85)), "and again: back")
    # ---- R10-03: Screen and Camera
    os.environ["FOLIO_REEL_FAKE_CAMERA"] = "1"
    win.seek(5.0)
    win._do_seek()

    def answer(d):
        c = win.screen_camera_controls
        c["corner"].set_active(1)        # top right
        c["size"].set_value(25)
        c["view"].set_active(True)
        cams = [i for i, (n, _p) in enumerate(__import__("folio_reel.record", fromlist=["x"]).cameras()) if n == "Test Camera"]
        c["camera"].set_active(cams[0] if cams else 0)
    respond("screen_camera_dialog", Gtk.ResponseType.OK, setup=answer)
    rec = win.run("record-screen-camera")
    check(rec is not None and rec.kind == "screen+camera", "Screen and Camera starts recording both", rec and rec.kind)
    wait(lambda: rec is not None and rec.started is not None, 10)
    pump(1.0)
    check(win.record_bar is not None and win.record_bar.view is not None, "with the camera live in the recording bar")
    shot("r10_03_recording", win.record_bar)
    pump(1.5)
    win.record_bar.stop()
    wait(lambda: win.recorder is None, 25)
    pump(0.5)
    v, ov = clips("video"), clips("overlay")
    scr = [c for c in v if c["name"].startswith("Screen Recording")]
    cam = [c for c in ov if c["name"].startswith("Camera Recording")]
    check(scr and cam, "the screen on Video and the camera on Overlay", ([c["name"] for c in v], [c["name"] for c in ov]))
    if scr and cam:
        s, c = scr[0], cam[0]
        at = win._record_at
        check(abs(min(s["start"], c["start"]) - at) < 0.05 and abs(s["start"] - c["start"]) < 1.0,
              "at the playhead, in step", (at, s["start"], c["start"]))
        i = model.inset_of(c)
        check(i and i["x"] == 1.0 and i["y"] == 0.0 and abs(i["size"] - 0.25) < 1e-6, "the camera as asked: top right, 25%", i)
        check(s.get("group") and s.get("group") == c.get("group"), "grouped, so they move together")
        check(win.project.media_by_uri(s["media"])["has_audio"], "the microphone with the screen")
        win.timeline.select([c["id"]])
        got = win.run("swap-inset")
        check(got and clips("video")[-1]["name"].startswith("Camera Recording")
              and any(x["name"].startswith("Screen Recording") for x in clips("overlay")),
              "Swap: the face large, the screen small")
        check(model.inset_of([x for x in clips("overlay") if x["name"].startswith("Screen")][0])["size"] == 0.25,
              "the screen takes the inset's size and corner")
    del os.environ["FOLIO_REEL_FAKE_CAMERA"]
    shot("r10_04_screen_camera")
except Exception:
    traceback.print_exc()
    FAILS.append("exception")
finish()
