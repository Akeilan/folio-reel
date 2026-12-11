"""Recording straight into the project (R3-07): the screen, one window, the camera, or a
voice-over from the microphone; or the screen (or a window) and the camera at once (R10-03).

X11: the screen and windows through ximagesrc. Wayland: the desktop's screen-cast portal asks
which screen or window to share, and PipeWire delivers it. Windows: Direct3D 11 screen capture,
Media Foundation cameras. Sound: the default microphone (BPSS_VIDEO_AUDIOSRC overrides the source
element, for tests)."""
import ctypes
import datetime
import os
import sys

from gi.repository import Gio, GLib, Gst

from . import engine

SECOND = Gst.SECOND


def out_dir():
    d = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_VIDEOS) or os.path.expanduser("~/Videos")
    d = os.path.join(d, "Recordings")      # recordings made before 0.19 stay where they were
    os.makedirs(d, exist_ok=True)
    return d


def new_path(kind, ext):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H.%M.%S")
    return os.path.join(out_dir(), "%s %s.%s" % (kind, stamp, ext))


WINDOWS = sys.platform == "win32"


def is_wayland():
    return not WINDOWS and bool(os.environ.get("WAYLAND_DISPLAY")) and not os.environ.get("BPSS_VIDEO_FORCE_X11")


def audio_source():
    if os.environ.get("BPSS_VIDEO_AUDIOSRC"):
        return os.environ["BPSS_VIDEO_AUDIOSRC"]
    if WINDOWS:
        return "wasapisrc" if Gst.ElementFactory.find("wasapisrc") else "autoaudiosrc"
    return "pulsesrc" if Gst.ElementFactory.find("pulsesrc") else "autoaudiosrc"


def cameras():
    """[(name, device path)] of the video capture devices."""
    out = []
    mon = Gst.DeviceMonitor()
    mon.add_filter("Video/Source", None)
    mon.start()
    for dev in mon.get_devices():
        props = dev.get_properties()
        path = props.get_string("device.path") if props else None
        if path or not out:
            out.append((dev.get_display_name(), path))
    mon.stop()
    fake = os.environ.get("BPSS_VIDEO_FAKE_CAMERA")
    if fake:
        out.append(("Test Camera", "test"))
    return out


# ------------------------------------------------------------------ X11 screens (monitors)
def monitors():
    """[(label, (x, y, width, height))] of the screens (monitors) of an X11 desktop, left to right,
    in the device pixels ximagesrc reads. Empty on Wayland (the desktop asks) and on Windows.
    BPSS_VIDEO_FAKE_MONITORS ("WxH+X+Y,WxH+X+Y") stands in for them, for tests."""
    if WINDOWS or is_wayland():
        return []
    found = []          # (x, y, w, h, connector, main)
    fake = os.environ.get("BPSS_VIDEO_FAKE_MONITORS")
    if fake:
        for i, part in enumerate(p for p in fake.split(",") if p.strip()):
            size, x, y = part.strip().split("+")
            w, h = size.split("x")
            found.append((int(x), int(y), int(w), int(h), None, i == 0))
    else:
        try:
            import gi
            gi.require_version("Gdk", "3.0")
            from gi.repository import Gdk
            d = Gdk.Display.get_default()
            for i in range(d.get_n_monitors() if d else 0):
                m = d.get_monitor(i)
                g, s = m.get_geometry(), m.get_scale_factor() or 1
                found.append((g.x * s, g.y * s, g.width * s, g.height * s, m.get_model(), m.is_primary()))
        except Exception:   # noqa: BLE001
            return []
    found.sort(key=lambda m: (m[0], m[1]))
    out = []
    for n, (x, y, w, h, conn, main) in enumerate(found, 1):
        label = "Screen %d%s: %d × %d%s" % (n, " (%s)" % conn if conn else "", w, h,
                                            ", the main one" if main and len(found) > 1 else "")
        out.append((label, (x, y, w, h)))
    return out


# ------------------------------------------------------------------ X11 windows
def x11_windows():
    """[(xid, title)] of the top-level windows on an X11 display (on Windows: [(window handle,
    title)] of the visible windows)."""
    if WINDOWS:
        return _windows_windows()
    try:
        x = ctypes.cdll.LoadLibrary("libX11.so.6")
    except OSError:
        return []
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    dpy = x.XOpenDisplay(None)
    if not dpy:
        return []
    x.XDefaultRootWindow.restype = ctypes.c_ulong
    x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x.XInternAtom.restype = ctypes.c_ulong
    x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x.XGetWindowProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long,
                                     ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p)]
    x.XFree.argtypes = [ctypes.c_void_p]
    x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    root = x.XDefaultRootWindow(dpy)

    def prop(win, name, kind):
        atom = x.XInternAtom(dpy, name.encode(), 1)
        if not atom:
            return None
        t, fmt, n, left, data = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        if x.XGetWindowProperty(dpy, win, atom, 0, 65536, 0, 0, ctypes.byref(t), ctypes.byref(fmt), ctypes.byref(n),
                                ctypes.byref(left), ctypes.byref(data)) != 0 or not data.value:
            return None
        try:
            if kind == "windows" and fmt.value == 32:
                return list((ctypes.c_ulong * n.value).from_address(data.value))
            if kind == "text":
                return ctypes.string_at(data.value, n.value * (fmt.value // 8)).decode("utf-8", "replace")
        finally:
            x.XFree(data)
        return None

    wins = prop(root, "_NET_CLIENT_LIST", "windows")
    if wins is None:
        # no window manager (or an old one): the root window's mapped children
        x.XQueryTree.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                                 ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p),
                                 ctypes.POINTER(ctypes.c_uint)]
        r, p, kids, n = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p(), ctypes.c_uint()
        wins = []
        if x.XQueryTree(dpy, root, ctypes.byref(r), ctypes.byref(p), ctypes.byref(kids), ctypes.byref(n)) and kids.value:
            wins = list((ctypes.c_ulong * n.value).from_address(kids.value))
            x.XFree(kids)
    out = []
    for w in wins:
        title = prop(w, "_NET_WM_NAME", "text") or prop(w, "WM_NAME", "text")
        size = window_size(w) if title else None
        if title and size and size[0] >= 80 and size[1] >= 60:     # not hidden helper windows
            out.append((int(w), title))
    x.XCloseDisplay(dpy)
    return out


def _windows_windows():
    from ctypes import wintypes
    u = ctypes.windll.user32
    out = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(h, _l):
        if u.IsWindowVisible(h) and not u.GetWindow(h, 4):           # GW_OWNER: not a tool window
            n = u.GetWindowTextLengthW(h)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(h, buf, n + 1)
                size = window_size(h)
                if size and size[0] >= 80 and size[1] >= 60:
                    out.append((int(h), buf.value))
        return True
    u.EnumWindows(proto(each), 0)
    return out


def window_size(xid):
    if WINDOWS:
        from ctypes import wintypes
        r = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(int(xid), ctypes.byref(r)):
            return None
        w, h = r.right - r.left, r.bottom - r.top
        return (w, h) if w > 1 and h > 1 else None
    try:
        import gi
        gi.require_version("GdkX11", "3.0")
        from gi.repository import Gdk, GdkX11
        w = GdkX11.X11Window.foreign_new_for_display(Gdk.Display.get_default(), int(xid))
        if w is None:
            return None
        if not w.is_viewable() and w.get_state() & Gdk.WindowState.WITHDRAWN:
            return None
        g = w.get_geometry()
        return (g[2], g[3]) if g[2] > 1 and g[3] > 1 else None
    except Exception:       # noqa: BLE001
        return None


# ------------------------------------------------------------------ Wayland: the screen-cast portal
class Portal:
    """org.freedesktop.portal.ScreenCast: ask the desktop for a screen or window, get a PipeWire
    stream. done(fd, node) or failed(message)."""
    def __init__(self, window_only, done, failed):
        self.done, self.failed = done, failed
        self.window_only = window_only
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.proxy = Gio.DBusProxy.new_sync(self.bus, Gio.DBusProxyFlags.NONE, None, "org.freedesktop.portal.Desktop",
                                            "/org/freedesktop/portal/desktop", "org.freedesktop.portal.ScreenCast", None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.n = 0
        self.session = None

    def _request(self, method, args, then):
        self.n += 1
        token = "bpss_video_%d" % self.n
        path = "/org/freedesktop/portal/desktop/request/%s/%s" % (self.sender, token)
        sub = [None]

        def response(conn, sender, obj, iface, signal, params):
            self.bus.signal_unsubscribe(sub[0])
            code, results = params.unpack()
            if code != 0:
                self.failed("Recording was cancelled." if code == 1 else "The desktop wouldn't share the screen.")
                return
            then(results)
        sub[0] = self.bus.signal_subscribe("org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request",
                                           "Response", path, None, Gio.DBusSignalFlags.NO_MATCH_RULE, response)
        args = list(args)
        args[-1]["handle_token"] = GLib.Variant("s", token)
        self.proxy.call_sync(method, GLib.Variant(self._sig(method), tuple(args)), Gio.DBusCallFlags.NONE, -1, None)

    @staticmethod
    def _sig(method):
        return {"CreateSession": "(a{sv})", "SelectSources": "(oa{sv})", "Start": "(osa{sv})"}[method]

    def start(self):
        try:
            self._request("CreateSession", [{"session_handle_token": GLib.Variant("s", "bpss_video")}], self._created)
        except GLib.Error as e:
            self.failed("Screen recording isn't available on this desktop (%s)." % e.message)

    def _created(self, results):
        self.session = results["session_handle"]
        self._request("SelectSources", [self.session, {"types": GLib.Variant("u", 2 if self.window_only else 1),
                                                      "cursor_mode": GLib.Variant("u", 2),
                                                      "multiple": GLib.Variant("b", False)}], self._selected)

    def _selected(self, results):
        self._request("Start", [self.session, "", {}], self._started)

    def _started(self, results):
        streams = results.get("streams") or []
        if not streams:
            self.failed("Nothing was chosen to record.")
            return
        node = streams[0][0]
        ret, out_fds = self.proxy.call_with_unix_fd_list_sync(
            "OpenPipeWireRemote", GLib.Variant("(oa{sv})", (self.session, {})), Gio.DBusCallFlags.NONE, -1, None, None)
        fd = out_fds.get(ret.unpack()[0])
        self.done(fd, node)


# ------------------------------------------------------------------ the recorder
KINDS = ("screen", "window", "camera", "voice", "screen+camera", "window+camera")
NAMES = {"screen": "Screen Recording", "window": "Window Recording", "camera": "Camera Recording",
         "voice": "Voice-over"}


def camera_source(device):
    """The element description that reads a camera (device "test": a moving test picture)."""
    if device == "test":
        return "videotestsrc is-live=true pattern=ball"
    if WINDOWS:
        return "mfvideosrc device-path=\"%s\"" % device.replace("\\", "\\\\") if device else "mfvideosrc"
    return "v4l2src device=\"%s\"" % device if device else "v4l2src"


def screen_source(kind, xid=None, area=None):
    """The element description that reads the whole screen, one of its screens (area = x, y,
    width, height, on X11) or one window (X11 and Windows; on Wayland the portal hands over a
    PipeWire stream instead)."""
    if WINDOWS:
        src = "d3d11screencapturesrc show-cursor=true"
        size = None
        if kind == "window":
            src += " window-handle=%d" % int(xid)
            size = window_size(xid)
        # the frames back in ordinary memory; H.264 wants even sizes, and a window can be any size
        src += " ! d3d11download ! videoconvert ! videoscale"
        if size:
            src += " ! video/x-raw,width=%d,height=%d" % (size[0] // 2 * 2, size[1] // 2 * 2)
        return src
    if kind == "screen" and area:
        # one monitor: ximagesrc's corners are inclusive; H.264 wants even sizes
        x, y, w, h = (int(v) for v in area)
        return ("ximagesrc use-damage=false show-pointer=true startx=%d starty=%d endx=%d endy=%d"
                % (x, y, x + w // 2 * 2 - 1, y + h // 2 * 2 - 1))
    if kind == "screen":
        return "ximagesrc use-damage=false show-pointer=true"
    src = "ximagesrc use-damage=false show-pointer=true xid=%d" % int(xid)
    size = window_size(xid)
    if size:
        # H.264 wants even sizes; a window can be any size
        src += " ! videoconvert ! videoscale ! video/x-raw,width=%d,height=%d" % (size[0] // 2 * 2, size[1] // 2 * 2)
    return src


class Recorder:
    """kind: 'screen', 'window', 'camera', 'voice', or 'screen+camera' / 'window+camera' (R10-03:
    both at once, in one pipeline, so the two files keep step). on_state(state, info): 'recording',
    ('done', path) — for screen and camera ('done', (screen file, camera file, how many seconds
    after the screen's first frame the camera's came)) — or ('error', message).
    view=True: the camera is also shown live, in self.view (a widget) once recording starts.
    area: just one of the screens (from monitors()), not all of them."""
    def __init__(self, kind, on_state, xid=None, device=None, sound=True, view=False, area=None):
        engine.init()
        self.kind = kind
        self.on_state = on_state
        self.xid = xid
        self.area = area            # one screen of several: (x, y, width, height), X11
        self.device = device
        self.sound = sound
        self.both = "+" in kind
        self.screen_kind = kind.split("+")[0]
        self.path = new_path(NAMES[self.screen_kind], "wav" if kind == "voice" else "mp4")
        self.camera_path = new_path("Camera Recording", "mp4") if self.both else None
        if self.camera_path == self.path:
            self.camera_path = self.path[:-4] + " (camera).mp4"
        self.want_view = view and (self.both or kind == "camera")
        self.view = None
        self.on_view = None         # called with the live view's widget before recording starts
        self.first = {}             # the first frame's time on each picture branch
        self.pipeline = None
        self.started = None
        self._stopping = False

    def start(self):
        if self.screen_kind in ("screen", "window") and is_wayland():
            Portal(self.screen_kind == "window", self._from_portal, lambda msg: self.on_state("error", msg)).start()
            return
        if self.screen_kind in ("screen", "window"):
            src = screen_source(self.screen_kind, self.xid, self.area)
        elif self.kind == "camera":
            src = camera_source(self.device)
        else:
            src = None
        self._launch(src)

    def _from_portal(self, fd, node):
        self._launch("pipewiresrc fd=%d path=%d do-timestamp=true keepalive-time=1000 always-copy=true" % (fd, node))

    @staticmethod
    def _loc(path):
        return path.replace("\\", "\\\\").replace('"', '\\"')

    def _branch(self, src, name, path, mux, view=False):
        """One picture branch: source, a mark for its first frame, H.264 into its own MP4."""
        enc = ("videoconvert ! videorate ! video/x-raw,framerate=30/1 "
               "! x264enc speed-preset=ultrafast tune=zerolatency key-int-max=60 ! h264parse ! queue "
               "! mp4mux name=%s ! filesink location=\"%s\"" % (mux, self._loc(path)))
        if view:
            return ("%s ! queue ! identity name=first_%s ! tee name=tee_%s "
                    "tee_%s. ! queue ! %s "
                    "tee_%s. ! queue leaky=downstream max-size-buffers=2 ! videoconvert ! videoscale "
                    "! video/x-raw,width=320 ! gtksink name=view sync=false" % (src, name, name, name, enc, name))
        return "%s ! queue ! identity name=first_%s ! %s" % (src, name, enc)

    def _launch(self, vsrc):
        if self.kind == "voice":
            desc = ("%s ! queue ! audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2 "
                    "! wavenc ! filesink location=\"%s\"" % (audio_source(), self._loc(self.path)))
        else:
            aac = "avenc_aac" if Gst.ElementFactory.find("avenc_aac") else "voaacenc"
            view = self.want_view and Gst.ElementFactory.find("gtksink") is not None
            desc = self._branch(vsrc, "main", self.path, "mux", view=view and self.kind == "camera")
            if self.both:
                desc += " " + self._branch(camera_source(self.device), "camera", self.camera_path, "cmux", view=view)
            if self.sound:
                # the microphone goes with the main picture (the screen, when there are two)
                desc += (" %s ! queue ! audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2 ! %s ! queue ! mux."
                         % (audio_source(), aac))
        try:
            self.pipeline = Gst.parse_launch(desc)
        except GLib.Error as e:
            self.on_state("error", "Can't record: %s" % e.message)
            return
        for name in ("main", "camera"):
            mark = self.pipeline.get_by_name("first_" + name)
            if mark is not None:
                mark.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self._first_frame, name)
        sink = self.pipeline.get_by_name("view")
        if sink is not None:
            self.view = sink.props.widget
            # placed before the pipeline starts: a picture widget with no window to be in when it
            # does gets a window of its own from gtksink
            if self.on_view is not None:
                self.on_view(self.view)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._message)
        if self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            self._fail("Recording couldn't start." if not self.both else
                       "Recording couldn't start: check that the camera isn't in use by another program.")
            return
        self.started = GLib.get_monotonic_time()
        self.on_state("recording", None)

    def _first_frame(self, pad, info, name):
        """The running time of a branch's first frame: what lines the two recordings up."""
        buf = info.get_buffer()
        if name not in self.first and buf is not None and buf.pts != Gst.CLOCK_TIME_NONE:
            self.first[name] = buf.pts          # live sources stamp frames with the running time
        return Gst.PadProbeReturn.REMOVE if name in self.first else Gst.PadProbeReturn.OK

    def camera_offset(self):
        """How many seconds after the screen's first frame the camera's first frame came."""
        if "main" in self.first and "camera" in self.first:
            return (self.first["camera"] - self.first["main"]) / float(SECOND)
        return 0.0

    def elapsed(self):
        return 0.0 if self.started is None else (GLib.get_monotonic_time() - self.started) / 1e6

    def stop(self):
        """Finish the files properly (the muxer writes its index on end-of-stream)."""
        if self.pipeline is None or self._stopping:
            return
        self._stopping = True
        self.pipeline.send_event(Gst.Event.new_eos())
        GLib.timeout_add_seconds(8, self._force_end)

    def _remove_files(self):
        for p in (self.path, self.camera_path):
            if p:
                try:
                    os.remove(p)
                except OSError:
                    pass

    def cancel(self):
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None
        self._remove_files()

    def _force_end(self):
        if self.pipeline is not None:
            self._finish()
        return False

    def _fail(self, msg):
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None
        self._remove_files()
        self.on_state("error", msg)

    def _finish(self):
        self.pipeline.set_state(Gst.State.NULL)
        self.pipeline = None
        if self.both:
            self.on_state("done", (self.path, self.camera_path, self.camera_offset()))
        else:
            self.on_state("done", self.path)

    def _message(self, bus, msg):
        if self.pipeline is None:
            return
        if msg.type == Gst.MessageType.EOS:
            self._finish()
        elif msg.type == Gst.MessageType.ERROR:
            err, _dbg = msg.parse_error()
            self._fail("Recording stopped: %s" % err.message)
