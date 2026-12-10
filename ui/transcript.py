"""Chat transcript: a WebKit view rendering backend items with ui/web/app.js.

GTK labels cannot do tables or diagrams, and lay out long text slowly on the UI thread. The web
view renders markdown (marked, GFM), code (highlight.js) and mermaid in WebKit's own process, so a
slow render never blocks this window.

python -> page:  window.nesa.items(list) | live(list|None) | echo(text) | settle() | error(title, text)
page -> python:  {"ready": true} | {"open": url} | {"copy": text}
"""

import json
import os
import sys
from collections import deque

import gi

gi.require_version("WebKit2", "4.0")
from gi.repository import Gdk, Gio, Gtk, WebKit2  # noqa: E402

INDEX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "index.html")
OPEN_SCHEMES = ("http", "https", "mailto")
BG = (24 / 255, 25 / 255, 32 / 255, 1)  # .card background in nesa.py, web/style.css
KEEP_MENU = {  # context menu: only selection actions
    WebKit2.ContextMenuAction.COPY,
    WebKit2.ContextMenuAction.SELECT_ALL,
    WebKit2.ContextMenuAction.COPY_LINK_TO_CLIPBOARD,
}


class Transcript:
    def __init__(self):
        self.out = deque()   # pending calls, sent one at a time in order (backpressure)
        self.busy = False    # a call is running in the page
        self.history = []    # every non-live call, replayed if the web process dies
        self.ready = False
        self.gen = 0         # bumped on reset; drops callbacks from the old page
        cm = WebKit2.UserContentManager()
        cm.register_script_message_handler("nesa")
        cm.connect("script-message-received::nesa", self._on_message)
        self.view = WebKit2.WebView.new_with_user_content_manager(cm)
        s = self.view.get_settings()
        s.set_enable_developer_extras(False)
        s.set_enable_write_console_messages_to_stdout(True)  # page errors land in the log
        s.set_enable_page_cache(False)
        s.set_enable_html5_database(False)
        s.set_enable_html5_local_storage(False)
        s.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.NEVER)  # lower RAM, no GPU proc
        # opaque: a transparent WebKit view leaves stale pixels without GPU compositing
        self.view.set_background_color(Gdk.RGBA(*BG))
        self.view.connect("decide-policy", self._on_policy)
        self.view.connect("context-menu", self._on_menu)
        self.view.connect("web-process-terminated", self._on_crash)
        self.view.load_uri(Gio.File.new_for_path(INDEX).get_uri())

    # -- calls into the page ---------------------------------------------------------------
    def _call(self, fn, *args):
        js = f"window.nesa.{fn}({', '.join(json.dumps(a) for a in args)})"
        if fn != "live":
            self.history.append(js)
        if fn == "live" and self.out and self.out[-1][0] == "live":
            self.out[-1] = (fn, js)  # only the newest snapshot of a stream matters
        else:
            self.out.append((fn, js))
        self._pump()

    def _pump(self):
        if self.ready and not self.busy and self.out:
            self.busy = True
            js = self.out.popleft()[1]
            self.view.evaluate_javascript(js, -1, None, None, None, self._done, self.gen)

    def _done(self, view, res, gen):
        try:
            view.evaluate_javascript_finish(res)
        except Exception as e:  # noqa: BLE001 - the page reports its own errors; keep going
            sys.stderr.write(f"transcript call failed: {e}\n")
        if gen != self.gen:
            return
        self.busy = False
        self._pump()

    def add_items(self, items):
        self._call("items", items)

    def set_live(self, items):
        self._call("live", items)

    def echo_user(self, text):
        self._call("echo", text)

    def settle(self):
        self._call("settle")

    def error(self, title, text):
        self._call("error", title, text)

    def reset(self):
        """Empty transcript (new chat): reload the page, forget history and pending calls."""
        self.gen += 1
        self.ready = self.busy = False
        self.history = []
        self.out = deque()
        self.view.reload()

    def set_zoom(self, level):
        self.view.set_zoom_level(level)

    # -- page events -------------------------------------------------------------------------
    def _on_message(self, _cm, result):
        try:
            msg = json.loads(result.get_js_value().to_string())
        except Exception:  # noqa: BLE001
            return
        if msg.get("ready"):
            self.ready = True
            self._pump()
        elif isinstance(msg.get("open"), str):
            uri = msg["open"]
            if uri.split(":", 1)[0].lower() in OPEN_SCHEMES:
                try:
                    Gio.AppInfo.launch_default_for_uri(uri, None)
                except Exception as e:  # noqa: BLE001
                    sys.stderr.write(f"could not open {uri}: {e}\n")
        elif isinstance(msg.get("copy"), str):
            for sel in (Gdk.SELECTION_CLIPBOARD, Gdk.SELECTION_PRIMARY):
                Gtk.Clipboard.get(sel).set_text(msg["copy"], -1)

    def _on_policy(self, _view, decision, kind):
        # The page never navigates: links go through _on_message. Block anything else.
        if kind in (WebKit2.PolicyDecisionType.NAVIGATION_ACTION, WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION):
            uri = decision.get_navigation_action().get_request().get_uri()
            if uri.split("#", 1)[0] != Gio.File.new_for_path(INDEX).get_uri():
                decision.ignore()
                return True
        return False

    def _on_menu(self, _view, menu, _event, _hit):
        for item in list(menu.get_items()):
            if item.get_stock_action() not in KEEP_MENU:
                menu.remove(item)
        return menu.get_n_items() == 0  # True suppresses an empty menu

    def _on_crash(self, _view, reason):
        sys.stderr.write(f"transcript web process ended ({reason}); reloading\n")
        self.ready = self.busy = False
        self.out = deque(("replay", js) for js in self.history)
        self.view.reload()
