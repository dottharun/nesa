"""Global hotkey: XGrabKey on the root window. No deps, just ctypes + libX11.

Uses its own X connection (not GDK's), watched by the GLib main loop:

    Hotkey("alt+n", cb) ── XOpenDisplay ── XGrabKey x4 (with/without NumLock, CapsLock)
                        └─ GLib.io_add_watch(fd) ─▶ KeyPress ─▶ cb(x_time)

A key that's held down fires once (detectable auto-repeat + a down flag).
If another client (say an i3 bindsym) already holds the combo, the grab fails with
BadAccess and Hotkey raises, so the caller can log it and carry on without one.
"""

import ctypes
import ctypes.util
from ctypes import (CFUNCTYPE, POINTER, Structure, Union, byref, c_char_p, c_int, c_long,
                    c_ubyte, c_uint, c_ulong, c_void_p)

from gi.repository import GLib

MODS = {"shift": 1 << 0, "ctrl": 1 << 2, "control": 1 << 2, "alt": 1 << 3, "mod1": 1 << 3,
        "super": 1 << 6, "mod4": 1 << 6}
LOCK_MASK = 1 << 1
KEY_PRESS, KEY_RELEASE = 2, 3
GRAB_MODE_ASYNC = 1
BAD_ACCESS = 10


class XKeyEvent(Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p),
                ("window", c_ulong), ("root", c_ulong), ("subwindow", c_ulong), ("time", c_ulong),
                ("x", c_int), ("y", c_int), ("x_root", c_int), ("y_root", c_int),
                ("state", c_uint), ("keycode", c_uint), ("same_screen", c_int)]


class XEvent(Union):
    _fields_ = [("type", c_int), ("xkey", XKeyEvent), ("pad", c_long * 24)]


class XErrorEvent(Structure):
    _fields_ = [("type", c_int), ("display", c_void_p), ("resourceid", c_ulong), ("serial", c_ulong),
                ("error_code", c_ubyte), ("request_code", c_ubyte), ("minor_code", c_ubyte)]


class XModifierKeymap(Structure):
    _fields_ = [("max_keypermod", c_int), ("modifiermap", POINTER(c_ubyte))]


ErrorHandler = CFUNCTYPE(c_int, c_void_p, POINTER(XErrorEvent))


def _lib():
    x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    sig = {
        "XOpenDisplay": (c_void_p, [c_char_p]),
        "XCloseDisplay": (c_int, [c_void_p]),
        "XDefaultRootWindow": (c_ulong, [c_void_p]),
        "XConnectionNumber": (c_int, [c_void_p]),
        "XStringToKeysym": (c_ulong, [c_char_p]),
        "XKeysymToKeycode": (c_ubyte, [c_void_p, c_ulong]),
        "XGetModifierMapping": (POINTER(XModifierKeymap), [c_void_p]),
        "XFreeModifiermap": (c_int, [POINTER(XModifierKeymap)]),
        "XGetInputFocus": (c_int, [c_void_p, POINTER(c_ulong), POINTER(c_int)]),
        "XGrabKey": (c_int, [c_void_p, c_int, c_uint, c_ulong, c_int, c_int, c_int]),
        "XUngrabKey": (c_int, [c_void_p, c_int, c_uint, c_ulong]),
        "XkbSetDetectableAutoRepeat": (c_int, [c_void_p, c_int, POINTER(c_int)]),
        "XSetErrorHandler": (c_void_p, [c_void_p]),
        "XSync": (c_int, [c_void_p, c_int]),
        "XPending": (c_int, [c_void_p]),
        "XNextEvent": (c_int, [c_void_p, POINTER(XEvent)]),
    }
    for name, (res, args) in sig.items():
        f = getattr(x, name)
        f.restype, f.argtypes = res, args
    return x


def parse(spec):
    """"alt+n" -> (modifier mask, keysym name). Key names are X keysyms: n, space, Home, F1."""
    *mods, key = [p.strip() for p in spec.split("+")]
    try:
        mask = sum({MODS[m.lower()] for m in mods})
    except KeyError as e:
        raise ValueError(f"unknown modifier {e} in {spec!r}, use {'/'.join(MODS)}") from None
    if not key:
        raise ValueError(f"no key in {spec!r}")
    return mask, key


class Hotkey:
    def __init__(self, spec, callback):
        self.spec, self.callback = spec, callback
        self.mask, key = parse(spec)
        self.x = x = _lib()
        self.dpy = x.XOpenDisplay(None)
        if not self.dpy:
            raise OSError("can't open X display")
        self.root = x.XDefaultRootWindow(self.dpy)
        sym = x.XStringToKeysym(key.encode())  # 0 = unknown name; it'd still map to some empty keycode
        self.keycode = x.XKeysymToKeycode(self.dpy, sym) if sym else 0
        if not self.keycode:
            x.XCloseDisplay(self.dpy)
            raise ValueError(f"no key {key!r} on this keyboard (X keysym names: n, space, Home, F1)")
        num = self._numlock_mask()
        self.variants = {self.mask | extra for extra in (0, LOCK_MASK, num, LOCK_MASK | num)}
        self.down = False
        x.XkbSetDetectableAutoRepeat(self.dpy, 1, None)  # held key: no fake releases between repeats
        self._grab()
        self.watch = GLib.io_add_watch(x.XConnectionNumber(self.dpy), GLib.PRIORITY_DEFAULT,
                                       GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                                       self._on_readable)
        self._drain()  # events XSync may have queued already won't wake the fd

    def _numlock_mask(self):
        x = self.x
        nl = x.XKeysymToKeycode(self.dpy, x.XStringToKeysym(b"Num_Lock"))
        km = x.XGetModifierMapping(self.dpy)
        try:
            k = km.contents.max_keypermod
            for i in range(8):
                if nl and any(km.contents.modifiermap[i * k + j] == nl for j in range(k)):
                    return 1 << i
            return 0
        finally:
            x.XFreeModifiermap(km)

    def _grab(self):
        """Grab every lock variant. BadAccess arrives async, so trap it around one XSync.

        XSetErrorHandler is process-wide (GDK has one too): swap ours in, sync, put GDK's back.
        Nothing else talks to X in between, since this runs before Gtk.main or inside one callback.
        """
        x, failed = self.x, []

        def on_error(dpy, err):
            if dpy == self.dpy:
                failed.append(err.contents.error_code)
            return 0

        handler = ErrorHandler(on_error)
        prev = x.XSetErrorHandler(ctypes.cast(handler, c_void_p))
        try:
            for mods in self.variants:
                x.XGrabKey(self.dpy, self.keycode, mods, self.root, 0, GRAB_MODE_ASYNC, GRAB_MODE_ASYNC)
            x.XSync(self.dpy, 0)
        finally:
            x.XSetErrorHandler(prev)
        if failed:
            self.close()
            why = "already bound by another client (i3 bindsym?)" if BAD_ACCESS in failed else f"X error {failed[0]}"
            raise OSError(f"{self.spec}: {why}")

    def focused_xid(self):
        """The X window holding keyboard focus. Asks the server, because while the grab is
        active (key still down) GTK has had FocusOut/NotifyGrab and reports itself unfocused."""
        win, revert = c_ulong(), c_int()
        self.x.XGetInputFocus(self.dpy, byref(win), byref(revert))
        return win.value

    def _on_readable(self, _fd, cond):
        if cond & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
            self.watch = None
            return False
        self._drain()
        return True

    def _drain(self):
        ev = XEvent()
        while self.dpy and self.x.XPending(self.dpy):
            self.x.XNextEvent(self.dpy, byref(ev))
            if ev.type == KEY_RELEASE:
                self.down = False
            elif ev.type == KEY_PRESS and not self.down:
                self.down = True
                self.callback(ev.xkey.time)

    def close(self):
        if getattr(self, "watch", None):
            GLib.source_remove(self.watch)
            self.watch = None
        if self.dpy:
            for mods in getattr(self, "variants", ()):
                self.x.XUngrabKey(self.dpy, self.keycode, mods, self.root)
            self.x.XCloseDisplay(self.dpy)
            self.dpy = None
