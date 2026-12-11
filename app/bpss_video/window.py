"""The Video Editor window: title bar with Quick Access and search, the ribbon, the media bin, the
preview, Clip Settings, the timeline and the status bar, and every command they run."""
import copy
import os

from gi.repository import Gdk, GLib, Gtk, Pango

from . import APP_NAME, engine, icons, model
from .backstage import Backstage
from .mediabin import MediaBin
from .props import ClipSettings
from .ribbon import Ribbon
from .timeline import Timeline

MEDIA_TYPES = ["video/*", "audio/*", "image/*"]
SHUTTLE = [1, 2, 4, 8]
SCRUB_MS = 70        # the shortest gap between pictures while the playhead is being dragged (R5-01)
PROXY_HINT_WIDTH = 1280      # wider than this and small copies are worth mentioning (R5-03)


class ReelWindow(Gtk.ApplicationWindow):
    def __init__(self, app, path=None):
        Gtk.ApplicationWindow.__init__(self, application=app)
        self.app = app
        self.path = None
        self.untitled = app.next_untitled()
        self.project = model.Project()
        self.project.listen(self._changed)
        self.playhead = 0.0
        self.playing = False
        self.shuttle = 0
        self._shuttle_timer = None
        self._tick_id = None
        self._refresh_id = None
        self._seek_target = None
        self._seek_id = None
        self.picture_dialog = None
        self._said_proxies = False
        self._own_change = False
        self._alt_alone = False
        self.exports = []
        self.export_queue = []        # exports waiting their turn (R4-08)
        self._copying = set()         # media whose lossless sound is being made (R9-11)
        self._said_bad = None
        import uuid
        self.recovery_id = uuid.uuid4().hex
        self.recorder = None
        self.full = None
        geo = app.settings.get("window", {})
        self.set_default_size(geo.get("w", 1360), geo.get("h", 860))
        if geo.get("max", True):
            self.maximize()
        self.set_icon_name("bpss-video")

        # ---- title bar (navy, R3-10)
        self.header = Gtk.HeaderBar()
        self.header.set_show_close_button(True)
        self.header.get_style_context().add_class("bpss-titlebar")
        self.title_label = Gtk.Label(label=APP_NAME)
        self.title_label.get_style_context().add_class("title")
        self.header.set_custom_title(self.title_label)
        self.qat = Gtk.Box(spacing=0)
        self.build_qat()
        self.header.pack_start(self.qat)
        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Search (Alt+Q)")
        self.search.get_style_context().add_class("bpss-search")
        self.search.set_width_chars(28)
        self.search.connect("activate", self.on_search)
        self.header.pack_end(self.search)
        self.set_titlebar(self.header)

        # ---- layout
        self.overlay = Gtk.Overlay()
        self.add(self.overlay)
        self.outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.overlay.add(self.outer)
        self.ribbon = Ribbon(self.run, self.focus_document)
        self.ribbon.connect("file-clicked", lambda *_: self.show_backstage())
        self.outer.pack_start(self.ribbon, False, False, 0)
        self.timeline = Timeline(self)
        self.mediabin = MediaBin(self)
        self.clipset = ClipSettings(self)
        self.preview = None
        self.preview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.preview_frame = Gtk.AspectFrame(ratio=16 / 9.0, obey_child=False)
        self.preview_frame.set_shadow_type(Gtk.ShadowType.NONE)
        self.preview_frame.get_style_context().add_class("reel-preview")
        # the picture, with the inset's handles over it (R10-02)
        from .insetdrag import InsetHandles
        self.preview_holder = Gtk.Overlay()
        self.inset_handles = InsetHandles(self)
        self.preview_holder.add_overlay(self.inset_handles)
        self.preview_frame.add(self.preview_holder)
        pv_bg = Gtk.EventBox()
        pv_bg.get_style_context().add_class("reel-preview")
        pv_bg.add(self.preview_frame)
        pv_bg.connect("button-press-event", lambda w, e: (self.run("full-screen") if e.type == Gdk.EventType._2BUTTON_PRESS else None, False)[1])
        self.preview_bg = pv_bg
        self.preview_box.pack_start(pv_bg, True, True, 0)
        self.preview_box.pack_start(self._transport(), False, False, 0)
        top = Gtk.Paned()
        top.pack1(self.mediabin, False, False)
        mid = Gtk.Paned()
        mid.pack1(self.preview_box, True, False)
        mid.pack2(self.clipset, False, False)
        top.pack2(mid, True, False)
        self.vpaned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        self.vpaned.pack1(top, True, False)
        self.vpaned.pack2(self.timeline, False, False)
        self.outer.pack_start(self.vpaned, True, True, 0)
        self.outer.pack_start(self._status_bar(), False, False, 0)

        from .ribbon_defs import build_ribbon
        build_ribbon(self)
        self.backstage = Backstage(self)
        self.overlay.add_overlay(self.backstage)
        from .keytips import KeyTips
        self.keytips = KeyTips(self)
        self.connect("key-press-event", self.on_key)
        self.connect("key-release-event", self.on_key_release)
        self.connect("delete-event", self.on_delete)
        self.connect("configure-event", self._remember_geometry)
        self.show_all()
        self.backstage.hide()
        self.export_box.hide()
        self._new_preview()
        if path:
            self.open_file(path)
        self.update_title()
        self.mediabin.refresh()
        GLib.idle_add(lambda: (self.vpaned.set_position(max(250, self.vpaned.get_allocated_height() - 260)), False)[1])
        GLib.idle_add(self.focus_document)
        from . import recovery
        self._recovery_timer = GLib.timeout_add_seconds(recovery.every(), self._keep_recovery)

    # ------------------------------------------------------------ pieces
    def _transport(self):
        bar = Gtk.Box(spacing=2)
        bar.get_style_context().add_class("reel-transport")
        self.transport = {}
        for key, icon, tip in (("go-start", "reel-start", "Go to Start (Home)"),
                               ("frame-back", "reel-prev-frame", "Previous Frame (Left)"),
                               ("play", "reel-play", "Play / Pause (Space)"),
                               ("frame-forward", "reel-next-frame", "Next Frame (Right)"),
                               ("go-end", "reel-end", "Go to End (End)")):
            b = Gtk.Button()
            b.add(icons.image(icon, 16))
            b.set_tooltip_text(tip)
            b.set_focus_on_click(False)
            b.connect("clicked", lambda _b, k=key: self.run(k))
            bar.pack_start(b, False, False, 0)
            self.transport[key] = b
        self.timecode = Gtk.Label(label="00:00:00:00")
        self.timecode.get_style_context().add_class("reel-timecode")
        # click the timecode to jump somewhere by typing the time (R5-01)
        tcbox = Gtk.EventBox()
        tcbox.add(self.timecode)
        tcbox.set_tooltip_text("Go to Time (Ctrl+J)")
        tcbox.connect("button-press-event", lambda w, e: (self.run("go-to-time"), False)[1])
        tcbox.connect("realize", lambda w: w.get_window().set_cursor(
            Gdk.Cursor.new_from_name(w.get_display(), "pointer")))
        self.timecode_box = tcbox
        bar.pack_start(tcbox, False, False, 6)
        # the output level while it plays (R4-01)
        self.levels = [0.0, 0.0]
        self.level_hold = [0.0, 0.0]
        self.meter = Gtk.DrawingArea()
        self.meter.set_size_request(74, 18)
        self.meter.set_valign(Gtk.Align.CENTER)
        self.meter.set_tooltip_text("Output level (left and right)")
        self.meter.connect("draw", self._draw_meter)
        bar.pack_end(self.meter, False, False, 6)
        fs = Gtk.Button()
        fs.add(icons.image("fullscreen", 16))
        fs.set_tooltip_text("Full-Screen Preview (F11)")
        fs.set_focus_on_click(False)
        fs.connect("clicked", lambda *_: self.run("full-screen"))
        bar.pack_end(fs, False, False, 0)
        return bar

    def _draw_meter(self, area, cr):
        """Two bars, left and right, green up to about -18 dB, amber, then red at the top."""
        from . import appearance
        dark = appearance.is_dark()
        w, h = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgb(*((0.16, 0.16, 0.16) if dark else (0.80, 0.80, 0.80)))
        cr.rectangle(0, 0, w, h)
        cr.fill()
        bh = (h - 3) / 2.0
        # green to about -13 dB, amber to -5, red at the top (each band drawn on its own)
        bands = ((0.78, (0.25, 0.70, 0.35)), (0.92, (0.90, 0.70, 0.20)), (1.0, (0.85, 0.25, 0.20)))
        for i in range(2):
            y = 1 + i * (bh + 1)
            v = self.levels[i] if i < len(self.levels) else 0.0
            at = 0.0
            for upto, rgb in bands:
                part = min(v, upto) - at
                if part > 0:
                    cr.set_source_rgb(*rgb)
                    cr.rectangle(w * at, y, w * part, bh)
                    cr.fill()
                at = upto
                if v <= upto:
                    break
            hold = self.level_hold[i] if i < len(self.level_hold) else 0.0
            if hold > 0:
                cr.set_source_rgb(0.95, 0.95, 0.95)
                cr.rectangle(min(w - 1, int(w * hold)), y, 1, bh)
                cr.fill()

    def show_level(self, pairs):
        """A level reading from the preview: the loudest sample since the last one, per channel."""
        from . import engine
        vals = [engine.db_to_bar(p) for p, _r in pairs[:2]] or [0.0]
        while len(vals) < 2:
            vals.append(vals[0])
        self.levels = vals
        self.level_hold = [max(h * 0.94, v) for h, v in zip(self.level_hold, vals)]
        self.meter.queue_draw()

    def clear_level(self):
        self.levels = [0.0, 0.0]
        self.level_hold = [0.0, 0.0]
        self.meter.queue_draw()

    def _status_bar(self):
        bar = Gtk.Box(spacing=10)
        bar.get_style_context().add_class("bpss-status")
        self.notice_label = Gtk.Label(xalign=0)
        self.notice_label.set_ellipsize(Pango.EllipsizeMode.END)
        bar.pack_start(self.notice_label, True, True, 0)
        self.export_box = Gtk.Box(spacing=6)
        self.export_label = Gtk.Label(label="Exporting")
        self.export_bar = Gtk.ProgressBar()
        self.export_bar.set_size_request(160, -1)
        self.export_bar.set_valign(Gtk.Align.CENTER)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.cancel_exports())
        self.export_cancel = cancel
        for w in (self.export_label, self.export_bar, cancel):
            self.export_box.pack_start(w, False, False, 0)
        bar.pack_start(self.export_box, False, False, 0)
        self.info_label = Gtk.Label()
        bar.pack_end(self.info_label, False, False, 0)
        self.status = bar
        return bar

    def notice(self, text, seconds=8):
        self.notice_label.set_text(text)
        if getattr(self, "_notice_id", None):
            GLib.source_remove(self._notice_id)

        def clear():
            self._notice_id = None
            self.notice_label.set_text("")
            return False
        self._notice_id = GLib.timeout_add_seconds(seconds, clear)

    def message(self, text, secondary=None, kind=Gtk.MessageType.INFO):
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=kind, buttons=Gtk.ButtonsType.OK, text=text)
        d.set_title(APP_NAME)
        if secondary:
            d.format_secondary_text(secondary)
        d.run()
        d.destroy()

    # ------------------------------------------------------------ QAT
    QAT_ALL = [("new", "newdoc", "New (Ctrl+N)", "New"), ("open", "open", "Open (Ctrl+O)", "Open"),
               ("save", "save", "Save (Ctrl+S)", "Save"), ("undo", "undo", "Undo (Ctrl+Z)", "Undo"),
               ("redo", "redo", "Redo (Ctrl+Y)", "Redo"), ("export", "reel-export", "Export Video (Ctrl+E)", "Export Video")]
    QAT_DEFAULT = ["save", "undo", "redo"]

    def build_qat(self):
        for c in self.qat.get_children():
            self.qat.remove(c)
        on = self.app.settings.get("qat", self.QAT_DEFAULT)
        for key, icon, tip, _n in self.QAT_ALL:
            if key not in on:
                continue
            b = Gtk.Button()
            b.add(icons.white_image(icon, 16))
            b.set_tooltip_text(tip)
            b.set_focus_on_click(False)
            b.connect("clicked", lambda _b, k=key: self.run(k))
            self.qat.pack_start(b, False, False, 0)
        mb = Gtk.MenuButton()
        mb.set_relief(Gtk.ReliefStyle.NONE)
        mb.set_focus_on_click(False)
        mb.set_tooltip_text("Customize Quick Access Toolbar")
        mb.add(Gtk.Label(label="▾"))
        menu = Gtk.Menu()
        head = Gtk.MenuItem(label="Customize Quick Access Toolbar")
        head.set_sensitive(False)
        menu.append(head)
        for k, _i, _t, name in self.QAT_ALL:
            mi = Gtk.CheckMenuItem(label=name)
            mi.set_active(k in on)
            mi.connect("toggled", lambda m, k=k: GLib.idle_add(lambda: (self.set_qat(k, m.get_active()), False)[1]))
            menu.append(mi)
        menu.show_all()
        mb.set_popup(menu)
        self.qat.pack_start(mb, False, False, 0)
        self.qat.show_all()

    def set_qat(self, key, on):
        cur = [k for k in self.app.settings.get("qat", self.QAT_DEFAULT) if k != key]
        if on:
            cur.append(key)
        self.app.settings["qat"] = [k for k, *_ in self.QAT_ALL if k in cur]
        try:
            self.app.save_settings()
        except OSError:
            pass
        for w in self.app.windows:
            w.build_qat()

    def restyle(self):
        self.build_qat()
        self.timeline.area.queue_draw()

    # ------------------------------------------------------------ backstage, focus, title
    def show_backstage(self, page="home"):
        self.pause()
        self.backstage.open(page)

    def backstage_open(self):
        return self.backstage.get_visible()

    def focus_document(self, *_):
        self.timeline.area.grab_focus()
        return False

    def doc_name(self):
        return os.path.basename(self.path) if self.path else self.untitled

    def update_title(self):
        name = self.doc_name()
        self.title_label.set_text("%s - %s" % (name, APP_NAME))
        self.set_title("%s - %s" % (name, APP_NAME))
        p = self.project
        self.info_label.set_text("%d × %d · %g fps · %s" % (p.width, p.height, p.fps, model.fmt_time(p.duration())))

    def is_blank(self):
        return self.path is None and not self.project.dirty and not self.project.media and not self.project.undo_stack

    # ------------------------------------------------------------ the preview (R3-02)
    def _new_preview(self):
        if self.preview is not None:
            self._detach_preview_widget()
            self.preview.close()
        self.preview_widget = None

        def attach(w):
            if w is None:
                w = Gtk.Label(label="The preview needs GStreamer's GTK sink (gstreamer1.0-gtk3).")
            self.preview_widget = w
            self.preview_holder.add(w)
            w.show()
        self.preview = engine.Preview(self.project, on_event=self._preview_event, on_widget=attach)
        q = self.app.settings.get("preview_quality", 1)
        if q in (2, 4):
            self.preview.set_quality(q)
        if self.app.settings.get("use_proxies", False):
            self.preview.set_proxies(True)
        if self.preview_widget is None:
            attach(None)
        self._fit_aspect()
        # the picture widget joined after the pipeline had already settled, so it has no frame to
        # show until something moves: ask for the frame again once it is on screen (R9-30)
        GLib.timeout_add(250, self._show_frame_again)

    def _show_frame_again(self):
        if self.preview is not None and not self.playing and not self.preview.building:
            self.preview.seek(min(self.playhead, self.project.duration()))
        return False

    def _detach_preview_widget(self):
        w = getattr(self, "preview_widget", None)
        if w is not None and w.get_parent() is not None:
            w.get_parent().remove(w)

    def _fit_aspect(self):
        self.preview_frame.set(0.5, 0.5, self.project.width / float(self.project.height), False)

    def _preview_event(self, ev, val=None):
        if ev == "eos":
            self._stop_tick()
            self.playing = False
            self.shuttle = 0
            self.playhead = self.project.duration()
            self._show_play_state()
            self._after_seek()
        elif ev == "error":
            self.notice("Preview: %s" % val)
        elif ev == "level":
            if self.playing:
                self.show_level(val or [])
            else:
                self.clear_level()

    def seek(self, t, accurate=True):
        """Move the playhead. The bar, the timecode and the timeline keep up with every move; the
        picture is fetched a few times a second while the playhead is being dragged, which is what
        makes dragging it along a long film stay under the pointer instead of falling behind
        (R5-01). An accurate seek, the kind a click or a jump asks for, is served at once."""
        t = max(0.0, min(float(t), max(0.0, self.project.duration())))
        self.playhead = t
        self._after_seek()
        self._seek_target = (t, accurate)
        if accurate and self._seek_id is not None:
            GLib.source_remove(self._seek_id)
            self._seek_id = None
        if self._seek_id is None:
            self._seek_id = (GLib.idle_add(self._do_seek) if accurate
                             else GLib.timeout_add(SCRUB_MS, self._do_seek))

    def _do_seek(self):
        self._seek_id = None
        target, self._seek_target = self._seek_target, None
        if target is not None and self.preview is not None:
            self.preview.seek(*target)
        return False

    def _after_seek(self):
        self.inset_handles.queue_draw()
        fps = self.project.fps
        self.timecode.set_text("%s / %s" % (model.fmt_time(self.playhead, fps), model.fmt_time(self.project.duration(), fps)))
        self.timeline.show_time(self.playhead)
        self.timeline.area.queue_draw()

    def _show_play_state(self):
        b = self.transport["play"]
        b.remove(b.get_child())
        b.add(icons.image("reel-pause" if self.playing else "reel-play", 16))
        b.show_all()

    def play(self, rate=1.0):
        if self.project.duration() <= 0:
            self.notice("Add some media to the timeline first.")
            return
        self._stop_shuttle_timer()
        if self._seek_target is not None:
            if self._seek_id is not None:
                GLib.source_remove(self._seek_id)
                self._seek_id = None
            self._do_seek()
        if self.playhead >= self.project.duration() - 0.05:
            self.preview.seek(0.0)
            self.playhead = 0.0
        self.preview.play(rate)
        if self.preview.state != "playing":     # it reached the end while starting
            self._show_play_state()
            return
        self.playing = True
        self._show_play_state()
        if self._tick_id is None:
            self._tick_id = GLib.timeout_add(40, self._tick)

    def pause(self):
        self._stop_shuttle_timer()
        self.shuttle = 0
        if self.preview is not None and self.playing:
            self.preview.pause()
            self.playhead = self.preview.position()
        self.playing = False
        self._stop_tick()
        self._show_play_state()
        self.clear_level()
        self._after_seek()

    def _stop_tick(self):
        if self._tick_id is not None:
            GLib.source_remove(self._tick_id)
            self._tick_id = None

    def _tick(self):
        if not self.playing:
            self._tick_id = None
            return False
        self.playhead = self.preview.position()
        self._after_seek()
        return True

    def toggle_play(self):
        self.pause() if (self.playing or self.shuttle) else self.play()

    def shuttle_key(self, key):
        """J, K, L: back, stop, forward; pressing J or L again goes faster (R3-02)."""
        if key == "k":
            self.pause()
            return
        if key == "l":
            s = 1 if self.shuttle <= 0 else min(8, self.shuttle * 2)
            self.play(float(s))
            if self.playing:                # play() runs the main loop: it can stop at the end
                self.shuttle = s
            return
        # J: play backwards by stepping the playhead back (smooth reverse needs every frame decoded)
        s = -1 if self.shuttle >= 0 else max(-8, self.shuttle * 2)
        if self.playing:
            self.pause()
        self.shuttle = s
        self._stop_shuttle_timer()
        self._shuttle_timer = GLib.timeout_add(100, self._shuttle_back)
        self._show_play_state()

    def _shuttle_back(self):
        if self.shuttle >= 0:
            self._shuttle_timer = None
            return False
        t = self.playhead + self.shuttle * 0.1
        if t <= 0:
            self.seek(0.0, accurate=False)
            self.shuttle = 0
            self._shuttle_timer = None
            return False
        self.seek(t, accurate=False)
        return True

    def _stop_shuttle_timer(self):
        if self._shuttle_timer is not None:
            GLib.source_remove(self._shuttle_timer)
            self._shuttle_timer = None

    def step(self, frames):
        self.pause()
        self.seek(self.playhead + frames / float(self.project.fps))

    def full_screen(self):
        if self.full is not None:
            self.full.leave()
            return
        self.full = FullPreview(self)

    # ------------------------------------------------------------ changes
    def _changed(self, what):
        if what in ("media", "all"):
            self.mediabin.refresh()
        if what != "media":
            self.timeline.update_range()
            self.timeline.area.queue_draw()
            if self._refresh_id is None:
                self._refresh_id = GLib.timeout_add(120, self._refresh_preview)
            # clips that no longer exist leave the selection
            self.timeline.selected = [i for i in self.timeline.selected if self.project.clip(i) is not None]
            if not self._own_change:
                self.clipset.refresh()
            else:
                c = self.project.clip(self.clipset.cid) if self.clipset.cid else None
                if c is not None:
                    self.clipset._update_values(c)
        if what in ("timeline", "all") and (self.project.width, self.project.height) != getattr(self, "_aspect", None):
            self._aspect = (self.project.width, self.project.height)
            self._fit_aspect()
        self.update_title()
        self._update_states()
        self.inset_handles.queue_draw()

    def _refresh_preview(self):
        self._refresh_id = None
        if self.preview is not None and self.preview.building:
            self._refresh_id = GLib.timeout_add(60, self._refresh_preview)
            return False
        if self.preview is not None:
            was = self.playing
            if was:
                self.pause()
            self.preview.refresh()
            self.preview.seek(min(self.playhead, self.project.duration()))
            self._say_bad()
        return False

    def _say_bad(self):
        """Tell the person, once, about clips whose file can't be played here (R9-03)."""
        bad = tuple(getattr(self.preview, "bad", None) or ())
        if bad and bad != self._said_bad:
            self.notice("%s can't be read on this computer, so %s left out of the film."
                        % (", ".join("“%s”" % n for n in bad[:3]), "it is" if len(bad) == 1 else "they are"), 30)
        self._said_bad = bad

    def flush(self):
        """Bring the preview up to date now (tests, export)."""
        if self._refresh_id is not None:
            GLib.source_remove(self._refresh_id)
            self._refresh_preview()

    def edit(self, fn, own=False):
        """Run an edit on the project; an edit that can't be made says why in the status bar."""
        self._own_change = own
        try:
            return fn(self.project)
        except model.EditError as e:
            self.notice(str(e))
            return None
        finally:
            self._own_change = False

    def selection_changed(self):
        self.clipset.refresh()
        self._update_states()
        self.inset_handles.queue_draw()

    def _update_states(self):
        sel = self.timeline.selected_clips()
        self.ribbon.update("muted", "true" if sel and all(c.get("muted") for c in sel) else "false")
        pics = [c for c in sel if c["kind"] == "media"]
        self.ribbon.update("hidden", "true" if pics and all(c.get("hidden") for c in pics) else "false")
        self.ribbon.update("snapping", "true" if self.project.snapping else "false")

    # ------------------------------------------------------------ files
    def open_file(self, path, ask=False):
        if ask and not self.is_blank():
            self.app.open_path(path)
            return
        try:
            p = model.Project.load(path)
        except model.EditError as e:
            self.message("“%s” couldn't be opened." % os.path.basename(path), str(e), Gtk.MessageType.ERROR)
            return False
        except Exception as e:      # noqa: BLE001 — whatever is wrong with the file, say so (R9-15)
            self.message("“%s” couldn't be opened." % os.path.basename(path), str(e), Gtk.MessageType.ERROR)
            return False
        self.adopt(p, os.path.abspath(path))
        self.app.add_recent(self.path)
        return True

    def adopt(self, p, path, changed=False):
        """Make a loaded project this window's (Open, and a recovered project)."""
        self.pause()
        # media from an older version: learn the shape of its pixels and which way up it is (R9-17)
        learned = False
        for m in p.media:
            if "par" not in m:
                got = engine.shape(m)
                if got:
                    m.update(got)
                    learned = True
        if learned and not changed:
            p.mark_saved()
        self.project = p
        p.listen(self._changed)
        p.dirty = bool(changed)
        self.path = path
        self.timeline.selected = []
        self.timeline.thumbs.clear()
        self.playhead = 0.0
        self._said_bad = None
        try:
            self._new_preview()
        except Exception as e:      # noqa: BLE001
            self.notice("The preview couldn't start: %s" % e, 30)
        self.mediabin.refresh()
        self.clipset.refresh()
        self.timeline.zoom_fit()
        self.update_title()
        self._after_seek()
        self._say_bad()
        self.say_missing()
        self._start_sound_copies([m for m in p.media if any(c.get("media") == m["uri"] for c in p.all_clips())])

    def say_missing(self):
        """Name the media files that aren't where the project left them (R9-02)."""
        missing = self.project.missing_media()
        if missing:
            self.notice("%d media file%s couldn't be found: %s. %s marked on the timeline; right-click %s in "
                        "the Media bin and choose Find File." % (
                            len(missing), "" if len(missing) == 1 else "s",
                            ", ".join(m["name"] for m in missing[:3]) + ("…" if len(missing) > 3 else ""),
                            "Its clips are" if len(missing) == 1 else "Their clips are",
                            "it" if len(missing) == 1 else "one"), 40)
        return missing

    def cmd_find_media(self, arg=None):
        """Point a bin item at its file again, wherever it has gone (R9-02)."""
        uris = self.mediabin.selected_uris()
        if not uris:
            self.notice("Choose the media in the bin first.")
            return None
        m = self.project.media_by_uri(uris[0])
        if m is None:
            return None
        path = arg
        if path is None:
            fc = self._chooser("Find “%s”" % m["name"], Gtk.FileChooserAction.OPEN,
                               filters=[("Video, sound and pictures", MEDIA_TYPES), ("All files", ["*"])])
            ok = fc.run() == Gtk.ResponseType.ACCEPT
            path = fc.get_filename() if ok else None
            fc.destroy()
        if not path:
            return None
        try:
            info = engine.probe(path)
        except Exception as e:      # noqa: BLE001
            self.notice("That file can't be used: %s" % e, 15)
            return None
        old = dict(m)
        if bool(old.get("is_image")) != bool(info.get("is_image")) or \
                (bool(old.get("has_video")) and not info.get("has_video") and not info.get("is_image")):
            self.notice("“%s” isn't the same kind of media as “%s”." % (info["name"], old["name"]), 15)
            return None
        got = self.edit(lambda p: p.relink_media(old["uri"], info))
        if got is not None:
            self.mediabin._thumbs.pop(old["uri"], None)
            self.timeline.thumbs.clear()
            self._reshow()
            self.notice("“%s” found." % info["name"])
        return got

    def new_project(self, aspect=None):
        if not self.is_blank():
            win = self.app.new_window()
            if aspect:
                win.run("aspect:" + aspect)
                win.project.undo_stack.clear()
                win.project.mark_saved()
            return win
        if aspect:
            self.run("aspect:" + aspect)
            self.project.undo_stack.clear()
            self.project.mark_saved()
        return self

    def save(self, path=None):
        path = path or self.path
        if path is None:
            return self.save_as()
        if not path.lower().endswith(".reel"):
            path += ".reel"
        try:
            self.project.save(path)
        except OSError as e:
            self.message("The project couldn't be saved.", str(e), Gtk.MessageType.ERROR)
            return False
        self.path = os.path.abspath(path)
        self.app.add_recent(self.path)
        self.update_title()
        self.notice("Saved.")
        from . import recovery
        recovery.clear(self.recovery_id)
        return True

    def _keep_recovery(self):
        """While there are unsaved changes, keep a copy that a crash can't take (asked for with
        Backlog 9). It goes when the project is saved or the window is closed properly."""
        from . import recovery
        try:
            if self.project.dirty and (self.project.undo_stack or self.path or getattr(self.project, "recovered", False)):
                stamp = self.project._stamp()
                if stamp != getattr(self, "_recovery_stamp", None):
                    recovery.write(self.recovery_id, self.doc_name(), self.path, self.project.to_json())
                    self._recovery_stamp = stamp
            else:
                recovery.clear(self.recovery_id)
                self._recovery_stamp = None
        except Exception:       # noqa: BLE001 — never in the way of the work
            pass
        return True

    def _chooser(self, title, action, name=None, filters=()):
        fc = Gtk.FileChooserNative(title=title, transient_for=self, action=action)
        if action == Gtk.FileChooserAction.SAVE:
            fc.set_do_overwrite_confirmation(True)
            if name:
                fc.set_current_name(name)
        for label, pats in filters:
            f = Gtk.FileFilter()
            f.set_name(label)
            for pat in pats:
                (f.add_mime_type if "/" in pat else f.add_pattern)(pat)
            fc.add_filter(f)
        return fc

    def save_as(self):
        fc = self._chooser("Save As", Gtk.FileChooserAction.SAVE, os.path.splitext(self.doc_name())[0] + ".reel",
                           [("Video Editor projects", ["*.reel"])])
        ok = fc.run() == Gtk.ResponseType.ACCEPT
        path = fc.get_filename() if ok else None
        fc.destroy()
        return self.save(path) if path else False

    def open_dialog(self):
        fc = self._chooser("Open", Gtk.FileChooserAction.OPEN, filters=[("Video Editor projects", ["*.reel"])])
        ok = fc.run() == Gtk.ResponseType.ACCEPT
        path = fc.get_filename() if ok else None
        fc.destroy()
        if path:
            self.app.open_path(path, from_window=self)

    def import_dialog(self):
        fc = self._chooser("Import Media", Gtk.FileChooserAction.OPEN,
                           filters=[("Video, sound and pictures", MEDIA_TYPES), ("All files", ["*"])])
        fc.set_select_multiple(True)
        ok = fc.run() == Gtk.ResponseType.ACCEPT
        uris = fc.get_uris() if ok else []
        fc.destroy()
        if uris:
            self.import_uris(uris)

    def import_uris(self, uris):
        """Put files in the media bin (R3-01). Returns their media entries."""
        out, bad = [], []
        uris, strangers = self._files_of(uris)
        for u in strangers:
            bad.append("%s (not a file on this computer)" % (u if len(u) < 60 else u[:57] + "…"))
        for uri in uris:
            m = self.project.media_by_uri(uri)
            if m is None:
                path = model.uri_to_path(uri)
                try:
                    info = engine.probe(path)
                except Exception as e:      # noqa: BLE001
                    bad.append("%s (%s)" % (os.path.basename(path or uri), e))
                    continue
                m = self.edit(lambda p: p.add_media(info))
            if m is not None:
                out.append(m)
        if bad:
            self.notice("Couldn't import: " + "; ".join(bad), 15)
        elif out:
            self.notice("Imported %d file%s." % (len(out), "" if len(out) == 1 else "s"))
            self._mention_proxies(out)
        return out

    def _files_of(self, uris, most=500):
        """(file URIs, the ones that aren't files here). A folder gives the media inside it."""
        import mimetypes
        out, strangers = [], []
        for uri in uris:
            path = model.uri_to_path(uri)
            if path is None:
                strangers.append(uri)
            elif os.path.isdir(path):
                for root, dirs, files in os.walk(path):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    for f in sorted(files):
                        kind = mimetypes.guess_type(f)[0] or ""
                        if kind.split("/")[0] in ("video", "audio", "image") and len(out) < most:
                            out.append(model.path_to_uri(os.path.join(root, f)))
            else:
                out.append(uri)
        return out, strangers

    def _start_sound_copies(self, media):
        """Make the lossless copy of each film's sound in the background (R9-11); the preview
        picks it up when it is ready, and an export waits for any that are not."""
        todo = [dict(m) for m in media if engine.wants_sound_copy(m) and m["uri"] not in self._copying
                and engine.sound_copy(m["uri"]) is None and engine.have_ffmpeg()
                and os.path.exists(model.uri_to_path(m["uri"]) or "")]
        if not todo:
            return 0
        for m in todo:
            self._copying.add(m["uri"])

        def work():
            for m in todo:
                try:
                    got = engine.make_sound_copy(m)
                except Exception:       # noqa: BLE001
                    got = None
                GLib.idle_add(self._sound_copy_done, m["uri"], bool(got))
        import threading
        threading.Thread(target=work, daemon=True).start()
        return len(todo)

    def _sound_copy_done(self, uri, ok):
        self._copying.discard(uri)
        if ok and self.preview is not None and any(c.get("media") == uri for c in self.project.all_clips()) \
                and not self.playing and self._refresh_id is None:
            self._refresh_id = GLib.timeout_add(120, self._refresh_preview)
        return False

    def _mention_proxies(self, media):
        """Big films play back heavily until there are small copies to preview from. Say so once a
        window, and only when there is nothing already made (R5-03)."""
        if self._said_proxies or self.app.settings.get("use_proxies", False):
            return
        big = [m for m in media if m.get("has_video") and not m.get("is_image")
               and (m.get("width") or 0) > PROXY_HINT_WIDTH
               and not os.path.exists(engine.proxy_path(m["uri"]))]
        if not big:
            return
        self._said_proxies = True
        self.notice("%s %dx%d. Make Small Copies, on the Insert tab, gives a smoother preview; an "
                    "export always uses the original." % (
                        "%s is" % big[0]["name"] if len(big) == 1 else "%d of those films are" % len(big),
                        big[0].get("width") or 0, big[0].get("height") or 0), 18)

    def split_sound(self):
        """Whether a clip's own sound is put on the Audio track as its own clip (R5-05)."""
        return bool(self.app.settings.get("split_sound", True))

    def linked_selection(self):
        """Whether picking one clip of a group picks the rest of it (R5-08). Off, or with Alt held
        on the press, a picture and the sound split off it are moved, trimmed and deleted apart."""
        return bool(self.app.settings.get("linked_selection", True))

    def add_media_to_timeline(self, uris, track=None, at=None):
        added, kept = [], []
        for uri in uris:
            m = self.project.media_by_uri(uri)
            if m is None:
                continue
            tr = track if track in model.TRACKS else self.project.media_kind_track(m)
            if tr in ("audio", "music") and not m.get("has_audio"):
                tr = self.project.media_kind_track(m)
            if tr in model.PICTURE_TRACKS and not (m.get("has_video") or m.get("is_image")):
                tr = "audio"
            where = self.playhead if at is None else at
            snd = None
            if (tr in model.PICTURE_TRACKS and self.split_sound() and m.get("has_video")
                    and m.get("has_audio") and not m.get("is_image")):
                got = self.edit(lambda p: p.add_media_split(tr, m, at=where))
                c, snd = got if got else (None, None)
                if c is not None and snd is None:
                    kept.append(m["name"])
            else:
                c = self.edit(lambda p: p.add_clip(tr, m, at=where))
            if c is not None:
                added.append(c["id"])
                if snd is not None:
                    added.append(snd["id"])
                if tr in ("audio", "music") and (m.get("has_video") or m.get("is_image")):
                    # easy to aim a lane low: say so rather than quietly dropping the picture (R5-02)
                    self.notice("“%s” is on the %s track: its sound is in the film, its picture isn't."
                                % (m["name"], model.TRACK_NAMES[tr]), 12)
        if kept:
            self.notice("%s kept its own sound: the sound tracks were busy at that time."
                        % ("“%s”" % kept[0] if len(kept) == 1 else "%d clips" % len(kept)), 14)
        if added:
            self.timeline.select(added)
            self.check_sound_in_step()
            self._start_sound_copies([m for m in (self.project.media_by_uri(u) for u in uris) if m])
        return added

    def check_sound_in_step(self):
        """The check the sound split asks for: every picture still has its own sound under it, at
        the same time and for the same length. Says so when one has slipped (R5-05)."""
        off = self.project.out_of_step()
        if not off:
            return True
        c, snd = off[0]
        self.notice("“%s” and its sound no longer line up: the picture runs %s from %s, the sound %s "
                    "from %s." % (c["name"], model.fmt_time(c["duration"]), model.fmt_time(c["start"]),
                                  model.fmt_time(snd["duration"]), model.fmt_time(snd["start"])), 20)
        return False

    def add_uris(self, uris, track=None, at=None):
        """Files or bin media dropped on the timeline."""
        ms = self.import_uris(uris)
        return self.add_media_to_timeline([m["uri"] for m in ms], track=track, at=at)

    # ------------------------------------------------------------ export (R3-06)
    def export_as(self, fmt="mp4", preset="1080p"):
        missing = engine.missing_encoders(fmt)
        if missing:
            self.message("This computer can't make %s files yet." % engine.FORMATS.get(fmt, fmt),
                         "Missing: %s." % ", ".join(missing), Gtk.MessageType.ERROR)
            return None
        if self.project.duration() <= 0:
            self.message("There's nothing on the timeline to export.")
            return None
        if not self.confirm_picture():
            return None
        self.app.settings["export_format"], self.app.settings["export_preset"] = fmt, preset
        ext = ".webm" if fmt == "webm" else ".mp4"
        fc = self._chooser("Export Video", Gtk.FileChooserAction.SAVE, os.path.splitext(self.doc_name())[0] + ext,
                           [(engine.FORMATS[fmt], ["*" + ext])])
        ok = fc.run() == Gtk.ResponseType.ACCEPT
        path = fc.get_filename() if ok else None
        fc.destroy()
        if not path:
            return None
        if not path.lower().endswith(ext):
            path += ext
        return self.start_export(path, fmt, preset)

    def missing_warnings(self):
        """Clips that will be left out of the film because their file isn't there (R9-02)."""
        gone = self.project.missing_clips()
        if not gone:
            return []
        names = sorted({c["name"] for c in gone})
        return ["%d clip%s left out because %s missing: %s." % (
            len(gone), " is" if len(gone) == 1 else "s are", "its file is" if len(gone) == 1 else "their files are",
            ", ".join(names[:3]) + ("…" if len(names) > 3 else ""))]

    def prepare_export(self):
        """Before a film is rendered: make the copies it needs to come out exactly — speed
        changes, steadying and straightening that haven't been rendered, and lossless sound
        (R9-09, R9-11). The window keeps answering while it works."""
        if not engine.to_prepare(self.project):
            return 0

        def progress(i, n, f, name):
            self.notice("Getting ready to export: %d of %d (%s) %d%%" % (i + 1, n, name, int(f * 100)), 30)
            while Gtk.events_pending():
                Gtk.main_iteration_do(False)
        made = engine.prepare(self.project, progress)
        if made:
            self._reshow()
        return made

    def picture_warnings(self):
        """What a person should be told about this film's picture before it is rendered, in plain
        words. Empty when there is nothing to say (R5-02)."""
        total = self.project.duration()
        if total <= 0:
            return []
        dark = self.project.dark_spans()
        if not dark:
            return []
        said = []
        covered = sum(b - a for a, b in dark)
        if covered > total - 0.25:
            said.append("This film has no picture at all — it would come out black from end to end."
                        " Put a video clip or a picture on the Video track.")
        elif len(dark) == 1 and dark[0][1] > total - 0.25:
            said.append("The last %s of this film has no picture: it would come out black there."
                        % model.fmt_time(dark[0][1] - dark[0][0]))
        else:
            said.append("%s of this film has no picture and would come out black%s."
                        % (model.fmt_time(covered), ", starting at %s" % model.fmt_time(dark[0][0])
                           if dark[0][0] > 0.25 else ""))
        return said

    def sound_warnings(self):
        """What to say about sound that has slipped out of step with its picture (R5-05)."""
        off = self.project.out_of_step()
        if not off:
            return []
        c, snd = off[0]
        more = "" if len(off) == 1 else " (%d clips in all)" % len(off)
        return ["“%s” and the sound split off it no longer line up: the picture runs %s from %s, the "
                "sound %s from %s.%s" % (c["name"], model.fmt_time(c["duration"]),
                                         model.fmt_time(c["start"]), model.fmt_time(snd["duration"]),
                                         model.fmt_time(snd["start"]), more)]

    def confirm_picture(self):
        """Ask before rendering a film whose picture or sound is not what it should be (R5-02)."""
        said = self.picture_warnings() + self.sound_warnings() + self.missing_warnings()
        if not said:
            return True
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                              text="Export this film anyway?")
        d.format_secondary_text(" ".join(said))
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("Export Anyway", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        self.picture_dialog = d
        r = d.run()
        d.destroy()
        self.picture_dialog = None
        return r == Gtk.ResponseType.OK

    def start_export(self, path, fmt, preset):
        """Put an export in the queue. One runs at a time; the rest wait their turn (R4-08). Each
        film is the project as it stood when it was asked for: edits made while it waits belong to
        the next one (R9-22)."""
        used = engine.used_by(self.project, path)
        if used is not None:
            self.message("“%s” is a file this project uses." % os.path.basename(path),
                         "Give the film another name: writing it there would replace its own footage.",
                         Gtk.MessageType.ERROR)
            return None
        self.prepare_export()
        snap = model.Project(copy.deepcopy(self.project.data))
        self.export_queue.append((path, fmt, preset, snap))
        if self.exports:
            self.notice("%s is waiting its turn: %d in the queue." % (os.path.basename(path), len(self.export_queue)))
            self._export_progress()
            return None
        return self._next_export()

    def _next_export(self):
        """Start the export at the head of the queue, if nothing is running."""
        if self.exports or not self.export_queue:
            return None
        path, fmt, preset, snap = self.export_queue.pop(0)
        try:
            ex = engine.Exporter(snap, path, fmt, preset, on_progress=lambda f: self._export_progress(),
                                 on_done=lambda p, err, e=None: None)
        except model.EditError as e:
            self.message(str(e))
            return self._next_export()
        except GLib.Error as e:
            self.message("The film couldn't be made.", e.message, Gtk.MessageType.ERROR)
            return self._next_export()
        ex.on_done = lambda p, err, ex=ex: self._export_done(ex, p, err)
        self.exports.append(ex)
        ex.start()
        self.export_box.show_all()
        self._export_progress()
        return ex

    def _export_progress(self):
        live = [e for e in self.exports if not e.done]
        if not live:
            return
        frac = sum(getattr(e, "fraction", 0.0) for e in live) / len(live)
        self.export_bar.set_fraction(frac)
        waiting = len(self.export_queue)
        said = "Exporting %s… %d%%" % (os.path.basename(live[0].path), int(frac * 100)) if len(live) == 1 else \
               "Exporting %d videos… %d%%" % (len(live), int(frac * 100))
        if waiting:
            said += "  (%d waiting)" % waiting
        self.export_label.set_text(said)

    def _export_done(self, ex, path, err):
        if ex in self.exports:
            self.exports.remove(ex)
        if err == "cancelled":
            self.notice("Export cancelled.")
        elif err:
            self.notice("Export failed: %s" % err, 20)
        else:
            left = len(self.export_queue)
            name = os.path.basename(path)
            read, dark = engine.look_at_film(path, getattr(ex, "duration", 0) / engine.SECOND)
            if read and dark == read:
                # the status bar, not a box in the way: a person who meant to render a black film
                # has already said so at the question before the render started
                self.notice("Exported %s — every frame of it is black." % name, 30)
            elif read and dark > read / 2:
                self.notice("Exported %s — most of it is black." % name, 30)
            elif getattr(ex, "bad", None):
                self.notice("Exported %s — without %s, which can't be read on this computer."
                            % (name, ", ".join("“%s”" % n for n in ex.bad[:3])), 30)
            else:
                self.notice("Exported %s.%s" % (name, " %d still to go." % left if left else ""), 20)
        if self.export_queue:
            self._next_export()
        elif not self.exports:
            self.export_box.hide()

    def cancel_exports(self):
        """Stop what is running and empty the queue (R4-08)."""
        waiting = len(self.export_queue)
        self.export_queue.clear()
        for e in list(self.exports):
            e.cancel()
        if waiting and not self.exports:
            self.export_box.hide()
        if waiting:
            self.notice("%d export(s) taken out of the queue." % waiting)

    # ------------------------------------------------------------ recording (R3-07)
    def record(self, kind):
        if self.recorder is not None:
            self.notice("A recording is already running.")
            return
        from . import record
        xid = device = None
        self._record_opts = {}
        if kind == "screen+camera":
            opts = self.ask_screen_camera()
            if opts is None:
                return None
            self._record_opts = opts
            kind, xid, device = opts["kind"], opts.get("xid"), opts["device"]
            self.pause()
            self.recorder = record.Recorder(kind, self._record_state, xid=xid, device=device,
                                            sound=opts["sound"], view=opts["view"], area=opts.get("area"))
            self._record_at = self.playhead
            self.record_bar = RecordBar(self, self.recorder)
            self.recorder.start()
            return self.recorder
        area = None
        if kind == "screen":
            area = self.ask_which_screen("Record Screen")
            if area is False:
                return None
        if kind == "window":
            if record.is_wayland():
                xid = None
            else:
                wins = [w for w in record.x11_windows() if w[1] and "Recording" not in w[1]]
                if not wins:
                    self.message("There are no windows to record.")
                    return
                xid = self._pick("Record Window", "Which window?", [(t, x) for x, t in wins])
                if xid is None:
                    return
        if kind == "camera":
            cams = record.cameras()
            if not cams:
                self.message("No camera was found.", "Plug in a webcam and try again.")
                return
            device = cams[0][1] if len(cams) == 1 else self._pick("Record Camera", "Which camera?", cams)
            if device is None and len(cams) > 1:
                return
        self.pause()
        self.recorder = record.Recorder(kind, self._record_state, xid=xid, device=device,
                                        sound=kind in ("camera", "voice") or self.app.settings.get("record_sound", False),
                                        view=kind == "camera" and self.app.settings.get("camera_view", True),
                                        area=area)
        self._record_at = self.playhead
        self.record_bar = RecordBar(self, self.recorder)
        self.recorder.start()
        return self.recorder

    def screen_choices(self):
        """[(label, area)] for a desktop with more than one screen: each screen, then all of them
        (area None). Empty with one screen, and on Wayland, where the desktop asks."""
        from . import record
        mons = record.monitors()
        if len(mons) < 2:
            return []
        return mons + [("All screens together", None)]

    def _remembered_screen(self, choices):
        """The screen chosen last time, found again by its label (the first screen if it's gone)."""
        last = self.app.settings.get("record_screen")
        for i, (label, _a) in enumerate(choices):
            if label == last:
                return i
        return 0

    def ask_which_screen(self, title):
        """Record Screen with several screens: which one. The area, None for all of them (or with
        only one screen), or False when cancelled."""
        choices = self.screen_choices()
        if not choices:
            return None
        i = self._pick(title, "Which screen?", [(label, n) for n, (label, _a) in enumerate(choices)],
                       active=self._remembered_screen(choices))
        if i is None:
            return False
        self.app.settings.update(record_screen=choices[i][0])
        return choices[i][1]

    def ask_screen_camera(self):
        """Screen and Camera (R10-03): what to record, which camera, sound, and where the camera
        goes. Returns the choices, or None."""
        from . import record
        cams = record.cameras()
        if not cams:
            self.message("No camera was found.", "Plug in a webcam and try again.")
            return None
        st = self.app.settings
        d = Gtk.Dialog(title="Record Screen and Camera", transient_for=self, modal=True)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("Record", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        g = Gtk.Grid(column_spacing=10, row_spacing=8, margin=12)
        row = [0]

        def add(label, w):
            g.attach(Gtk.Label(label=label, xalign=0), 0, row[0], 1, 1)
            g.attach(w, 1, row[0], 1, 1)
            row[0] += 1
            return w
        what = Gtk.ComboBoxText()
        screens = self.screen_choices()
        sources = [(label, "screen", None, area) for label, area in screens] or [("The whole screen", "screen", None, None)]
        if record.is_wayland():
            sources.append(("A window (the desktop asks which)", "window", None, None))
        else:
            for xid, title in record.x11_windows():
                if title and "Recording" not in title:
                    sources.append(("Window: " + (title if len(title) < 50 else title[:47] + "…"), "window", xid, None))
        for label, _k, _x, _a in sources:
            what.append_text(label)
        what.set_active(self._remembered_screen(screens) if screens else 0)
        add("Record", what)
        cam = Gtk.ComboBoxText()
        for name, _dev in cams:
            cam.append_text(name)
        cam.set_active(0)
        add("Camera", cam)
        corner = Gtk.ComboBoxText()
        for name, _x, _y in model.INSET_CORNERS:
            corner.append_text(name)
        corner.set_active(st.get("camera_corner", 3))
        add("Camera goes", corner)
        size = Gtk.SpinButton.new_with_range(10, 100, 5)
        size.set_value(st.get("camera_size", 30))
        add("Camera size (%)", size)
        sound = Gtk.CheckButton(label="Record the microphone")
        sound.set_active(st.get("record_sound_both", True))
        g.attach(sound, 0, row[0], 2, 1)
        row[0] += 1
        view = Gtk.CheckButton(label="Show my camera while recording")
        view.set_active(st.get("camera_view_both", False))
        view.set_tooltip_text("A small live view in the recording bar. It is on the screen, so the screen recording shows it too.")
        g.attach(view, 0, row[0], 2, 1)
        row[0] += 1
        hint = Gtk.Label(xalign=0, label="The screen goes on the Video track and the camera on Overlay, as an "
                                         "inset. Swap, on the Effects tab, puts them the other way round.")
        hint.set_line_wrap(True)
        hint.set_max_width_chars(46)
        hint.get_style_context().add_class("reel-hint")
        g.attach(hint, 0, row[0], 2, 1)
        d.get_content_area().add(g)
        self.screen_camera_dialog = d
        self.screen_camera_controls = {"what": what, "camera": cam, "corner": corner, "size": size,
                                       "sound": sound, "view": view}
        d.show_all()
        ok = d.run() == Gtk.ResponseType.OK
        out = None
        if ok:
            label, k, xid, area = sources[max(0, what.get_active())]
            if screens and k == "screen":
                st.update(record_screen=label)
            ci = max(0, corner.get_active())
            out = {"kind": k + "+camera", "xid": xid, "area": area, "device": cams[max(0, cam.get_active())][1],
                   "sound": sound.get_active(), "view": view.get_active(),
                   "inset": dict(model.DEFAULT_INSET, size=size.get_value() / 100.0,
                                 x=model.INSET_CORNERS[ci][1], y=model.INSET_CORNERS[ci][2])}
            st.update(camera_corner=ci, camera_size=int(size.get_value()), record_sound_both=sound.get_active(),
                      camera_view_both=view.get_active())
        d.destroy()
        self.screen_camera_dialog = None
        return out

    def _place_screen_camera(self, screen, camera, offset):
        """The two recordings on the timeline, in step: the screen on Video at the playhead, the
        camera on Overlay as an inset, both grouped so they move together (R10-03)."""
        ms = self.import_uris([model.path_to_uri(screen), model.path_to_uri(camera)])
        if len(ms) < 2:
            return None
        ms_screen, ms_cam = ms[0], ms[1]
        at = self._record_at
        cam_at, scr_at = (at + offset, at) if offset >= 0 else (at, at - offset)
        if not self.project.room_on("overlay", cam_at, ms_cam["duration"]):
            self.notice("The Overlay track is busy at the playhead, so the camera went after what's there.", 14)
        with self.project.batch("Record Screen and Camera"):
            ids = self.add_media_to_timeline([ms_screen["uri"]], track="video", at=scr_at)
            cam = self.edit(lambda p: p.add_clip("overlay", ms_cam, at=cam_at))
            if cam is not None:
                inset = (self._record_opts or {}).get("inset")
                if inset:
                    self.edit(lambda p: p.set(cam["id"], label="Inset", inset=inset))
                ids = list(ids or []) + [cam["id"]]
            if len(ids) >= 2:
                for c in self.project.all_clips():
                    if c["id"] in ids and c.get("group"):
                        # the screen and its split-off sound were a pair: one group for all three
                        self.edit(lambda p: p.ungroup([c["id"]]))
                        break
                self.edit(lambda p: p.group(ids))
        self.timeline.select(ids)
        return ids

    def _pick(self, title, prompt, items, active=0):
        d = Gtk.Dialog(title=title, transient_for=self, modal=True)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("Record", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        box = d.get_content_area()
        box.set_spacing(8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.pack_start(Gtk.Label(label=prompt, xalign=0), False, False, 0)
        combo = Gtk.ComboBoxText()
        for label, _v in items:
            combo.append_text(label)
        combo.set_active(active)
        box.pack_start(combo, False, False, 0)
        self.pick_dialog = d
        self.pick_combo = combo
        d.show_all()
        ok = d.run() == Gtk.ResponseType.OK
        i = combo.get_active()
        d.destroy()
        self.pick_dialog = None
        return items[i][1] if ok and i >= 0 else None

    def _record_state(self, state, info):
        if state == "recording":
            return
        bar = getattr(self, "record_bar", None)
        if bar is not None:
            bar.destroy()
            self.record_bar = None
        rec, self.recorder = self.recorder, None
        if state == "error":
            self.message("Recording", info, Gtk.MessageType.ERROR)
            return
        if state == "done" and isinstance(info, tuple):
            screen, camera, offset = info
            if os.path.exists(screen) and os.path.exists(camera):
                self._place_screen_camera(screen, camera, offset)
                self.notice("Recorded the screen and the camera: %s." % os.path.basename(screen), 12)
            return
        if state == "done" and info and os.path.exists(info):
            ms = self.import_uris([model.path_to_uri(info)])
            if ms:
                track = "audio" if rec.kind == "voice" else "video"
                self.add_media_to_timeline([ms[0]["uri"]], track=track, at=self._record_at)
                self.notice("Recorded %s." % os.path.basename(info), 12)

    # ------------------------------------------------------------ clipboard
    def copy_clips(self, cut=False):
        sel = self.timeline.selected_clips()
        if not sel:
            self.notice("Select clips to %s." % ("cut" if cut else "copy"))
            return
        base = min(c["start"] for c in sel)
        items = []
        for c in sel:
            track = self.project.find(c["id"])[0]
            m = self.project.media_by_uri(c["media"]) if c["kind"] == "media" else None
            items.append({"track": track, "clip": copy.deepcopy(c), "offset": c["start"] - base,
                          "media": copy.deepcopy(m) if m else None})
        self.app.clipboard = items
        if cut:
            self.edit(lambda p: p.delete([c["id"] for c in sel]))
            self.timeline.select([])

    def paste(self):
        items = getattr(self.app, "clipboard", None)
        if not items:
            self.notice("There's nothing to paste.")
            return
        new = self.edit(lambda p: p.paste(items, self.playhead))
        if new:
            self.timeline.select([c["id"] for c in new])

    # ------------------------------------------------------------ commands
    def sel_or_say(self, what="a clip", kinds=None):
        sel = self.timeline.selected_clips()
        if kinds:
            sel = [c for c in sel if c["kind"] in kinds]
        if not sel:
            self.notice("Select %s on the timeline first." % what)
        return sel

    def each(self, label, fn, what="a clip", kinds=None):
        sel = self.sel_or_say(what, kinds)
        if not sel:
            return
        with self.project.batch(label):         # however many clips, one step for Undo (R9-29)
            for c in sel:
                self.edit(lambda p, c=c: fn(p, c))

    def run(self, cmd):
        if cmd is None:
            return None
        if self.keytips.active:
            self.keytips.leave()
        name, _, arg = cmd.partition(":")
        fn = getattr(self, "cmd_" + name.replace("-", "_"), None)
        if fn is None:
            self.notice("“%s” isn't available in Video Editor." % name)
            return None
        return fn(arg) if arg else fn()

    # file
    def cmd_new(self, aspect=None):
        return self.new_project(aspect)

    def cmd_open(self):
        self.open_dialog()

    def cmd_save(self):
        return self.save()

    def cmd_save_as(self):
        return self.save_as()

    def cmd_close(self):
        if not self.on_delete(self, None):
            self.destroy()

    def cmd_export(self, arg=None):
        if arg:
            fmt, _, preset = arg.partition("/")
            return self.export_as(fmt or "mp4", preset or "1080p")
        self.show_backstage("export")

    def cmd_import_media(self):
        self.import_dialog()

    def cmd_add_to_timeline(self):
        uris = self.mediabin.selected_uris()
        if not uris:
            self.notice("Choose media in the bin first.")
            return
        self.add_media_to_timeline(uris)

    def cmd_remove_media(self):
        for uri in self.mediabin.selected_uris():
            self.edit(lambda p, u=uri: p.remove_media(u))

    # edit
    def cmd_undo(self):
        label = self.project.undo()
        self.notice("Undid %s." % label if label else "Nothing to undo.")

    def cmd_redo(self):
        label = self.project.redo()
        self.notice("Redid %s." % label if label else "Nothing to redo.")

    def cmd_cut(self):
        self.copy_clips(cut=True)

    def cmd_copy(self):
        self.copy_clips()

    def cmd_paste(self):
        self.paste()

    def cmd_delete(self, ripple=False):
        sel = self.sel_or_say("clips to delete")
        if sel:
            self.edit(lambda p: p.delete([c["id"] for c in sel], ripple=ripple))
            self.timeline.select([])
            short = getattr(self.project, "ripple_short", 0.0) if ripple else 0.0
            if short > 0.01:
                # a clip a grouped partner would land on stays where it is (R9-05)
                self.notice("%.1f s of the gap stays open: closing it all would put a clip on another "
                            "track on top of one that stays. Move that clip, or delete with the "
                            "picture and its sound together." % short)
                self.project.ripple_short = 0.0

    def cmd_ripple_delete(self):
        self.cmd_delete(ripple=True)

    def cmd_select_all(self):
        self.timeline.select([c["id"] for c in self.project.all_clips()])

    def cmd_split(self):
        sel = self.timeline.selected_clips()
        ids = [c["id"] for c in sel] or None
        new = self.edit(lambda p: p.split_at(self.playhead, ids))
        if new:
            self.timeline.select([c["id"] for c in new])

    def cmd_trim_start(self):
        self.each("Trim", lambda p, c: p.trim_to_playhead(c["id"], self.playhead, "start"))

    def cmd_trim_end(self):
        self.each("Trim", lambda p, c: p.trim_to_playhead(c["id"], self.playhead, "end"))

    def cmd_clip_properties(self):
        if self.sel_or_say():
            self.clipset.refresh()
            self.clipset.sw.get_vadjustment().set_value(0)

    # playback
    def cmd_play(self):
        self.toggle_play()

    def cmd_frame_back(self):
        self.step(-1)

    def cmd_frame_forward(self):
        self.step(1)

    def cmd_go_start(self):
        self.pause()
        self.seek(0.0)

    def cmd_go_end(self):
        self.pause()
        self.seek(self.project.duration())

    def cmd_go_to_time(self, arg=None):
        """Jump the playhead to a time the person types: the way to reach the middle of a long film
        without dragging all the way there (R5-01). go-to-time:90 goes straight there."""
        if arg:
            t = model.parse_time(arg, self.project.fps)
            if t is not None:
                self.pause()
                self.seek(t)
                self.timeline.centre_on(t)
            return t
        d = Gtk.Dialog(title="Go to Time", transient_for=self, modal=True)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("Go", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        box = d.get_content_area()
        box.set_spacing(8)
        for m in ("set_margin_start", "set_margin_end", "set_margin_top", "set_margin_bottom"):
            getattr(box, m)(12)
        box.pack_start(Gtk.Label(label="Time in the film (minutes:seconds, or hours:minutes:seconds):", xalign=0),
                       False, False, 0)
        entry = Gtk.Entry()
        entry.set_text(model.fmt_time(self.playhead, self.project.fps))
        entry.set_width_chars(16)
        entry.set_activates_default(True)
        box.pack_start(entry, False, False, 0)
        box.pack_start(Gtk.Label(label="This film runs to %s." % model.fmt_time(self.project.duration(), self.project.fps),
                                 xalign=0), False, False, 0)
        self.time_dialog = (d, entry)
        d.show_all()
        r = d.run()
        text = entry.get_text()
        d.destroy()
        self.time_dialog = None
        if r != Gtk.ResponseType.OK:
            return None
        t = model.parse_time(text, self.project.fps)
        if t is None:
            self.notice("“%s” isn't a time." % text.strip())
            return None
        self.pause()
        self.seek(t)
        self.timeline.centre_on(t)
        return t

    def cmd_full_screen(self):
        self.full_screen()

    # ---------------------------------------------------------------- groups of clips (R4-06)
    def cmd_group(self):
        ids = [c["id"] for c in self.timeline.selected_clips()]
        gid = self.edit(lambda p: p.group(ids))
        if gid:
            self.timeline.select(ids)
            self.notice("Grouped. The clips now move and trim as one; Ungroup breaks them up again.")

    def cmd_ungroup(self):
        ids = [c["id"] for c in self.timeline.selected_clips()]
        n = self.edit(lambda p: p.ungroup(ids))
        if n:
            self.timeline.select(ids)
            self.notice("%d clips are on their own again." % n)

    # ---------------------------------------------------------------- markers (R4-05)
    def marker_here(self):
        """The marker at the playhead, or the nearest one within half a second."""
        return self.project.marker_at(self.playhead, max(0.5, 6.0 / max(self.timeline.pps, 1.0)))

    def cmd_marker_add(self):
        mid = self.edit(lambda p: p.add_marker(self.playhead))
        if mid is not None:
            self.timeline.refresh()
            self.notice("Marker at %s. M adds one, Rename names it." % model.fmt_time(self.playhead))
        return mid

    def cmd_marker_next(self):
        m = self.project.next_marker(self.playhead)
        if m is None:
            self.notice("No marker after here.")
            return
        self.pause()
        self.seek(m["t"])
        if m["name"]:
            self.notice(m["name"])

    def cmd_marker_prev(self):
        m = self.project.prev_marker(self.playhead)
        if m is None:
            self.notice("No marker before here.")
            return
        self.pause()
        self.seek(m["t"])
        if m["name"]:
            self.notice(m["name"])

    def cmd_marker_delete(self):
        m = self.marker_here()
        if m is None:
            self.notice("No marker at the playhead.")
            return
        self.edit(lambda p: p.remove_markers([m["id"]]))
        self.timeline.refresh()

    def cmd_marker_clear(self):
        n = len(self.project.markers())
        if not n:
            self.notice("There are no markers.")
            return
        self.edit(lambda p: p.clear_markers())
        self.timeline.refresh()
        self.notice("%d markers deleted." % n)

    def cmd_marker_rename(self, arg=None):
        """Name a marker and pick its colour. Without a marker at the playhead, one is put there."""
        m = self.marker_here()
        if m is None:
            mid = self.cmd_marker_add()
            m = self.project.marker(mid) if mid is not None else None
        if m is None:
            return
        d = Gtk.Dialog(title="Marker", transient_for=self, modal=True)
        d.add_button("Delete", Gtk.ResponseType.REJECT)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("OK", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        box = d.get_content_area()
        box.set_spacing(8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.pack_start(Gtk.Label(label="Marker at %s" % model.fmt_time(m["t"], self.project.fps), xalign=0), False, False, 0)
        entry = Gtk.Entry()
        entry.set_text(m.get("name", ""))
        entry.set_width_chars(28)
        entry.set_activates_default(True)
        box.pack_start(entry, False, False, 0)
        colors = Gtk.ComboBoxText()
        keys = [k for k, _ in model.MARKER_COLORS]
        for _k, label in model.MARKER_COLORS:
            colors.append_text(label)
        colors.set_active(keys.index(m.get("color", "yellow")) if m.get("color", "yellow") in keys else 0)
        row = Gtk.Box(spacing=8)
        row.pack_start(Gtk.Label(label="Colour:", xalign=0), False, False, 0)
        row.pack_start(colors, False, False, 0)
        box.pack_start(row, False, False, 0)
        self.marker_dialog = (d, {"name": entry, "color": colors})
        d.show_all()
        r = d.run()
        name, color = entry.get_text().strip(), keys[max(0, colors.get_active())]
        d.destroy()
        self.marker_dialog = None
        if r == Gtk.ResponseType.REJECT:
            self.edit(lambda p: p.remove_markers([m["id"]]))
        elif r == Gtk.ResponseType.OK:
            self.edit(lambda p: p.set_marker(m["id"], name=name, color=color))
        self.timeline.refresh()

    # insert
    def cmd_record_screen(self):
        return self.record("screen")

    def cmd_record_window(self):
        return self.record("window")

    def cmd_record_camera(self):
        return self.record("camera")

    def cmd_record_voice(self):
        return self.record("voice")

    def cmd_record_screen_camera(self):
        return self.record("screen+camera")

    def _insert_text(self, kind):
        c = self.edit(lambda p: p.add_clip("titles", kind, at=self.playhead))
        if c is not None:
            self.timeline.select([c["id"]])
            GLib.idle_add(self._focus_title_text)
        return c

    def _focus_title_text(self):
        tv = self.clipset.controls.get("text")
        if tv is not None:
            tv.grab_focus()
            b = tv.get_buffer()
            b.select_range(b.get_start_iter(), b.get_end_iter())
        return False

    def cmd_insert_title(self):
        return self._insert_text("title")

    def cmd_insert_lower_third(self):
        return self._insert_text("lower-third")

    def cmd_insert_caption(self):
        return self._insert_text("caption")

    # preview quality (R4-04)
    def cmd_preview_quality(self, arg="1"):
        """Play the preview at full size, half or quarter. Exports are not affected."""
        try:
            d = int(str(arg).strip())
        except ValueError:
            d = 1
        d = d if d in (1, 2, 4) else 1
        self.app.settings["preview_quality"] = d
        self.app.save_settings()
        if self.preview is not None:
            self.preview.set_quality(d)
            self._after_seek()
        self.notice({1: "Preview at full size.", 2: "Preview at half size.",
                     4: "Preview at quarter size."}[d])
        return d

    # proxies (R4-04)
    def cmd_make_proxies(self, which=None):
        """Small copies of the big videos, for a smoother preview. The originals are what any
        export uses."""
        from . import engine
        want = [m for m in self.project.media if m.get("has_video") and not m.get("is_image")]
        chosen = self.mediabin.selected_uris()
        if chosen:
            want = [m for m in want if m["uri"] in chosen]
        if not want:
            self.notice("There are no videos in the bin to copy.")
            return 0
        todo = [m for m in want if not os.path.exists(engine.proxy_path(m["uri"]))]
        if not todo:
            self.notice("Every one of those already has a small copy.")
            self.cmd_use_proxies("on")
            return 0
        self.notice("Making %d small cop%s…" % (len(todo), "y" if len(todo) == 1 else "ies"))
        made = []
        for i, m in enumerate(todo):
            self.notice("Making small copies: %d of %d (%s)…" % (i + 1, len(todo), m["name"]))
            while Gtk.events_pending():
                Gtk.main_iteration_do(False)
            if engine.make_proxy(m):
                made.append(m["name"])
        if made:
            self.cmd_use_proxies("on")
            self.notice("%d small cop%s ready; the preview uses them." % (len(made), "y" if len(made) == 1 else "ies"))
        else:
            self.notice("The small copies couldn't be made.")
        return len(made)

    def cmd_use_proxies(self, arg="toggle"):
        """Whether the preview plays the small copies."""
        cur = bool(self.app.settings.get("use_proxies", False))
        on = not cur if arg == "toggle" else arg in ("on", "1", "true", "yes")
        self.app.settings["use_proxies"] = on
        self.app.save_settings()
        if self.preview is not None:
            self.preview.set_proxies(on)
            self._after_seek()
        self.notice("The preview plays the small copies." if on else "The preview plays the original files.")
        return on

    def cmd_remove_proxies(self):
        from . import engine
        n = engine.forget_proxies()
        self.app.settings["use_proxies"] = False
        self.app.save_settings()
        if self.preview is not None:
            self.preview.set_proxies(False)
        self.notice("%d small cop%s removed." % (n, "y" if n == 1 else "ies"))
        return n

    def _reshow(self):
        """The media behind a clip changed under us (a corrected copy appeared or went): build the
        preview again and redraw."""
        self._refresh_preview()
        self._after_seek()

    # steadying and straightening (R4-07)
    def _fixed(self, c):
        """Whether the clip, as it now stands, already has its corrected copy."""
        from . import engine
        cur = self.project.clip(c["id"]) or c
        return engine.fix_settings(cur) is None or engine.fixed_copy(cur["media"], cur) is not None

    def cmd_steady(self, arg="toggle"):
        """Take the shake out of the selected video clips."""
        sel = self.sel_or_say("a video clip", kinds=("media",))
        if not sel:
            return 0
        on = arg in ("on", "1", "true", "yes") if arg != "toggle" else not all(c.get("steady") for c in sel)
        with self.project.batch("Steady"):
            for c in sel:
                self.edit(lambda p, c=c: p.set(c["id"], label="Steady", steady=on))
        if not on:
            self.notice("Steadying off; the clips play as they were filmed.")
            self._reshow()
            return 0
        if all(self._fixed(c) for c in sel):
            self.notice("Steadying on; the corrected copies are already made.")
            self._reshow()
        else:
            self.notice("Steadying on. Choose Render Correction to make the corrected copy.")
        return 1

    def cmd_lens(self, arg="0"):
        """Straighten the lens on the selected video clips: -100 to 100."""
        sel = self.sel_or_say("a video clip", kinds=("media",))
        if not sel:
            return 0
        try:
            v = max(-100.0, min(100.0, float(arg))) / 100.0
        except ValueError:
            self.notice("Straighten takes a number from -100 to 100.")
            return 0
        with self.project.batch("Straighten"):
            for c in sel:
                self.edit(lambda p, c=c: p.set(c["id"], label="Straighten", lens=v))
        if abs(v) < 1e-6:
            self.notice("Straightening off; the clips play as they were filmed.")
            self._reshow()
            return 0
        if all(self._fixed(c) for c in sel):
            self.notice("Straightening set; the corrected copies are already made.")
            self._reshow()
        else:
            self.notice("Straightening set. Choose Render Correction to make the corrected copy.")
        return 1

    def _render_fixes(self, sel, doing="Rendering"):
        """Render the copies these clips ask for: steadied, straightened, run at their own speed,
        or any mix. How many were made, or -1 when ffmpeg is missing and the user has been told."""
        from . import engine
        want = []
        for c in sel:
            m = self.project.media_by_uri(c["media"])
            st = engine.fix_settings(c)
            if st is None or m is None or m.get("is_image"):
                continue
            if engine.fixed_copy(c["media"], c) is None:
                want.append((c, m, st))
        if not want:
            return 0
        if not engine.have_ffmpeg():
            self.notice(engine.FFMPEG_MISSING, seconds=20)
            return -1
        done = 0
        for i, (c, m, st) in enumerate(want):
            def progress(f, i=i, c=c):
                self.notice("%s %d of %d (%s): %d%%" % (doing, i + 1, len(want), c["name"], int(f * 100)))
                while Gtk.events_pending():
                    Gtk.main_iteration_do(False)
            progress(0.0)
            if engine.make_fix(m, st, on_progress=progress):
                done += 1
        if done:
            self._reshow()
        return done

    def cmd_steady_apply(self, arg=None):
        """Render the copies the selected clips ask for. Video Editor edits those copies from here on, in
        the preview and in any export."""
        from . import engine
        sel = self.sel_or_say("a video clip", kinds=("media",))
        if not sel:
            return 0
        done = self._render_fixes(sel)
        if done < 0:
            return 0
        if done:
            self.notice("%d clip%s rendered; the preview plays the rendered copies."
                        % (done, "" if done == 1 else "s"))
        elif any(engine.fix_settings(c) for c in sel):
            self.notice("Those are ready; the preview plays the rendered copies.")
            self._reshow()
        else:
            self.notice("Turn on Steady, move Straighten or choose a speed first.")
        return done

    def cmd_remove_fixes(self):
        """Throw the corrected copies away; the clips play as they were filmed again."""
        from . import engine
        n = engine.forget_fixes()
        self._reshow()
        self.notice("%d corrected cop%s removed." % (n, "y" if n == 1 else "ies"))
        return n

    # subtitles (R4-03)
    def cmd_import_subtitles(self, path=None):
        """Read an .srt into caption clips on the Titles track."""
        from . import subtitles
        if path is None:
            fc = self._chooser("Import Subtitles", Gtk.FileChooserAction.OPEN,
                               filters=[("Subtitles (.srt)", ["*.srt"]), ("All files", ["*"])])
            ok = fc.run() == Gtk.ResponseType.ACCEPT
            path = fc.get_filename() if ok else None
            fc.destroy()
        if not path:
            return None
        skipped = []
        try:
            with open(path, "rb") as f:
                entries = subtitles.parse(subtitles.decode(f.read()), skipped)
        except OSError as e:
            self.notice("Couldn't read %s: %s" % (os.path.basename(path), e))
            return None
        if not entries:
            self.notice("There are no subtitles in that file.")
            return None
        made = self.edit(lambda p: p.add_subtitles(entries))
        self.notice("%d subtitles added to the Titles track.%s" % (
            len(entries), " %d couldn't be read and %s left out." % (len(skipped), "was" if len(skipped) == 1 else "were")
            if skipped else ""), 15 if skipped else 8)
        return made

    def cmd_export_subtitles(self, path=None):
        """Write the caption clips out as an .srt."""
        from . import subtitles
        entries = subtitles.from_clips(self.project.track("titles"))
        if not entries:
            self.notice("There are no captions to write out. Insert > Caption makes one.")
            return None
        if path is None:
            fc = self._chooser("Export Subtitles", Gtk.FileChooserAction.SAVE,
                               os.path.splitext(self.doc_name())[0] + ".srt",
                               [("Subtitles (.srt)", ["*.srt"])])
            ok = fc.run() == Gtk.ResponseType.ACCEPT
            path = fc.get_filename() if ok else None
            fc.destroy()
        if not path:
            return None
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(subtitles.write(entries))
        except OSError as e:
            self.notice("Couldn't write %s: %s" % (os.path.basename(path), e))
            return None
        self.notice("%d subtitles written to %s." % (len(entries), os.path.basename(path)))
        return path

    # transitions (R3-03)
    def cmd_transition(self, kind):
        sel = self.sel_or_say("the clip to transition into")
        if not sel:
            return
        # a picture's own sound is selected along with it: the transition is the picture's (R9-07)
        pics = [c for c in sel if self.project.find(c["id"])[0] in model.PICTURE_TRACKS]
        if not pics:
            self.notice("Transitions are for the Video and Titles tracks; on sound, use fades.")
            return
        with self.project.batch("Transition"):
            for c in pics:
                dur = (c.get("transition") or {}).get("duration") or self.app.settings.get("transition_duration", 1.0)
                self.edit(lambda p, c=c: p.set_transition(c["id"], None if kind == "none" else kind, dur))

    def cmd_transition_duration(self, secs):
        self.app.settings["transition_duration"] = float(secs)
        with self.project.batch("Transition"):
            for c in self.timeline.selected_clips():
                tr = c.get("transition")
                if tr:
                    self.edit(lambda p, c=c, tr=tr: p.set_transition(c["id"], tr["type"], float(secs)))

    # effects
    def cmd_color(self, what):
        def apply(p, c):
            col = dict(c.get("color") or {})
            if what == "bw":
                col["saturation"] = 0.0
            elif what == "brighter":
                col["brightness"] = min(1.0, col.get("brightness", 0.0) + 0.1)
            elif what == "darker":
                col["brightness"] = max(-1.0, col.get("brightness", 0.0) - 0.1)
            elif what == "contrast+":
                col["contrast"] = min(2.0, col.get("contrast", 1.0) + 0.15)
            elif what == "contrast-":
                col["contrast"] = max(0.0, col.get("contrast", 1.0) - 0.15)
            else:
                col = model.clip_defaults()["color"]
            return p.set(c["id"], label="Colour", color=col)
        self.each("Colour", apply, "a video clip or picture", kinds=("media",))

    def cmd_speed(self, x):
        """Slow motion or fast forward. Short footage is rendered to a copy that runs at that speed
        there and then, so its sound keeps step with its picture to the sample (R5-07)."""
        from . import engine
        sel = self.sel_or_say("a video or sound clip", kinds=("media",))
        if not sel:
            return 0
        done = set()
        with self.project.batch("Speed"):
            for c in sel:
                if c["id"] in done:
                    continue
                # a picture and its sound change together: once, not once each (R9-04, R9-29)
                for other in self.project.group_members(c.get("group")):
                    if abs(other["start"] - c["start"]) <= model.EPS and abs(other["duration"] - c["duration"]) <= model.EPS:
                        done.add(other["id"])
                done.add(c["id"])
                self.edit(lambda p, c=c: p.set_speed(c["id"], float(x)))
        sel = [c for c in (self.project.clip(i) for i in sorted(done)) if c is not None]
        want, long, seen = [], [], set()
        for c in sel:
            now = self.project.clip(c["id"])
            if now is None:
                continue
            # a picture and the sound split off it change speed together (R5-05), so both render
            for cid in (now["id"], now.get("sound_clip"), now.get("picture_clip")):
                cur = self.project.clip(cid) if cid else None
                if cur is None or cur["id"] in seen:
                    continue
                seen.add(cur["id"])
                m = self.project.media_by_uri(cur["media"])
                if m is None or m.get("is_image") or engine.fix_settings(cur) is None:
                    continue
                (long if float(m.get("duration") or 0) > engine.RETIME_AUTO else want).append(cur)
        if want:
            self._render_fixes(want, "Changing the speed of")
        if long:
            # long footage renders in the background; an export waits for it (R9-09)
            self._render_later(long)
            self.notice("“%s” is long: its new speed is being rendered in the background. Until it "
                        "is done the preview %s." % (long[0]["name"], "is rough" if engine.retime_in_preview()
                                                     else "plays a quick small copy once that is ready"), seconds=15)
        else:
            self.notice("Speed %g×." % float(x))
        return 1

    def _render_later(self, clips):
        """Render the copies these clips ask for on a thread, then show them (R9-09)."""
        jobs = []
        for c in clips:
            m = self.project.media_by_uri(c["media"])
            st = engine.fix_settings(c)
            if m is not None and st is not None and engine.fixed_copy(c["media"], c) is None \
                    and (m["uri"], st) not in self._copying:
                self._copying.add((m["uri"], st))
                jobs.append((dict(m), st))
        if not jobs or not engine.have_ffmpeg():
            return 0

        def work():
            if not engine.retime_in_preview():
                # first a quick small copy, so the preview runs the clip at its new speed within
                # moments instead of freezing partway until the real copy is done (R9-09)
                for m, st in jobs:
                    if abs(st[3] - 1.0) > 1e-9:
                        try:
                            if engine.make_fix(m, st, draft=True):
                                GLib.idle_add(self._reshow_idle)
                        except Exception:       # noqa: BLE001
                            pass
            for m, st in jobs:
                try:
                    got = engine.make_fix(m, st)
                except Exception:       # noqa: BLE001
                    got = None
                GLib.idle_add(self._render_later_done, (m["uri"], st), m["name"], bool(got))
        import threading
        threading.Thread(target=work, daemon=True).start()
        return len(jobs)

    def _reshow_idle(self):
        self._reshow()
        return False

    def _render_later_done(self, key, name, ok):
        self._copying.discard(key)
        if ok:
            self._reshow()
            self.notice("“%s” is rendered at its new speed." % name)
        return False

    def cmd_panzoom(self, how):
        self.each("Pan and Zoom", lambda p, c: p.set(c["id"], label="Pan and Zoom", panzoom=None if how == "none" else how),
                  "a picture or video clip", kinds=("media",))

    def cmd_zoom(self, z):
        self.each("Zoom", lambda p, c: p.set(c["id"], label="Zoom", zoom=float(z)), "a picture or video clip", kinds=("media",))

    def cmd_picture_reset(self):
        d = model.clip_defaults()
        self.each("Reset Picture", lambda p, c: p.set(c["id"], label="Reset Picture", zoom=1.0, panzoom=None, crop=d["crop"]),
                  "a picture or video clip", kinds=("media",))

    def cmd_picture(self, what):
        if what == "reset":
            self.cmd_picture_reset()

    def cmd_crop(self):
        sel = self.sel_or_say("a picture or video clip", kinds=("media",))
        if not sel:
            return
        c = sel[0]
        cr = dict(c.get("crop") or {})
        d = Gtk.Dialog(title="Crop", transient_for=self, modal=True)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("OK", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        g = Gtk.Grid(column_spacing=10, row_spacing=6, margin=12)
        spins = {}
        for i, (k, lab) in enumerate((("l", "Left"), ("r", "Right"), ("t", "Top"), ("b", "Bottom"))):
            g.attach(Gtk.Label(label=lab + " (%):", xalign=0), 0, i, 1, 1)
            sp = Gtk.SpinButton.new_with_range(0, 45, 1)
            sp.set_value(round(cr.get(k, 0) * 100))
            sp.set_activates_default(True)
            spins[k] = sp
            g.attach(sp, 1, i, 1, 1)
        d.get_content_area().add(g)
        self.crop_dialog = (d, spins)
        d.show_all()
        ok = d.run() == Gtk.ResponseType.OK
        vals = {k: sp.get_value() / 100.0 for k, sp in spins.items()}
        d.destroy()
        self.crop_dialog = None
        if ok:
            with self.project.batch("Crop"):
                for c in sel:
                    self.edit(lambda p, c=c: p.set(c["id"], label="Crop", crop=vals))

    def cmd_fade_in(self, secs):
        self.each("Fade In", lambda p, c: p.set(c["id"], label="Fade In", fade_in=float(secs)))

    def cmd_fade_out(self, secs):
        self.each("Fade Out", lambda p, c: p.set(c["id"], label="Fade Out", fade_out=float(secs)))

    # audio (R3-05)
    def cmd_volume(self, v):
        self.each("Volume", lambda p, c: p.set(c["id"], label="Volume", volume=float(v)), "a clip with sound", kinds=("media",))

    def cmd_mute(self):
        sel = self.sel_or_say("a clip with sound", kinds=("media",))
        on = not all(c.get("muted") for c in sel)
        with self.project.batch("Mute"):
            for c in sel:
                self.edit(lambda p, c=c: p.set(c["id"], label="Mute", muted=on))

    def cmd_music_bed(self):
        sel = [c for c in self.timeline.selected_clips() if self.project.find(c["id"])[0] == "music"]
        if not sel:
            sel = list(self.project.track("music"))
        if not sel:
            self.notice("Put music on the Music track first; it then dips under speech on the Audio track.")
            return
        on = not all(c.get("music_bed") for c in sel)
        with self.project.batch("Music Bed"):
            for c in sel:
                self.edit(lambda p, c=c: p.set(c["id"], label="Music Bed", music_bed=on))
        self.notice("Music bed on: the music dips under voice-over on the Audio track." if on else "Music bed off.")

    def _kf_target(self):
        sel = self.sel_or_say("a clip with sound", kinds=("media",))
        out = []
        for c in sel:
            if c["start"] <= self.playhead <= model.end_of(c):
                out.append(c)
        if sel and not out:
            self.notice("Move the playhead over the clip first.")
        return out

    def cmd_keyframe_add(self):
        for c in self._kf_target():
            t = self.playhead - c["start"]
            kf = [list(x) for x in c.get("keyframes", [])]
            v = engine._piecewise([tuple(x) for x in kf], t) if kf else 1.0
            kf = [x for x in kf if abs(x[0] - t) > 0.02] + [[t, v]]
            self.edit(lambda p, c=c, kf=kf: p.set_keyframes(c["id"], kf))

    def cmd_keyframe_dip(self):
        for c in self._kf_target():
            t = self.playhead - c["start"]
            kf = [list(x) for x in c.get("keyframes", [])]
            v = engine._piecewise([tuple(x) for x in kf], t) if kf else 1.0
            pts = [[max(0.0, t - 0.4), v], [t, v * 0.3], [min(c["duration"], t + 2.0), v * 0.3],
                   [min(c["duration"], t + 2.4), v]]
            kf = [x for x in kf if not (t - 0.4 <= x[0] <= t + 2.4)] + pts
            self.edit(lambda p, c=c, kf=kf: p.set_keyframes(c["id"], kf))

    def cmd_keyframe_clear(self):
        self.each("Volume Points", lambda p, c: p.set_keyframes(c["id"], []), "a clip with sound", kinds=("media",))

    # view
    def cmd_zoom_in(self):
        self.timeline.set_zoom(self.timeline.pps * 1.5)

    def cmd_zoom_out(self):
        self.timeline.set_zoom(self.timeline.pps / 1.5)

    def cmd_zoom_fit(self):
        self.timeline.zoom_fit()

    def cmd_snapping(self, on=None):
        self.project.snapping = self.snap_check.get_active() if on is None else on == "on"
        self.notice("Snapping %s." % ("on" if self.project.snapping else "off"))

    def cmd_linked_selection(self, on=None):
        """Whether picking one clip of a group picks the rest of it (Ctrl+L) (R5-08)."""
        want = (self.link_check.get_active() if on is None else on == "on") \
            if hasattr(self, "link_check") else (on == "on")
        self.app.settings["linked_selection"] = bool(want)
        if hasattr(self, "link_check"):
            self.link_check.set_checked(want)
        if not want:
            self.timeline.select(list(self.timeline.selected))      # drop the clips linking added
        self.notice("Picking one clip of a group %s." % ("picks the rest of it" if want
                                                         else "picks that one only"))
        return want

    def cmd_line_up_sound(self):
        """Put a slipped sound clip back exactly under its picture (R5-08)."""
        sel = self.sel_or_say("a clip whose sound has slipped")
        if not sel:
            return None
        done = []
        for c in sel:
            try:
                if self.edit(lambda p, cid=c["id"]: p.line_up_sound(cid)) is not None:
                    done.append(c["name"])
            except model.EditError:
                continue
        if done:
            self.notice("Lined the sound back up under %s." % ", ".join("“%s”" % n for n in done[:3]))
        else:
            self.notice("Nothing to line up: the sound is already under its picture.")
        return done

    def cmd_split_sound(self, on=None):
        """Whether a clip added to the Video track leaves its sound on the Audio track (R5-05)."""
        want = (self.split_check.get_active() if on is None else on == "on") if hasattr(self, "split_check") \
            else (on == "on")
        self.app.settings["split_sound"] = bool(want)
        if hasattr(self, "split_check"):
            self.split_check.set_checked(want)
        self.notice("A clip's own sound %s." % ("goes on the Audio track" if want
                                                else "stays with the picture"))
        return want

    def cmd_aspect(self, a):
        """The project's shape (R10-01): a ratio such as 16:9 or 2.39:1, or "custom" to ask."""
        if a == "custom":
            a = self.ask_shape()
            if not a:
                return None
        try:
            rw, _, rh = a.partition(":")
            w, h = model.shape_size(float(rw), float(rh))
        except (ValueError, model.EditError) as e:
            self.notice(str(e) if isinstance(e, model.EditError) else "“%s” isn't a shape: give it as width:height." % a)
            return None
        self.edit(lambda p: p.set_size(w, h))
        self.notice("The video is %s now (%d × %d)." % (model.shape_name(w, h), w, h))
        return (w, h)

    def ask_shape(self):
        """Custom Shape: any ratio, as width : height. Returns "w:h" or None."""
        d = Gtk.Dialog(title="Custom Shape", transient_for=self, modal=True)
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button("OK", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        g = Gtk.Grid(column_spacing=8, row_spacing=8, margin=12)
        g.attach(Gtk.Label(label="Width : height", xalign=0), 0, 0, 1, 1)
        w0, h0 = self.project.width, self.project.height
        sw = Gtk.SpinButton.new_with_range(0.1, 100, 0.01)
        sh = Gtk.SpinButton.new_with_range(0.1, 100, 0.01)
        sw.set_digits(2)
        sh.set_digits(2)
        name = model.shape_name(w0, h0).split(":")
        sw.set_value(float(name[0]))
        sh.set_value(float(name[1]))
        for x in (sw, sh):
            x.set_activates_default(True)
        g.attach(sw, 1, 0, 1, 1)
        g.attach(Gtk.Label(label=":"), 2, 0, 1, 1)
        g.attach(sh, 3, 0, 1, 1)
        size = Gtk.Label(xalign=0)
        size.get_style_context().add_class("reel-hint")
        g.attach(size, 0, 1, 4, 1)

        def show(*_a):
            try:
                w, h = model.shape_size(sw.get_value(), sh.get_value())
                size.set_text("The frame will be %d × %d pixels." % (w, h))
                d.set_response_sensitive(Gtk.ResponseType.OK, True)
            except model.EditError as e:
                size.set_text(str(e))
                d.set_response_sensitive(Gtk.ResponseType.OK, False)
        sw.connect("value-changed", show)
        sh.connect("value-changed", show)
        show()
        d.get_content_area().add(g)
        self.shape_dialog = (d, sw, sh)
        d.show_all()
        ok = d.run() == Gtk.ResponseType.OK
        out = "%g:%g" % (sw.get_value(), sh.get_value())
        d.destroy()
        self.shape_dialog = None
        return out if ok else None

    # ------------------------------------------------------------ picture in picture (R10-02)
    def picture_clips(self):
        """The selected clips that have a picture on a picture track (not their split-off sound)."""
        return [c for c in self.timeline.selected_clips() if c["kind"] == "media"
                and self.project.find(c["id"])[0] in model.PICTURE_TRACKS]

    def _each_picture(self, label, fn):
        sel = self.picture_clips()
        if not sel:
            self.notice("Select a picture or video clip on the timeline first.")
            return None
        with self.project.batch(label):
            for c in sel:
                self.edit(lambda p, c=c: fn(p, c))
        return sel

    def cmd_inset(self, where):
        """Inset (picture in picture): "x:y" puts the selected clips in that place, "off" makes
        them fill the frame again."""
        if where == "off":
            return self._each_picture("Full Frame", lambda p, c: p.set(c["id"], label="Full Frame", inset=None))
        x, _, y = where.partition(":")
        x, y = max(0.0, min(1.0, float(x))), max(0.0, min(1.0, float(y)))
        return self._each_picture("Inset", lambda p, c: p.set(
            c["id"], label="Inset", inset=dict(model.inset_of(c) or model.DEFAULT_INSET, x=x, y=y)))

    def cmd_inset_size(self, v):
        v = max(0.05, min(1.0, float(v)))
        return self._each_picture("Inset Size", lambda p, c: p.set(
            c["id"], label="Inset Size", inset=dict(model.inset_of(c) or model.DEFAULT_INSET, size=v)))

    def cmd_inset_border(self, n):
        n = max(0, min(3, int(n)))
        return self._each_picture("Inset Border", lambda p, c: p.set(
            c["id"], label="Inset Border", inset=dict(model.inset_of(c) or model.DEFAULT_INSET, border=n)))

    def cmd_swap_inset(self):
        """Swap (Ctrl+R): the selected inset and the picture under it change places; with nothing
        selected that can swap, the inset at the playhead does."""
        p = self.project
        sel = [c for c in self.picture_clips() if p.inset_partner(c["id"]) is not None]
        if not sel:
            t = self.playhead
            sel = [c for c in p.track("overlay") + p.track("video")
                   if c["kind"] == "media" and c["start"] - 1e-6 <= t < model.end_of(c) and p.inset_partner(c["id"])]
        if not sel:
            self.notice("Swap needs two pictures at the same time, one on the Video track and one on Overlay.")
            return None
        got = self.edit(lambda p: p.swap_inset(sel[0]["id"]))
        if got:
            self.timeline.select([got[0]["id"], got[1]["id"]])
            self.notice("“%s” is the full picture now, and “%s” the inset." % (got[0]["name"], got[1]["name"]))
        return got

    def cmd_hide_picture(self):
        sel = self.picture_clips()
        if not sel:
            self.notice("Select a picture or video clip on the timeline first.")
            return None
        on = not all(c.get("hidden") for c in sel)
        with self.project.batch("Hide Picture" if on else "Show Picture"):
            for c in sel:
                self.edit(lambda p, c=c: p.set(c["id"], label="Hide Picture", hidden=on))
        self._update_states()
        self.notice(("%s hidden: the film shows what is under it." if on else "%s showing again.")
                    % ("“%s”" % sel[0]["name"] if len(sel) == 1 else "%d pictures" % len(sel)))
        return on

    def cmd_framing(self, how):
        how = "fill" if how == "fill" else "fit"
        return self._each_picture("Fit or Fill", lambda p, c: p.set(c["id"], label="Fit or Fill", framing=how))

    def cmd_fps(self, f):
        self.edit(lambda p: p.set_size(p.width, p.height, int(f)))

    # ------------------------------------------------------------ menus, search, keys
    def context_menu(self, ev):
        menu = Gtk.Menu()
        sel = self.timeline.selected_clips()
        items = [("Split at Playhead", "split"), None, ("Cut", "cut"), ("Copy", "copy"), ("Paste", "paste"),
                 ("Delete", "delete"), ("Ripple Delete", "ripple-delete"), None, ("Clip Settings", "clip-properties")]
        if any(self.project.find(c["id"])[0] == "music" for c in sel):
            items.append(("Music Bed", "music-bed"))
        if any(c["kind"] == "media" for c in sel):
            items.append(("Mute / Unmute", "mute"))
        for it in items:
            if it is None:
                menu.append(Gtk.SeparatorMenuItem())
                continue
            mi = Gtk.MenuItem(label=it[0])
            mi.set_sensitive(it[1] == "paste" or bool(sel) or it[1] == "split")
            mi.connect("activate", lambda _m, c=it[1]: self.run(c))
            menu.append(mi)
        menu.show_all()
        menu.attach_to_widget(self.timeline.area, None)
        menu.popup_at_pointer(ev)
        self._context_menu = menu
        return menu

    def on_search(self, entry):
        q = entry.get_text().strip().lower()
        if not q:
            return
        for c in self.ribbon.all_controls():
            if q in (c.label_text or "").lower():
                entry.set_text("")
                c.press()
                return
        self.notice("Nothing found for “%s”." % entry.get_text())

    def on_key_release(self, w, ev):
        name = (Gdk.keyval_name(ev.keyval) or "").lower()
        if name in ("alt_l", "alt_r") and self._alt_alone and not self.keytips.active and not self.backstage_open():
            self._alt_alone = False
            self.keytips.start()
            return True
        return False

    def on_key(self, w, ev):
        kv = ev.keyval
        state = ev.state & Gtk.accelerator_get_default_mod_mask()
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        alt = bool(state & Gdk.ModifierType.MOD1_MASK)
        low = (Gdk.keyval_name(kv) or "").lower()
        self._alt_alone = low in ("alt_l", "alt_r")
        if self.keytips.active:
            return self.keytips.key(ev)
        if self.backstage_open():
            if kv == Gdk.KEY_Escape:
                self.backstage.close()
                return True
            return False
        focus = self.get_focus()
        typing = isinstance(focus, (Gtk.Entry, Gtk.TextView, Gtk.SpinButton))
        if kv == Gdk.KEY_F10 and not shift:
            self.keytips.start()
            return True
        if alt and low == "q":
            self.search.grab_focus()
            return True
        if alt and not ctrl and kv < 0x10000 and chr(kv).isalnum() and not typing:
            if self.keytips.start_with(chr(Gdk.keyval_to_upper(kv)).upper()):
                return True
        if kv == Gdk.KEY_F11 or (alt and kv in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)):
            self.full_screen()
            return True
        if kv == Gdk.KEY_F12:
            self.run("save-as")
            return True
        if ctrl and not alt:
            cmds = {"n": "new", "o": "open", "s": "save", "w": "close", "z": "undo", "y": "redo", "e": "export",
                    "i": "import-media", "x": "cut", "c": "copy", "v": "paste", "a": "select-all", "equal": "zoom-in",
                    "plus": "zoom-in", "kp_add": "zoom-in", "minus": "zoom-out", "kp_subtract": "zoom-out", "0": "zoom-fit",
                    "t": "insert-title", "b": "split", "g": "group", "j": "go-to-time",
                    "l": "linked-selection", "r": "swap-inset"}
            if shift:
                cmds = {"s": "save-as", "z": "redo", "g": "ungroup"}
            if low in cmds:
                if typing and low in ("z", "y", "x", "c", "v", "a"):
                    return False
                self.run(cmds[low])
                return True
            return False
        if typing:
            return False
        if focus is not None and focus is not self.timeline.area and focus.is_ancestor(self.clipset) and \
                low in ("left", "right", "up", "down", "home", "end", "page_up", "page_down", "delete", "backspace",
                        "space", "return", "kp_enter", "kp_left", "kp_right"):
            # a slider, a list or a tick box in Clip Settings has the keyboard: these keys are
            # its own. Delete used to remove the clip being adjusted (R9-24).
            return False
        if low == "space":
            self.toggle_play()
            return True
        if low in ("j", "k", "l") and not alt:
            self.shuttle_key(low)
            return True
        if low == "left":
            self.step(-self.project.fps if shift else -1)
            return True
        if low == "right":
            self.step(self.project.fps if shift else 1)
            return True
        if low == "home":
            self.run("go-start")
            return True
        if low == "end":
            self.run("go-end")
            return True
        if low == "s" and not alt:
            self.run("split")
            return True
        if low == "m" and not alt:                       # markers (R4-05)
            self.run("marker-rename" if shift else "marker-add")
            return True
        if low in ("comma", "period") and not alt:
            self.run("marker-prev" if low == "comma" else "marker-next")
            return True
        if low in ("delete", "backspace"):
            self.run("ripple-delete" if shift else "delete")
            return True
        if low == "escape":
            if self.full is not None:
                self.full.leave()
            else:
                self.timeline.select([])
            return True
        return False

    # ------------------------------------------------------------ closing
    def _remember_geometry(self, *_):
        st = self.get_window().get_state() if self.get_window() else 0
        maxed = bool(st & Gdk.WindowState.MAXIMIZED)
        geo = self.app.settings.setdefault("window", {})
        geo["max"] = maxed
        if not maxed:
            w, h = self.get_size()
            geo["w"], geo["h"] = w, h
        return False

    def on_delete(self, w, ev):
        """True keeps the window open."""
        if self.recorder is not None:
            self.recorder.stop()
        if self.exports:
            d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                  buttons=Gtk.ButtonsType.NONE, text="A video is still being exported.")
            d.format_secondary_text("Closing stops the export.")
            d.add_button("Keep Exporting", Gtk.ResponseType.CANCEL)
            d.add_button("Stop and Close", Gtk.ResponseType.OK)
            self.close_dialog = d
            r = d.run()
            d.destroy()
            self.close_dialog = None
            if r != Gtk.ResponseType.OK:
                return True
            self.cancel_exports()
        if self.project.dirty and (self.project.undo_stack or self.path or getattr(self.project, "recovered", False)):
            d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                  buttons=Gtk.ButtonsType.NONE, text="Save changes to “%s”?" % self.doc_name())
            d.set_title(APP_NAME)
            d.add_button("Don't Save", Gtk.ResponseType.NO)
            d.add_button("Cancel", Gtk.ResponseType.CANCEL)
            d.add_button("Save", Gtk.ResponseType.YES)
            d.set_default_response(Gtk.ResponseType.YES)
            self.close_dialog = d
            r = d.run()
            d.destroy()
            self.close_dialog = None
            if r == Gtk.ResponseType.YES:
                if not self.save():
                    return True
            elif r != Gtk.ResponseType.NO:
                return True
        self.pause()
        if self.full is not None:
            self.full.leave()
        if self.preview is not None:
            # and no longer the window's: a timer or a finished background job that arrives after
            # this must find nothing to rebuild (on GStreamer 1.24 touching a closed pipeline aborts)
            self.preview.close()
            self.preview = None
        if self._refresh_id is not None:
            GLib.source_remove(self._refresh_id)
            self._refresh_id = None
        if self._seek_id is not None:
            GLib.source_remove(self._seek_id)
            self._seek_id = None
        from . import recovery
        recovery.clear(self.recovery_id)
        if getattr(self, "_recovery_timer", None):
            GLib.source_remove(self._recovery_timer)
            self._recovery_timer = None
        self.app.window_closed(self)
        return False


class FullPreview(Gtk.Window):
    """Full-screen preview (R3-02): the picture alone; Esc, F11 or a double-click goes back."""
    def __init__(self, win):
        Gtk.Window.__init__(self)
        self.win = win
        self.set_title("%s - Full Screen" % APP_NAME)
        self.get_style_context().add_class("reel-preview")
        self.set_transient_for(win)
        frame = Gtk.AspectFrame(ratio=win.project.width / float(win.project.height), obey_child=False)
        frame.set_shadow_type(Gtk.ShadowType.NONE)
        frame.get_style_context().add_class("reel-preview")
        self.frame = frame
        ev = Gtk.EventBox()
        ev.get_style_context().add_class("reel-preview")
        ev.add(frame)
        ev.connect("button-press-event", lambda w, e: (self.leave() if e.type == Gdk.EventType._2BUTTON_PRESS else None, False)[1])
        self.add(ev)
        win._detach_preview_widget()
        frame.add(win.preview_widget)
        self.connect("key-press-event", self._key)
        self.connect("delete-event", lambda *_: (self.leave(), True)[1])
        self.show_all()
        self.fullscreen()

    def on_key(self, w, ev):
        return self._key(w, ev)

    def _key(self, w, ev):
        if ev.keyval in (Gdk.KEY_Escape, Gdk.KEY_F11):
            self.leave()
            return True
        return self.win.on_key(w, ev)

    def leave(self):
        win = self.win
        if win.full is not self:
            return
        win.full = None
        win._detach_preview_widget()
        win.preview_holder.add(win.preview_widget)
        win.preview_widget.show()
        self.destroy()
        win.present()


class RecordBar(Gtk.Window):
    """While recording: the time so far and Stop."""
    def __init__(self, win, rec):
        Gtk.Window.__init__(self, title="Recording - %s" % APP_NAME)
        self.win = win
        self.rec = rec
        self.set_transient_for(win)
        self.set_keep_above(True)
        self.set_resizable(False)
        box = Gtk.Box(spacing=10, margin=10)
        box.pack_start(icons.image("reel-record", 16), False, False, 0)
        self.label = Gtk.Label(label="Starting…")
        self.label.set_width_chars(16)
        box.pack_start(self.label, False, False, 0)
        stop = Gtk.Button(label="Stop")
        stop.get_style_context().add_class("suggested-action")
        stop.connect("clicked", lambda *_: self.stop())
        self.stop_button = stop
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.cancel())
        box.pack_start(stop, False, False, 0)
        box.pack_start(cancel, False, False, 0)
        # the live camera (R10-03), shown once the recording has made it
        self.outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.outer.pack_start(box, False, False, 0)
        self.view = None
        rec.on_view = self.show_view
        self.add(self.outer)
        self.connect("delete-event", lambda *_: (self.stop(), True)[1])
        self._timer = GLib.timeout_add(250, self._tick)
        self.show_all()

    def _tick(self):
        if self.rec.started is not None:
            self.label.set_text("Recording %s" % model.fmt_time(self.rec.elapsed()))
        return True

    def show_view(self, w):
        """The live camera, under the time and the buttons."""
        if self.view is not None or w.get_parent() is not None:
            return
        self.view = w
        w.set_size_request(320, 180)
        self.outer.pack_start(w, True, True, 0)
        w.show()

    def stop(self):
        self.label.set_text("Finishing…")
        self.stop_button.set_sensitive(False)
        self.rec.stop()

    def cancel(self):
        self.rec.cancel()
        self.win.recorder = None
        self.win.record_bar = None
        self.destroy()

    def destroy(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = None
        Gtk.Window.destroy(self)
