# nesa

A small floating pi assistant for X11. You get a round bubble that stays on top on every workspace, and you can drag it anywhere. Click it and a chat card opens, talking to your own pi setup: your extensions, skills, AGENTS.md, auth and default model.

## Start and stop

```sh
just start     # detached, survives closing the terminal
just stop      # clean shutdown (pi session disposed)
just restart
just status    # running?  ui pid + backend pid
just logs      # tail ~/personal/nesa-works/logs/nesa.log
just run       # foreground instead, Ctrl+C quits
```

No `just`? Then `./nesa` runs it in the foreground, and the bubble's right-click menu has **Quit nesa**.

Running `just start` twice won't give you two bubbles. The second call does nothing.

## Use

| Action | Does |
|---|---|
| drag bubble | move it |
| click bubble | open / hide chat |
| right-click bubble | menu: Open chat, Quit nesa |
| drag chat header | move the chat |
| drag chat edges / corners | resize the chat |
| Ctrl+= / Ctrl+- / Ctrl+0 | font bigger / smaller / reset |
| click the session id (next to "nesa") | copy it; `pi --session <id>` from `~/personal/nesa-works` opens the same session in the CLI |
| + (header, next to ✕) | new chat: fresh pi session, old one is saved and closed |
| Enter | send |
| Shift+Enter | new line |
| Esc / ✕ | hide chat (the conversation stays) |
| ■ while busy | abort the current run |
| click a link | opens in your default browser (http, https, mailto only) |
| ▸ line | expand thinking / tool calls / compaction summary |

The bubble spins while pi is working, so you can hide the chat and keep an eye on it anyway.

## What the chat shows

```
you                                   bubble
▸ thinking · bash ×2 · read · 1 failed   collapsed: everything between two messages
assistant                             bubble: markdown, tables, code, mermaid, links
── compaction · 123k tokens before ──  collapsed summary
Model error                           red card (a retried one folds into the log)
```

Only messages show by default. Thinking, tool calls and results, bash runs and anything new pi adds later land in one collapsed line per stretch, with counts and failures in the title. Bookkeeping entries (model or thinking-level changes, labels, usage, system prompt) stay hidden, as in pi.

## Requirements

- X11 with a compositor for transparency and rounded corners. picom works; without one you get black corners.
- python3 with GTK3 bindings (`python3-gi`, `gir1.2-gtk-3.0`), pycairo, and WebKitGTK (`gir1.2-webkit2-4.0`) for the transcript
- node, plus pi installed under `~/.pi/agent` (nesa loads the SDK from the installed release, so no npm install)
- for tests: `Xvfb`, `i3`, `picom`, `xdotool`, ImageMagick `import`

## Autostart with i3 (optional)

```
exec --no-startup-id just --justfile ~/personal/nesa/justfile start
```

i3 forces floating windows to be at least 75x50, so the bubble's window is a bit wider than the bubble. The extra strip lets clicks through. If you want it gone:

```
floating_minimum_size 40 x 40
```

## How it works

```
ui/nesa.py (GTK3) ──JSONL stdin──▶ backend/agent.mjs ── pi SDK (createAgentSession)
   │          ◀──JSONL stdout──        │
   │                                   └ transcript.mjs: session entries -> flat UI items
   └ ui/transcript.py ── WebKit view ── ui/web/app.js  (marked, highlight.js, mermaid)
```

- `ui/nesa.py` draws the bubble and the chat card, and starts the backend as a child process.
- `backend/agent.mjs` holds one pi session. It loads extensions, skills and context the way the CLI does. On stdin EOF it disposes the session and exits.
- `backend/transcript.mjs` turns pi's own session entries (what gets written to the `.jsonl`) into one generic item shape. There is no per-tool or per-event code, so new tools and entry types show up without changes. Every string is size-capped here.
- `ui/web/app.js` places items with one table (message, error, note, divider, collapsed group). Rendering runs in WebKit's process, so even a huge reply can't freeze the window.

Protocol, one JSON object per line:

```
ui -> backend   {"type":"prompt","text"}  {"type":"abort"}
backend -> ui   {"type":"ready","model","sessionId","sessionFile"}  {"type":"busy","busy"}
                {"type":"items","items":[...]}      new session entries (append-only)
                {"type":"live","items":[...]|null}  the message being streamed
                {"type":"status","text"|null}       what pi is doing (tool, compaction, retry)
                {"type":"error","title","message"}  failures outside the transcript

item            {role, kind, name?, text, failed?, error?, note?, display?, id?, omits?}
```

Env overrides:

| Var | Default | |
|---|---|---|
| `NESA_CWD` | `~/personal/nesa-works` | agent working dir (tools, project context); created if missing |
| `NESA_LOG` | `~/personal/nesa-works/logs/nesa.log` | log file for `just start` |
| `NESA_PI_SDK` | installed release | path to pi-coding-agent `dist/index.js` |

## Test

```sh
just e2e          # headless: Xvfb + i3 + picom on :77, checks drag/click/resize/copy/Esc/shutdown
just e2e-live     # same, plus one real prompt (tool + table + code + mermaid + link); screenshots in /tmp/nesa-e2e
```

Neither touches your real screen.

## Notes

- Every start is a new pi session. Sessions are saved like CLI ones, so `pi -r` can resume them in the terminal.
- When an extension asks for input (confirm/select dialogs), nobody answers it yet. See TODO.md.
- Roadmap (screenshots, computer use) is in [TODO.md](TODO.md).
