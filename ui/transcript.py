"""Renders nesa UI items (backend/transcript.mjs) into a GTK box.

One placement table decides where every item goes; nothing is special-cased per tool or event:

    (user|assistant, text)        -> chat bubble (markdown)
    error flag                    -> red card, always visible
    note flag                     -> small centered line
    display flag                  -> dim bubble (extension messages meant to be seen; others hidden)
    omits (context_edit)          -> the omitted entry's visible cards move into the activity log
    compaction / branch_summary   -> divider, summary collapsed inside
    bookkeeping entries           -> hidden (same set pi's HTML export hides)
    anything else                 -> collapsed activity group (thinking, tool calls, results, ...)

Hang safety:
  - the backend bounds every string (activity text <= 2k chars)
  - bubbles are GtkTextViews (lazy, idle-time layout); a GtkLabel blocks ~1s per 40k chars
  - text is kept as ~1.5k-char chunks; streaming re-renders only changed chunks, at most every LIVE_MS
  - markup Pango rejects falls back to plain text (per chunk)
  - groups and steps build their bodies only when expanded; a group shows <= GROUP_SHOWN one-line steps
  - an exception while rendering one item becomes an error card; the stream goes on
"""

import re
import traceback

from gi.repository import GLib, Gtk, Pango

VISIBLE = {("user", "text"): "user", ("assistant", "text"): "assistant"}
DIVIDER_KINDS = {"compaction", "branch_summary"}
HIDDEN_KINDS = {"label", "custom", "context_edit", "model_change", "thinking_level_change", "usage", "session_info"}
GROUP_SHOWN = 300        # steps rendered in an expanded group (newest), one line each
LIVE_MS = 60             # min gap between live re-renders
MD_MAX = 60_000          # chars; above this a chunk is plain text
CHUNK, HARD_CHUNK = 1500, 6000   # chars per chunk (soft cut at blank lines, hard anywhere)
SHRINK_MAX = 2000        # chars; shorter bubbles shrink to their text width
BOTTOM_SLACK = 40        # px; "at bottom" tolerance for auto-scroll


def placement(item):
    """Where an item goes. None means hidden."""
    if not isinstance(item, dict):
        return None
    if item.get("error"):
        return "error"
    if item.get("note"):
        return "note"
    role, kind = item.get("role"), item.get("kind")
    if role == "entry" and kind in HIDDEN_KINDS:
        return None
    if role == "custom":
        return "custom" if item.get("display") else None  # pi hides display:false too
    if (role, kind) in VISIBLE:
        return VISIBLE[(role, kind)]
    return "divider" if kind in DIVIDER_KINDS else "activity"


# --- markdown -> pango ------------------------------------------------------------------

_FENCE = re.compile(r"```[^\n]*\n(.*?)(?:```|$)", re.S)
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*\n]+?)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*(?![\s*])([^*\n]+?)(?<!\s)\*(?!\w)")
_HEAD = re.compile(r"^(#{1,6})\s+(.*)$", re.M)
_BULLET = re.compile(r"^(\s*)[-*]\s+", re.M)


def md_to_pango(text):
    """Enough markdown for chat: fences, inline code, bold, italic, headings, bullets."""
    out, last = [], 0
    for m in _FENCE.finditer(text):
        out.append(_md_inline(text[last:m.start()]))
        code = GLib.markup_escape_text(m.group(1).rstrip("\n"))
        out.append(f'<span font_family="monospace" background="#16171d" foreground="#c9d1ff">{code}</span>\n')
        last = m.end()
    out.append(_md_inline(text[last:]))
    return "".join(out)


def _md_inline(s):
    s = GLib.markup_escape_text(s)
    s = _INLINE_CODE.sub(r'<span font_family="monospace" foreground="#c9d1ff">\1</span>', s)
    s = _BOLD.sub(r"<b>\1</b>", s)
    s = _ITALIC.sub(r"<i>\1</i>", s)
    s = _HEAD.sub(r"<b>\2</b>", s)
    s = _BULLET.sub(lambda m: m.group(1) + "• ", s)
    return s


def split_chunks(text):
    """Cut text into ~CHUNK pieces at blank lines outside code fences (hard cut past HARD_CHUNK).

    Chunks are markdown-rendered independently, so a stream only re-renders its tail and a
    broken fence or markup error stays local to one chunk.
    """
    chunks, cur, size, fence = [], [], 0, False

    def cut(reopen):
        nonlocal cur, size
        body = "\n".join(cur).strip("\n")
        if body:
            chunks.append(body + ("\n```" if reopen else ""))
        cur, size = (["```"] if reopen else []), 0

    for line in text.split("\n"):
        while len(line) > HARD_CHUNK:  # one giant line
            cur.append(line[:HARD_CHUNK])
            line = line[HARD_CHUNK:]
            cut(fence)
        if line.lstrip().startswith("```"):
            fence = not fence
        if not line.strip() and not fence and size >= CHUNK:
            cut(False)
            continue
        cur.append(line)
        size += len(line) + 1
        if size >= HARD_CHUNK:
            cut(fence)
    cut(False)
    return chunks


def _label(text="", cls=None, xalign=0.0, selectable=True, wrap=True):
    lbl = Gtk.Label(label=text, xalign=xalign)
    if wrap:
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    lbl.set_selectable(selectable)
    lbl.set_can_focus(False)
    lbl.set_max_width_chars(400)  # bounded by the chat width, so it grows with resize
    if cls:
        lbl.get_style_context().add_class(cls)
    return lbl


class _BodyView(Gtk.TextView):
    """Read-only text view that shrink-wraps short text like a label.

    GtkTextView lays out lazily (visible lines first, the rest in idle), so even a 150k-char reply
    keeps the main loop responsive, where a GtkLabel of that size would block for seconds.
    """

    def __init__(self):
        super().__init__(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.natural = 1
        self.connect("style-updated", lambda *_: self.measure())

    def measure(self):
        buf = self.get_buffer()
        if buf.get_char_count() > SHRINK_MAX:
            self.natural = 100_000  # long text: fill the row
        else:
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            lay = self.create_pango_layout(text)
            self.natural = lay.get_pixel_size()[0] + 12  # + slack for bold/mono runs
        self.queue_resize()

    def do_get_preferred_width(self):
        return min(self.natural, 40), self.natural


class RichText(Gtk.Box):
    """Bubble body. Text is kept as chunks (see split_chunks); an update rewrites only from the
    first changed chunk on, so streaming costs O(tail), not O(reply)."""

    def __init__(self, cls, markdown=True):
        super().__init__()
        self.get_style_context().add_class(cls)
        self.markdown = markdown
        self.view = _BodyView()
        self.pack_start(self.view, True, True, 0)
        self.chunks = []
        self.starts = []   # char offset where each chunk begins

    def set_text(self, text):
        chunks = split_chunks(text)
        i = 0
        while i < min(len(chunks), len(self.chunks)) and chunks[i] == self.chunks[i]:
            i += 1
        if i == len(chunks) == len(self.chunks):
            return
        buf = self.view.get_buffer()
        start = self.starts[i] if i < len(self.starts) else buf.get_char_count()
        buf.delete(buf.get_iter_at_offset(start), buf.get_end_iter())
        self.chunks, self.starts = self.chunks[:i], self.starts[:i]
        for c in chunks[i:]:
            if self.chunks:
                buf.insert(buf.get_end_iter(), "\n\n")
            self.starts.append(buf.get_char_count())
            self.chunks.append(c)
            self._insert(buf, c)
        self.view.measure()

    def _insert(self, buf, chunk):
        if self.markdown and len(chunk) <= MD_MAX:
            try:
                markup = md_to_pango(chunk).rstrip("\n")
                Pango.parse_markup(markup, -1, "\0")
                buf.insert_markup(buf.get_end_iter(), markup, -1)
                return
            except Exception:  # noqa: BLE001 - bad markup of any kind falls back to plain text
                pass
        buf.insert(buf.get_end_iter(), chunk)


def bubble(text, cls):
    """A chat bubble row. Returns (row, RichText)."""
    body = RichText(cls, markdown=cls != "user")
    body.set_text(text)
    row = Gtk.Box()
    if cls == "user":
        row.set_margin_start(40)
        row.pack_end(body, False, False, 0)
    else:
        row.set_margin_end(24)
        row.pack_start(body, False, False, 0)
    row.show_all()
    return row, body


def error_card(title, text):
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    card.get_style_context().add_class("errorcard")
    card.pack_start(_label(title, "errtitle"), False, False, 0)
    card.pack_start(_label(text, "errtext"), False, False, 0)
    card.show_all()
    return card


def note(text):
    lbl = _label(text, "note", xalign=0.5)
    lbl.show()
    return lbl


class Lazy(Gtk.Expander):
    """Expander whose body is built on expand and freed on collapse."""

    def __init__(self, head, build):
        super().__init__()
        self.set_label_widget(head)
        self.build = build
        self.connect("notify::expanded", self._toggle)

    def _toggle(self, *_):
        child = self.get_child()
        if child is not None:
            child.destroy()
        if self.get_expanded():
            body = self.build()
            Gtk.Expander.add(self, body)
            body.show_all()


def _head(text, cls):
    h = _label(text, cls, selectable=False, wrap=False)
    h.set_ellipsize(Pango.EllipsizeMode.END)
    return h


def divider(item):
    title = " · ".join(filter(None, [str(item.get("kind", "")).replace("_", " "), item.get("name")]))
    exp = Lazy(_head(f"── {title} ──", "divider-title"), lambda: _label(text_of(item), "step-body"))
    exp.get_style_context().add_class("divider")
    exp.show_all()
    return exp


def step(item):
    """One step: a single ellipsized line; its full (bounded) text appears on expand."""
    text = text_of(item)
    first = text.strip().split("\n", 1)[0][:200]
    name = " · ".join(filter(None, [item.get("kind"), item.get("name")]))
    h = _head(f"{name}{'  failed' if item.get('failed') else ''}   {first}", "step-head")
    if item.get("failed"):
        h.get_style_context().add_class("step-failed")
    exp = Lazy(h, lambda: _label(text, "step-body"))
    exp.show_all()
    return exp


def text_of(item):
    t = item.get("text")
    return t if isinstance(t, str) else ("" if t is None else str(t))


class ActivityGroup(Lazy):
    """Collapsed list of non-message steps; one summary line until expanded."""

    def __init__(self, live=False):
        self.title = _head("", "group-title")
        super().__init__(self.title, self._build)
        self.items = []
        self.counts = {}      # step name -> count, in first-seen order
        self.failed = 0
        self.live = live
        self.get_style_context().add_class("group")
        self.show_all()
        self._retitle()

    def push(self, item):
        self.items.append(item)
        self._count(item)
        self._retitle()
        body = self.get_child()
        if body is not None:
            body.pack_start(step(item), False, False, 0)

    def set_items(self, items):
        """Replace all steps (live preview)."""
        self.items, self.counts, self.failed = list(items), {}, 0
        for it in self.items:
            self._count(it)
        self._retitle()
        if self.get_expanded():
            self._toggle()

    def _count(self, item):
        if item.get("failed"):
            self.failed += 1
        if item.get("role") == "toolResult":  # pairs with its toolCall, already counted
            return
        key = item.get("name") or item.get("kind") or "step"
        self.counts[key] = self.counts.get(key, 0) + 1

    def _retitle(self):
        parts = [k if n == 1 else f"{k} ×{n}" for k, n in self.counts.items()] or ["working"]
        if self.failed:
            parts.append(f"{self.failed} failed")
        self.title.set_text(" · ".join(parts) + (" …" if self.live else ""))
        ctx = self.title.get_style_context()
        (ctx.add_class if self.failed else ctx.remove_class)("group-failed")

    def _build(self):
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        body.get_style_context().add_class("group-body")
        hidden = len(self.items) - GROUP_SHOWN
        if hidden > 0:
            body.pack_start(_label(f"{hidden} earlier steps not shown", "step-head"), False, False, 0)
        for it in self.items[-GROUP_SHOWN:]:
            body.pack_start(step(it), False, False, 0)
        return body


# --- transcript -------------------------------------------------------------------------

class Transcript:
    """Owns the message box: append-only items, one live area for the streaming message."""

    def __init__(self, box, scroll):
        self.box = box
        self.group = None           # open activity group; a visible item closes it
        self.pending_echo = []      # user bubbles shown on send, confirmed by their entry
        self.visible = {}           # entry id -> [(widget, item)] shown outside groups
        self.live = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.live_group = None
        self.live_bubble = None
        self.live_items = None
        self.live_timer = 0
        self.box.pack_end(self.live, False, False, 0)
        self.live.show()
        # follow new content only while the view is at the bottom
        self.at_bottom = True
        adj = scroll.get_vadjustment()
        adj.connect("value-changed", self._track_bottom)
        adj.connect("changed", self._follow)

    # -- input ------------------------------------------------------------------------
    def echo_user(self, text):
        row, body = bubble(text, "user")
        self._append(row)
        self.pending_echo.append(body)
        self.group = None
        self.at_bottom = True

    def add_items(self, items):
        for it in items:
            try:
                self._add(it)
            except Exception:  # noqa: BLE001 - one bad item must not stop the rest
                self._append(error_card("nesa: could not render an item", traceback.format_exc(limit=3)))

    def settle(self):
        """Run finished: echoes with no entry (e.g. extension commands) stay as they are."""
        self.pending_echo.clear()

    def error(self, title, text):
        self.group = None
        self._append(error_card(title, text))

    def set_live(self, items):
        """Show the streaming message. Re-renders are coalesced; bigger text renders less often."""
        self.live_items = items
        if items is None:
            self._render_live()
        elif not self.live_timer:
            self.live_timer = GLib.timeout_add(LIVE_MS, self._render_live)

    # -- placement ----------------------------------------------------------------------
    def _add(self, it):
        if it.get("omits"):
            self._demote(it["omits"])
        where = placement(it)
        if where is None:
            return
        if where == "activity":
            self._activity(it)
            return
        self.group = None
        text = text_of(it)
        if where == "user" and self.pending_echo:
            w = self.pending_echo.pop(0)
            w.set_text(text)  # what pi actually got (extensions may rewrite it)
            w = w.get_parent()
        elif where in ("user", "assistant", "custom"):
            w = bubble(text, where)[0]
        elif where == "error":
            w = error_card(it.get("name") or "Error", text)
        elif where == "note":
            w = note(text)
        else:
            w = divider(it)
        if w.get_parent() is None:
            self._append(w)
        if it.get("id"):
            self.visible.setdefault(it["id"], []).append((w, it))

    def _activity(self, it):
        if self.group is None:
            self.group = ActivityGroup()
            self._append(self.group)
        self.group.push(it)

    def _demote(self, entry_id):
        """pi dropped an entry from context (a retried failure): keep it, but only in the log."""
        for w, it in self.visible.pop(entry_id, []):
            w.destroy()
            flat = {k: v for k, v in it.items() if k not in ("error", "note")}
            self._activity({**flat, "failed": bool(it.get("error")), "name": "retried"})

    def _render_live(self):
        self.live_timer = 0
        items = self.live_items
        if items is None:
            for w in self.live.get_children():
                self.live.remove(w)
            self.live_group = self.live_bubble = None
            return False
        try:
            acts = [i for i in items if placement(i) == "activity"]
            text = "\n\n".join(text_of(i) for i in items if placement(i) == "assistant")
            if acts:
                if self.live_group is None:
                    self.live_group = ActivityGroup(live=True)
                    self.live.pack_start(self.live_group, False, False, 0)
                self.live_group.set_items(acts)
            if text:
                if self.live_bubble is None:
                    row, self.live_bubble = bubble("", "assistant")
                    self.live.pack_start(row, False, False, 0)
                self.live_bubble.set_text(text)
        except Exception:  # noqa: BLE001
            pass  # a preview glitch is harmless: the final entry replaces it
        return False

    # -- layout -------------------------------------------------------------------------
    def _append(self, w):
        self.box.pack_start(w, False, False, 0)
        w.show()

    def _track_bottom(self, adj):
        self.at_bottom = adj.get_value() >= adj.get_upper() - adj.get_page_size() - BOTTOM_SLACK

    def _follow(self, adj):
        if self.at_bottom:
            adj.set_value(adj.get_upper() - adj.get_page_size())
