#!/usr/bin/env python3
"""nesa: floating pi assistant for X11 (i3 + picom).

bubble (draggable, always visible) --click--> chat card --JSONL--> backend/agent.mjs (pi SDK)
"""

import json
import math
import os
import signal
import sys
import warnings
from datetime import datetime

import cairo

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkX11", "3.0")
from gi.repository import Gdk, GdkX11, Gio, GLib, Gtk, Pango  # noqa: E402, F401 (GdkX11: Gdk.Window.get_xid)

from hotkey import Hotkey  # noqa: E402
from transcript import Transcript  # noqa: E402

# set_wmclass is deprecated but is the only way to set WM_CLASS, which i3 rules match on.
warnings.filterwarnings("ignore", category=DeprecationWarning, message=".*set_wmclass.*")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "backend", "agent.mjs")

# same default as backend/agent.mjs
CWD = os.path.abspath(os.environ.get("NESA_CWD") or os.path.expanduser("~/personal/nesa-works"))
PASTES = os.path.join(CWD, "pastes")  # images pasted into the input

BUBBLE = 56          # px, bubble diameter
DRAG_SLOP = 4        # px of motion before a press becomes a drag
CHAT_W, CHAT_H = 412, 552   # includes GRIP margin on each side
CHAT_MIN_W, CHAT_MIN_H = 300, 260
GAP = 10             # px between bubble and chat card
GRIP = 6             # px transparent margin around the card that resizes the chat
EDGE = 10            # px from the window edge that counts as an edge (grip + a bit of card)
FONT_PT, FONT_MIN, FONT_MAX = 10.5, 7.0, 24.0
CAPTURE_MAX_MS = 3000  # nesa never stays invisible longer than this, even if the backend dies mid-capture
HOTKEY = os.environ.get("NESA_HOTKEY", "alt+n")  # global show/hide; "" turns it off

CSS = b"""
window.nesa { background: transparent; }
.card {
  margin: 6px;
  background-color: rgb(24, 25, 32);  /* = transcript.BG */
  border-radius: 18px;
  border: 1px solid rgba(255, 255, 255, 0.07);
}
.header { padding: 12px 14px 8px 16px; }
.title { color: #f1f1f4; font-weight: 700; font-size: 13pt; }
.model { color: #7d8094; font-size: 8.5pt; }
.sid { border-radius: 6px; padding: 1px 6px; }
.sid label { color: #8a8fb0; font-family: monospace; font-size: 8.5pt; }
.sid:hover { background-color: rgba(255,255,255,0.08); }
.sid:hover label { color: #e0e3ff; }
.sid.copied label { color: #8fe3a5; }
.iconbtn {
  background: transparent; border: none; box-shadow: none;
  color: #9a9db0; min-width: 24px; min-height: 24px; padding: 2px; border-radius: 12px;
}
.iconbtn:hover { background-color: rgba(255,255,255,0.08); color: #ffffff; }
.status { color: #6f7387; font-size: 8.5pt; padding: 0 18px 6px 18px; }
.inputbox {
  background-color: #20212b; border-radius: 14px; margin: 0 12px 12px 12px;
  padding: 8px 10px; border: 1px solid rgba(255,255,255,0.06);
}
.inputbox textview, .inputbox textview text { background: transparent; color: #ececf1; font-size: 10.5pt; }
/* adw-gtk3 draws a dark caret, invisible on this background */
.inputbox textview text { caret-color: #c9d1ff; -gtk-secondary-caret-color: #c9d1ff; }
.send {
  background-image: none;
  background-color: #6c7cff; color: white; border: none; box-shadow: none;
  border-radius: 12px; min-width: 30px; min-height: 30px; padding: 0;
}
.send:hover { background-color: #8190ff; }
.send.stop { background-color: #e0606a; }
"""


def rgba_window(win):
    """Give a toplevel a transparent background so rounded shapes show through (needs a compositor)."""
    visual = win.get_screen().get_rgba_visual()
    if visual is not None:
        win.set_visual(visual)
    win.set_app_paintable(True)
    win.get_style_context().add_class("nesa")


def make_draggable(win, handle, on_click=None):
    """Move `win` by dragging `handle`. A press without motion counts as a click.

    Moves with win.move() instead of _NET_WM_MOVERESIZE: i3 honors client moves of floating windows.
    """
    state = {"press": None}

    def press(_w, ev):
        if ev.button != 1:
            return False
        x, y = win.get_position()
        state["press"] = (ev.x_root, ev.y_root, x, y, False)
        return True

    def motion(_w, ev):
        p = state["press"]
        if p is None:
            return False
        rx, ry, wx, wy, dragging = p
        dx, dy = ev.x_root - rx, ev.y_root - ry
        if not dragging and math.hypot(dx, dy) < DRAG_SLOP:
            return True
        state["press"] = (rx, ry, wx, wy, True)
        win.move(int(wx + dx), int(wy + dy))
        return True

    def release(_w, ev):
        p = state["press"]
        state["press"] = None
        if p is None or ev.button != 1:
            return False
        if not p[4] and on_click:
            on_click()
        return True

    handle.add_events(
        Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK | Gdk.EventMask.POINTER_MOTION_MASK
    )
    handle.connect("button-press-event", press)
    handle.connect("motion-notify-event", motion)
    handle.connect("button-release-event", release)


_CURSORS = {
    "t": "n-resize", "b": "s-resize", "l": "w-resize", "r": "e-resize",
    "tl": "nw-resize", "tr": "ne-resize", "bl": "sw-resize", "br": "se-resize",
}


def make_resizable(win, frame, min_w, min_h):
    """Resize `win` by dragging within EDGE px of its border. `frame` must be an EventBox filling the window.

    Only events on the frame's own GdkWindow count: windowed children (text view, header) keep theirs.
    Manual move/resize, same reason as make_draggable.
    """
    state = {"press": None}

    def edge_at(ev):
        if ev.window != frame.get_window():
            return ""
        w, h = win.get_size()
        v = "t" if ev.y < EDGE else "b" if ev.y > h - EDGE else ""
        hz = "l" if ev.x < EDGE else "r" if ev.x > w - EDGE else ""
        return v + hz

    def set_cursor(edge):
        gw = frame.get_window()
        if gw is not None:
            gw.set_cursor(Gdk.Cursor.new_from_name(gw.get_display(), _CURSORS[edge]) if edge else None)

    def press(_w, ev):
        edge = edge_at(ev)
        if ev.button != 1 or not edge:
            return False
        x, y = win.get_position()
        w, h = win.get_size()
        state["press"] = (edge, ev.x_root, ev.y_root, x, y, w, h)
        return True

    def motion(_w, ev):
        p = state["press"]
        if p is None:
            set_cursor(edge_at(ev))
            return False
        edge, rx, ry, x, y, w, h = p
        dx, dy = int(ev.x_root - rx), int(ev.y_root - ry)
        nx, ny, nw, nh = x, y, w, h
        if "r" in edge:
            nw = max(min_w, w + dx)
        if "l" in edge:
            nw = max(min_w, w - dx)
            nx = x + w - nw
        if "b" in edge:
            nh = max(min_h, h + dy)
        if "t" in edge:
            nh = max(min_h, h - dy)
            ny = y + h - nh
        if (nx, ny) != (x, y):
            win.move(nx, ny)
        win.resize(nw, nh)
        return True

    def release(_w, ev):
        if state["press"] is None or ev.button != 1:
            return False
        state["press"] = None
        return True

    frame.add_events(
        Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
        | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK
    )
    frame.connect("button-press-event", press)
    frame.connect("motion-notify-event", motion)
    frame.connect("button-release-event", release)
    frame.connect("leave-notify-event", lambda *_: state["press"] is None and set_cursor(""))


# --- backend ----------------------------------------------------------------------------

class Backend:
    """Owns the node process running the pi SDK. Line-delimited JSON both ways."""

    def __init__(self, on_message):
        self.on_message = on_message
        self.proc = Gio.Subprocess.new(
            ["node", BACKEND],
            Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE,
        )
        self.stdin = self.proc.get_stdin_pipe()
        self.stdout = Gio.DataInputStream.new(self.proc.get_stdout_pipe())
        self.stdout.set_newline_type(Gio.DataStreamNewlineType.LF)
        self._read()

    def _read(self):
        self.stdout.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_line)

    def _on_line(self, stream, res):
        try:
            line, _ = stream.read_line_finish_utf8(res)
        except GLib.Error as e:
            self.on_message({"type": "error", "message": f"backend read failed: {e.message}"})
            return
        if line is None:  # EOF: backend died
            self.on_message({"type": "dead"})
            return
        try:
            self.on_message(json.loads(line))
        except json.JSONDecodeError:
            pass
        self._read()

    def send(self, msg):
        data = (json.dumps(msg) + "\n").encode()
        try:
            self.stdin.write_all(data, None)
        except GLib.Error as e:
            self.on_message({"type": "error", "message": f"backend write failed: {e.message}"})

    def stop(self, done):
        """Close stdin (backend disposes the session on EOF), call done() once it exits; kill after 1.5s."""
        self.on_message = lambda _m: None
        self.proc.wait_async(None, lambda *_: done())
        try:
            self.stdin.close(None)
        except GLib.Error:
            pass
        GLib.timeout_add(1500, lambda: (self.proc.force_exit(), False)[1])


# --- bubble -----------------------------------------------------------------------------

class Bubble(Gtk.Window):
    def __init__(self, app):
        super().__init__(type=Gtk.WindowType.TOPLEVEL, title="nesa-bubble")
        self.app = app
        self.busy = False
        self.phase = 0.0
        rgba_window(self)
        self.set_wmclass("nesa", "Nesa")
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_default_size(BUBBLE, BUBBLE)
        self.set_size_request(BUBBLE, BUBBLE)
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)  # i3 floats utility windows
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.stick()  # i3 maps _NET_WM_STATE_STICKY to sticky

        area = Gtk.DrawingArea()
        area.connect("draw", self._draw)
        self.area = area
        self.add(area)
        make_draggable(self, area, on_click=app.toggle_chat)
        area.connect("button-press-event", self._menu)
        # i3 enforces floating_minimum_size (75x50 by default), so the window can be wider than the
        # bubble. Only the bubble square takes clicks; the rest is click-through.
        self.connect("realize", lambda w: w.input_shape_combine_region(
            cairo.Region(cairo.RectangleInt(0, 0, BUBBLE, BUBBLE))))

        geo = Gdk.Display.get_default().get_primary_monitor() or Gdk.Display.get_default().get_monitor(0)
        r = geo.get_workarea()
        self.move(r.x + r.width - BUBBLE - 28, r.y + r.height - BUBBLE - 28)

    def probes(self):
        """Window coords of opaque pixels that never change: gradient, away from dots and spinner."""
        c = BUBBLE // 2
        return [(c, c - 12), (c - 12, c + 6), (c + 12, c + 6)]

    def set_busy(self, busy):
        self.busy = busy
        if busy:
            GLib.timeout_add(33, self._tick)
        self.area.queue_draw()

    def _tick(self):
        self.phase += 0.12
        self.area.queue_draw()
        return self.busy

    def _menu(self, _w, ev):
        if ev.button != 3:
            return False
        m = Gtk.Menu()
        for label, fn in (("Open chat", self.app.toggle_chat), ("Quit nesa", self.app.quit)):
            item = Gtk.MenuItem(label=label)
            item.connect("activate", lambda _i, f=fn: f())
            m.append(item)
        m.show_all()
        m.popup_at_pointer(ev)
        return True

    def _draw(self, _w, cr):
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        c = BUBBLE / 2
        rad = c - 3

        # soft drop shadow
        for i, a in ((3, 0.10), (2, 0.14), (1, 0.18)):
            cr.arc(c, c + 1.5, rad + i * 0.6, 0, 2 * math.pi)
            cr.set_source_rgba(0, 0, 0, a)
            cr.fill()

        g = cairo.LinearGradient(0, 0, BUBBLE, BUBBLE)
        g.add_color_stop_rgb(0, 0.47, 0.53, 1.0)
        g.add_color_stop_rgb(1, 0.62, 0.36, 0.95)
        cr.arc(c, c, rad, 0, 2 * math.pi)
        cr.set_source(g)
        cr.fill()

        # inner highlight
        hl = cairo.RadialGradient(c - 8, c - 10, 2, c, c, rad)
        hl.add_color_stop_rgba(0, 1, 1, 1, 0.28)
        hl.add_color_stop_rgba(1, 1, 1, 1, 0.0)
        cr.arc(c, c, rad, 0, 2 * math.pi)
        cr.set_source(hl)
        cr.fill()

        if self.busy:
            cr.set_line_width(2.5)
            cr.set_source_rgba(1, 1, 1, 0.9)
            cr.arc(c, c, rad - 5, self.phase, self.phase + 1.6)
            cr.stroke()
        else:
            # three dots: "talk to me"
            cr.set_source_rgba(1, 1, 1, 0.95)
            for dx in (-8, 0, 8):
                cr.arc(c + dx, c, 2.6, 0, 2 * math.pi)
                cr.fill()
        return False


# --- chat card --------------------------------------------------------------------------

class Chat(Gtk.Window):
    def __init__(self, app):
        super().__init__(type=Gtk.WindowType.TOPLEVEL, title="nesa")
        self.app = app
        self.busy = False
        self.session_id = None
        self.font_pt = FONT_PT
        self.zoom_css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), self.zoom_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1
        )
        rgba_window(self)
        self.set_wmclass("nesa", "Nesa")
        self.set_decorated(False)
        self.set_default_size(CHAT_W, CHAT_H)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)  # floats in i3, takes keyboard focus
        self.set_skip_taskbar_hint(True)
        self.set_keep_above(True)
        self.stick()
        self.connect("delete-event", lambda *_: (self.hide(), True)[1])
        self.connect("key-press-event", self._on_key)

        # frame: fills the window; its GRIP margin around the card is the resize handle
        frame = Gtk.EventBox()
        self.add(frame)
        make_resizable(self, frame, CHAT_MIN_W, CHAT_MIN_H)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.get_style_context().add_class("card")
        frame.add(card)

        # header: drag handle
        hdr_ev = Gtk.EventBox()
        hdr = Gtk.Box(spacing=8)
        hdr.get_style_context().add_class("header")
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        title_row = Gtk.Box(spacing=8)
        t = Gtk.Label(label="nesa", xalign=0)
        t.get_style_context().add_class("title")
        title_row.pack_start(t, False, False, 0)
        # session id chip: click copies it, for `pi --session <id>`
        self.sid_ev = Gtk.EventBox()
        self.sid_ev.get_style_context().add_class("sid")
        self.sid_ev.set_valign(Gtk.Align.CENTER)
        self.sid_lbl = Gtk.Label(label="session …")
        self.sid_lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.sid_ev.add(self.sid_lbl)
        self.sid_ev.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK)
        self.sid_ev.connect("button-press-event", lambda _w, ev: ev.button == 1)  # keep it from dragging
        self.sid_ev.connect("button-release-event", self._copy_sid)
        self.sid_ev.connect("realize", lambda w: w.get_window().set_cursor(
            Gdk.Cursor.new_from_name(w.get_display(), "pointer")))
        title_row.pack_start(self.sid_ev, False, False, 0)
        self.model_lbl = Gtk.Label(label="starting pi...", xalign=0)
        self.model_lbl.get_style_context().add_class("model")
        titles.pack_start(title_row, False, False, 0)
        titles.pack_start(self.model_lbl, False, False, 0)
        hdr.pack_start(titles, True, True, 0)
        close = Gtk.Button(label="✕")
        close.get_style_context().add_class("iconbtn")
        close.set_tooltip_text("Hide (Esc)")
        close.set_valign(Gtk.Align.CENTER)
        close.connect("clicked", lambda *_: self.hide())
        hdr.pack_end(close, False, False, 0)
        new = Gtk.Button(label="+")
        new.get_style_context().add_class("iconbtn")
        new.set_tooltip_text("New chat (Ctrl+T)")
        new.set_valign(Gtk.Align.CENTER)
        new.connect("clicked", lambda *_: self.app.new_chat())
        hdr.pack_end(new, False, False, 0)
        hdr_ev.add(hdr)
        make_draggable(self, hdr_ev)
        card.pack_start(hdr_ev, False, False, 0)

        # messages
        # messages: a web view (markdown, tables, code, mermaid), see transcript.py
        self.transcript = Transcript()
        card.pack_start(self.transcript.view, True, True, 0)

        # input
        ib = Gtk.Box(spacing=8)
        ib.get_style_context().add_class("inputbox")
        self.input = Gtk.TextView()
        self.input.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.input.set_accepts_tab(False)
        self.input.connect("key-press-event", self._on_input_key)
        self.input.connect("paste-clipboard", self._on_paste)
        in_scroll = Gtk.ScrolledWindow()
        in_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        in_scroll.set_propagate_natural_height(True)
        in_scroll.set_max_content_height(120)
        in_scroll.add(self.input)
        ib.pack_start(in_scroll, True, True, 0)
        self.send_btn = Gtk.Button(label="↑")
        self.send_btn.get_style_context().add_class("send")
        self.send_btn.set_valign(Gtk.Align.END)
        self.send_btn.connect("clicked", lambda *_: self._send_or_stop())
        ib.pack_end(self.send_btn, False, False, 0)
        card.pack_end(ib, False, False, 0)

        # what pi is doing right now (tool, compaction, retry); hidden when idle
        self.status = Gtk.Label(xalign=0)
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.status.get_style_context().add_class("status")
        self.status.set_no_show_all(True)
        card.pack_end(self.status, False, False, 0)

        frame.show_all()
        self._apply_zoom()

    # -- session id -------------------------------------------------------------------
    def reset(self):
        """Back to a blank chat while a fresh backend starts."""
        self.on_backend({"type": "busy", "busy": False})
        self.session_id = None
        self.sid_lbl.set_text("session …")
        self.sid_ev.set_tooltip_text(None)
        self.model_lbl.set_text("starting pi...")
        self.transcript.reset()
        self.input.grab_focus()

    def set_session(self, sid):
        self.session_id = sid
        self.sid_lbl.set_text(sid)
        self.sid_ev.set_tooltip_text(f"Click to copy. Debug in the CLI:  pi --session {sid}")

    def _copy_sid(self, _w, ev):
        if ev.button != 1 or not self.session_id:
            return False
        for sel in (Gdk.SELECTION_CLIPBOARD, Gdk.SELECTION_PRIMARY):
            cb = Gtk.Clipboard.get(sel)
            cb.set_text(self.session_id, -1)
            cb.store()
        ctx = self.sid_ev.get_style_context()
        ctx.add_class("copied")
        self.sid_lbl.set_text("copied")

        def restore():
            ctx.remove_class("copied")
            self.sid_lbl.set_text(self.session_id or "session …")
            return False

        GLib.timeout_add(900, restore)
        return True

    # -- zoom ---------------------------------------------------------------------------
    def _zoom(self, step):
        self.font_pt = FONT_PT if step == 0 else min(FONT_MAX, max(FONT_MIN, self.font_pt + step))
        self._apply_zoom()

    def _apply_zoom(self):
        pt = self.font_pt
        small = max(FONT_MIN - 1, pt - 2)
        css = (
            f".inputbox textview, .inputbox textview text {{ font-size: {pt}pt; }}\n"
            f".status {{ font-size: {small}pt; }}\n"
        )
        self.zoom_css.load_from_data(css.encode())
        self.transcript.set_zoom(pt / FONT_PT)

    def probes(self):
        """Window coords of plain card background: top padding of the header, bottom margin of the input."""
        w, h = self.get_size()
        return [(GRIP + 30, GRIP + 4), (w - GRIP - 30, GRIP + 4), (w // 2, h - GRIP - 4)]

    # -- placement --------------------------------------------------------------------
    def place_near(self, bubble):
        bx, by = bubble.get_position()
        mon = Gdk.Display.get_default().get_monitor_at_window(bubble.get_window()) if bubble.get_window() else None
        r = (mon or Gdk.Display.get_default().get_monitor(0)).get_workarea()
        # prefer above-left of the bubble, clamp to monitor
        w, h = self.get_size()  # keeps whatever size the user resized to
        x = bx + BUBBLE - w + GRIP
        y = by - h - GAP + GRIP
        if y < r.y:
            y = by + BUBBLE + GAP - GRIP
        x = max(r.x, min(x, r.x + r.width - w))
        y = max(r.y, min(y, r.y + r.height - h))
        self.move(x, y)

    # -- input --------------------------------------------------------------------------
    def _on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.hide()
            return True
        if ev.state & Gdk.ModifierType.CONTROL_MASK:
            k = ev.keyval
            if k in (Gdk.KEY_equal, Gdk.KEY_plus, Gdk.KEY_KP_Add):
                self._zoom(+1)
            elif k in (Gdk.KEY_minus, Gdk.KEY_underscore, Gdk.KEY_KP_Subtract):
                self._zoom(-1)
            elif k in (Gdk.KEY_0, Gdk.KEY_KP_0):
                self._zoom(0)
            elif k in (Gdk.KEY_t, Gdk.KEY_T):
                self.app.new_chat()  # the draft in the input stays
            else:
                return False
            return True
        return False

    def _on_input_key(self, _w, ev):
        if ev.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and not ev.state & Gdk.ModifierType.SHIFT_MASK:
            self._send()
            return True
        if ev.state & Gdk.ModifierType.CONTROL_MASK and ev.keyval in (Gdk.KEY_w, Gdk.KEY_W):
            self._delete_word_back()
            return True
        return False

    def _on_paste(self, view):
        """Clipboard image -> file in PASTES, its path goes into the input. Text pastes as usual."""
        cb = view.get_clipboard(Gdk.SELECTION_CLIPBOARD)
        if cb.wait_is_text_available():
            return
        sel = cb.wait_for_contents(Gdk.Atom.intern("image/png", False))
        png = sel.get_data() if sel else None
        if not png:
            return
        view.stop_emission_by_name("paste-clipboard")
        path = os.path.join(PASTES, datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")[:-3] + ".png")
        try:
            os.makedirs(PASTES, exist_ok=True)
            with open(path, "wb") as f:
                f.write(png)
        except OSError as e:
            self.transcript.error("Could not save the pasted image", str(e))
            return
        buf = view.get_buffer()
        buf.delete_selection(True, True)
        prev = buf.get_iter_at_mark(buf.get_insert())
        glued = prev.backward_char() and not prev.get_char().isspace()
        buf.insert_interactive_at_cursor(f"{' ' if glued else ''}{path} ", -1, True)
        view.scroll_mark_onscreen(buf.get_insert())

    def _delete_word_back(self):
        """unix-word-rubout: eat whitespace before the cursor, then the non-whitespace run."""
        buf = self.input.get_buffer()
        if buf.delete_selection(True, True):
            return
        end = buf.get_iter_at_mark(buf.get_insert())
        start = end.copy()
        if start.starts_line():  # at line start: just join with the previous line
            start.backward_char()
        else:
            for want_space in (True, False):
                while not start.starts_line():
                    prev = start.copy()
                    prev.backward_char()
                    if prev.get_char().isspace() != want_space:
                        break
                    start = prev
        buf.delete_interactive(start, end, True)

    def _send_or_stop(self):
        buf = self.input.get_buffer()
        has_text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
        if self.busy and not has_text:
            self.app.backend.send({"type": "abort"})
        else:
            self._send()

    def _send(self):
        buf = self.input.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
        if not text:
            return
        buf.set_text("")
        self.transcript.echo_user(text)
        self.app.backend.send({"type": "prompt", "text": text})

    # -- rendering ------------------------------------------------------------------
    def on_backend(self, msg):
        t = msg.get("type")
        tr = self.transcript
        if t == "ready":
            self.model_lbl.set_text(msg.get("model", ""))
            if msg.get("sessionId"):
                self.set_session(msg["sessionId"])
        elif t == "items":
            tr.add_items(msg.get("items") or [])
        elif t == "live":
            tr.set_live(msg.get("items"))
        elif t == "status":
            text = msg.get("text")
            self.status.set_text(f"{text} …" if text else "")
            self.status.set_tooltip_text(msg.get("detail"))
            self.status.set_visible(bool(text))
        elif t == "busy":
            self.busy = msg["busy"]
            ctx = self.send_btn.get_style_context()
            (ctx.add_class if self.busy else ctx.remove_class)("stop")
            self.send_btn.set_label("■" if self.busy else "↑")
            if not self.busy:
                self.status.hide()
                tr.settle()
        elif t == "error":
            tr.error(msg.get("title") or "Error", msg.get("message", ""))
        elif t == "dead":
            self.model_lbl.set_text("backend exited (see log)")
            self.status.hide()
            tr.error("pi backend exited", "Restart nesa: just restart")


# --- app --------------------------------------------------------------------------------

class App:
    def __init__(self):
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.bubble = Bubble(self)
        self.chat = Chat(self)
        self.backend = Backend(self._on_backend)
        self.bubble.show_all()
        self.capture_list = []    # windows named in the last probe reply, by index
        self.capture_hidden = []
        self.capture_timer = None
        self.hotkey = None
        if HOTKEY:
            try:
                self.hotkey = Hotkey(HOTKEY, self.summon_or_hide)
            except (OSError, ValueError) as e:
                print(f"hotkey off: {e}", file=sys.stderr, flush=True)

    def _on_backend(self, msg):
        t = msg.get("type")
        if t == "busy":
            self.bubble.set_busy(msg["busy"])
        elif t == "capture":
            return self._capture(msg)
        elif t == "dead":
            self._capture_show()
        self.chat.on_backend(msg)

    # -- screenshot: go transparent without unmapping, so focus and stacking stay put ----
    def _capture(self, msg):
        step = msg.get("step")
        if step == "probe":
            # hide order: chat first, it usually sits on top of the bubble (see screenshot.mjs)
            self._capture_show()
            self.capture_list = [w for w in (self.chat, self.bubble)
                                 if w.get_visible() and w.get_window() is not None]
            windows = []
            for w in self.capture_list:
                gw = w.get_window()
                _, ox, oy = gw.get_origin()
                s = gw.get_scale_factor()
                ww, wh = w.get_size()
                windows.append({
                    "rect": [ox * s, oy * s, ww * s, wh * s],
                    "probes": [[(ox + x) * s, (oy + y) * s] for x, y in w.probes()],
                })
            self.backend.send({"type": "capture", "id": msg.get("id"), "windows": windows})
        elif step == "hide":
            for i in msg.get("windows") or []:
                if 0 <= i < len(self.capture_list) and self.capture_list[i] not in self.capture_hidden:
                    w = self.capture_list[i]
                    Gtk.Widget.set_opacity(w, 0.0)  # Gtk.Window.set_opacity is the deprecated one
                    self.capture_hidden.append(w)
            if not self.capture_timer:
                self.capture_timer = GLib.timeout_add(CAPTURE_MAX_MS, self._capture_expired)
        elif step == "show":
            self._capture_show()

    def _capture_expired(self):
        self.capture_timer = None  # this source ends by returning False; don't remove it twice
        return self._capture_show()

    def _capture_show(self):
        if self.capture_timer:
            GLib.source_remove(self.capture_timer)
            self.capture_timer = None
        for w in self.capture_hidden:
            Gtk.Widget.set_opacity(w, 1.0)
        self.capture_hidden = []
        return False

    def new_chat(self):
        """Fresh pi session: start a new backend, let the old one dispose its session and exit."""
        old = self.backend
        old.stop(lambda: None)  # detaches its messages right away
        self._capture_show()
        self.bubble.set_busy(False)
        self.chat.reset()
        self.backend = Backend(self._on_backend)

    def toggle_chat(self):
        """Bubble click: visible -> hide, hidden -> show."""
        if self.chat.get_visible():
            self.chat.hide()
        else:
            self.show_chat()

    def summon_or_hide(self, time=Gdk.CURRENT_TIME):
        """Hotkey: focused -> hide; hidden or behind something -> show and focus the input."""
        gw = self.chat.get_window()
        if self.chat.get_visible() and gw and gw.get_xid() == self.hotkey.focused_xid():
            self.chat.hide()
        else:
            self.show_chat(time)

    def show_chat(self, time=Gdk.CURRENT_TIME):
        if not self.chat.get_visible():
            self.chat.place_near(self.bubble)
            self.chat.show()
        self.chat.present_with_time(time)
        self.chat.input.grab_focus()

    def quit(self):
        if self.hotkey:
            self.hotkey.close()
        self.bubble.hide()
        self.chat.hide()
        self.backend.stop(Gtk.main_quit)


def main():
    app = App()
    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda *_: (app.quit(), False)[1])
    Gtk.main()


if __name__ == "__main__":
    sys.exit(main())
