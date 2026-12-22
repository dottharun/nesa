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
| Alt+n (anywhere) | open the chat and focus the input; if it's focused already, hide it |
| drag bubble | move it |
| click bubble | open / hide chat |
| right-click bubble | menu: Open chat, Quit nesa |
| drag chat header | move the chat |
| drag chat edges / corners | resize the chat |
| Ctrl+= / Ctrl+- / Ctrl+0 | font bigger / smaller / reset |
| click the session id (next to "nesa") | copy it; `pi --session <id>` from `~/personal/nesa-works` opens the same session in the CLI |
| + (header, next to ✕) / Ctrl+T | new chat: fresh pi session, old one is saved and closed. What you typed stays |
| Enter | send |
| Shift+Enter | new line |
| Esc / ✕ | hide chat (the conversation stays) |
| ■ while busy | abort the current run |
| click a link | opens in your default browser (http, https, mailto only) |
| ▸ line | expand thinking / tool calls / compaction summary |

The bubble spins while pi is working, so you can hide the chat and keep an eye on it anyway.

Alt+n is grabbed by nesa itself (`ui/hotkey.py`), so there's nothing to add to your i3 config. It works only while nesa runs. If something else holds the combo already, an i3 `bindsym $mod+n` for example, the log says `hotkey off: alt+n: already bound by another client` and the rest of nesa runs normally. Pick another combo with `NESA_HOTKEY`.

## What the chat shows

```
you                                   bubble
▸ thinking · bash ×2 · read · 1 failed   collapsed: everything between two messages
assistant                             bubble: markdown, tables, code, mermaid, links
── compaction · 123k tokens before ──  collapsed summary
Model error                           red card (a retried one folds into the log)
```

Only messages show by default. Thinking, tool calls and results, bash runs and anything new pi adds later land in one collapsed line per stretch, with counts and failures in the title. Bookkeeping entries (model or thinking-level changes, labels, usage, system prompt) stay hidden, as in pi.

## Pasting images

Ctrl+V with an image on the clipboard (Ctrl+Shift+Print in i3, for example) saves it to `pastes/<date>_<time>.png` under the agent's cwd and puts the file path in the input. Pi opens it with its `read` tool. If the clipboard also has text, the text is pasted.

## Screenshot tool

The agent has a `screenshot` tool. It grabs the whole screen (all monitors), and the model sees the image. A copy is saved to `screenshots/<date>_<time>.png` under the agent's cwd (`~/personal/nesa-works/screenshots/`).

- No helper programs. Node talks to the X server over its socket (`backend/x11.mjs`) and builds the PNG with `node:zlib`.
- nesa keeps itself out of the shot. The bubble and chat drop to opacity 0 for a frame or two (about 10 to 30 ms) and come back right after. Nothing gets unmapped, so focus, stacking and the mouse pointer stay as they were, and so does text you're typing into the chat.
- No sleeps. It waits for the compositor's repaint (DAMAGE events on the root), then confirms by checking a few nesa pixels. `backend/screenshot.mjs` explains why both are needed.
- Without a compositor, opacity does nothing. The shot is still taken, and the tool tells the model nesa may be in it.
- `kill -USR1 <backend pid>` takes the same shot without a model call. The result goes to the log.

## Computer use

nesa can click, type, scroll and switch windows through [computer-use-linux](https://github.com/agent-sh/computer-use-linux). Only nesa loads it. CLI pi doesn't.

```sh
just cu-install    # vendor/: @avifen/computer-use-linux, pinned, binary downloaded by its install script
```

Restart nesa after that. The log says `computer use off: ...` when it's missing, and `NESA_CU=0` turns it off without uninstalling.

- Idle cost is small: one loader tool plus a prompt section (about 330 tokens). The model enables the real tools when a task needs them, and they stay enabled for that chat. The schemas are big, though. The usual set (state, tree, click, type, keys, scroll) is about 13k tokens, cached after the first turn. `+` starts over with just the loader.
- The prompt steers it toward the accessibility tree (`get_app_state` with no screenshot, then actions by `element_index`) and uses pixels only when the tree isn't enough.
- It doesn't ask before each step. There's no approval gate. The prompt only tells it to check before sending, deleting, buying or submitting something you didn't ask for. ■ stops a run.
- nesa isn't hidden from its screenshots or clicks. Keep the chat closed while it works, so typing can't land in nesa's input.
- Chrome and Electron apps only show an accessibility tree when started with `--force-renderer-accessibility`. Terminals such as kitty and alacritty have none, so it falls back to pixels or bash there.
- The nesa `screenshot` tool stays as it was. The model uses it when you want it to look at your screen.

## Requirements

- X11 with a compositor for transparency and rounded corners. picom works; without one you get black corners.
- python3 with GTK3 bindings (`python3-gi`, `gir1.2-gtk-3.0`), pycairo, and WebKitGTK (`gir1.2-webkit2-4.0`) for the transcript
- node, plus pi installed under `~/.pi/agent` (nesa loads the SDK from the installed release, so no npm install)
- for the screenshot tool: an X server with the DAMAGE extension (standard), 24-bit TrueColor root
- for computer use: `vp` (or pnpm), `xdotool`, `xprop`, `i3-msg`, and the AT-SPI bus (`org.a11y.Bus`, on by default)
- for tests: `Xvfb`, `i3`, `picom`, `xdotool`, `xclip`, ImageMagick `import` + `convert`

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
   │                                   ├ transcript.mjs: session entries -> flat UI items
   │                                   ├ screenshot.mjs ── x11.mjs ── X socket (GetImage, DAMAGE)
   │                                   └ vendor/…/computer-use-linux/pi/extension ── computer-use-linux (MCP, stdio)
   └ ui/transcript.py ── WebKit view ── ui/web/app.js  (marked, highlight.js, mermaid)
```

- `ui/nesa.py` draws the bubble and the chat card, and starts the backend as a child process.
- `backend/agent.mjs` holds one pi session. It loads extensions, skills and context the way the CLI does. On stdin EOF it disposes the session and exits.
- i3 never reads `.zshrc`, so `backend/agent.mjs` sets what pi needs from it: `PI_WEB_TOOLS_SEARCH_PROVIDER=keenable` and `PI_TELEMETRY=0` (unless already set), and `PATH` as zsh has it. Nothing else is imported.
- `backend/transcript.mjs` turns pi's own session entries (what gets written to the `.jsonl`) into one generic item shape. There is no per-tool or per-event code, so new tools and entry types show up without changes. Every string is size-capped here.
- `backend/screenshot.mjs` + `backend/x11.mjs` run the screenshot tool: a raw X11 client, DAMAGE-driven hiding of nesa, and a PNG encoder.
- `ui/web/app.js` places items with one table (message, error, note, divider, collapsed group). Rendering runs in WebKit's process, so even a huge reply can't freeze the window.

Protocol, one JSON object per line:

```
ui -> backend   {"type":"prompt","text"}  {"type":"abort"}
                {"type":"capture","id","windows":[{"rect":[x,y,w,h],"probes":[[x,y],...]}]}  reply to step probe
backend -> ui   {"type":"ready","model","sessionId","sessionFile"}  {"type":"busy","busy"}
                {"type":"capture","id","step":"probe"|"show"}     screenshot: where are you / come back
                {"type":"capture","id","step":"hide","windows":[i]}  screenshot: go transparent (UI restores itself after 3 s regardless)
                {"type":"items","items":[...]}      new session entries (append-only)
                {"type":"live","items":[...]|null}  the message being streamed
                {"type":"status","text"|null}       what pi is doing (tool, compaction, retry)
                {"type":"error","title","message"}  failures outside the transcript

item            {role, kind, name?, text, failed?, error?, note?, display?, id?, omits?}
```

Env overrides:

| Var | Default | |
|---|---|---|
| `NESA_CWD` | `~/personal/nesa-works` | agent working dir (tools, project context, `screenshots/`, `pastes/`); created if missing |
| `NESA_LOG` | `~/personal/nesa-works/logs/nesa.log` | log file for `just start` |
| `NESA_PI_SDK` | installed release | path to pi-coding-agent `dist/index.js` |
| `NESA_HOTKEY` | `alt+n` | global show/hide. Modifiers `ctrl shift alt super`, key is an X keysym name (`n`, `space`, `Home`, `F1`). Empty turns it off |
| `NESA_CU` | on if installed | `0` turns computer use off |

## Test

```sh
just e2e          # headless: Xvfb + i3 + picom on :77, checks drag/click/resize/copy/screenshot/Esc/shutdown
just e2e-live     # same, plus real prompts (tool + table + code + mermaid + link, then the screenshot tool); output in /tmp/nesa-e2e
```

Neither touches your real screen.

## Notes

- Every start is a new pi session. Sessions are saved like CLI ones, so `pi -r` can resume them in the terminal.
- When an extension asks for input (confirm/select dialogs), nobody answers it yet. See TODO.md.
- Roadmap (screenshot button, computer use) is in [TODO.md](TODO.md).
