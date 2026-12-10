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
| Enter | send |
| Shift+Enter | new line |
| Esc / ✕ | hide chat (the conversation stays) |
| ■ while busy | abort the current run |

The bubble spins while pi is working, so you can hide the chat and keep an eye on it anyway.

## Requirements

- X11 with a compositor for transparency and rounded corners. picom works; without one you get black corners.
- python3 with GTK3 bindings (`python3-gi`, `gir1.2-gtk-3.0`) and pycairo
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
ui/nesa.py  (GTK3)  ──JSONL stdin──▶  backend/agent.mjs  (pi SDK, createAgentSession)
            ◀──JSONL stdout──
```

- `ui/nesa.py` draws the bubble and the chat card, and starts the backend as a child process.
- `backend/agent.mjs` holds one pi session. It loads extensions, skills and context the way the CLI does. On stdin EOF it disposes the session and exits.

Protocol, one JSON object per line:

```
ui -> backend   {"type":"prompt","text"}  {"type":"abort"}
backend -> ui   {"type":"ready","model"}  {"type":"delta","text"}  {"type":"tool","name","phase","isError"}
                {"type":"busy","busy"}    {"type":"error","message"}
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
just e2e-live     # same, plus one real prompt; screenshots in /tmp/nesa-e2e
```

Neither touches your real screen.

## Notes

- Every start is a new pi session. Sessions are saved like CLI ones, so `pi -r` can resume them in the terminal.
- When an extension asks for input (confirm/select dialogs), nobody answers it yet. See TODO.md.
- Roadmap (screenshots, computer use) is in [TODO.md](TODO.md).
