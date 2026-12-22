# nesa

A floating pi assistant for X11/i3. Text first, then screenshots, then full computer use.

## Shape

```
nesa                    launcher
ui/nesa.py              GTK3 + cairo: bubble, chat card, JSONL client       (python3, no deps)
ui/hotkey.py            global hotkey (Alt+n): XGrabKey via ctypes libX11, own X connection on the GLib loop
ui/transcript.py        WebKit view bridge: python <-> web/app.js, link opening, copy
ui/web/                 transcript page: app.js, style.css, vendor/{marked,highlight,mermaid}
backend/agent.mjs       pi SDK: one AgentSession, JSONL over stdin/stdout    (node, uses installed pi)
backend/transcript.mjs  session entries -> generic bounded UI items
```

```mermaid
flowchart LR
  B[bubble<br/>drag, click, right-click menu] --> C[chat card<br/>rounded, streaming md]
  C -- "prompt / abort" --> A[agent.mjs<br/>createAgentSession]
  A -- "ready / items / live / status / busy / error" --> C
  A --> P[~/.pi/agent<br/>extensions, skills, AGENTS.md, auth, settings]
```

Why this stack:
- GTK3 via python-gi is already on the box. Window up in ~210 ms, gone in under 100 ms.
- The pi SDK comes from `~/.pi/agent/install/releases/<current-version>`, so nesa tracks pi upgrades and there's no npm install.
- Two processes keep the UI thin. If node dies, the UI shows that and stays alive.
- Skipped Electron/Tauri (too heavy), node-gtk (fragile native build), and GJS (can't load the Node SDK).

Protocol: see README.md (How it works).

## Phase 1: text chat (current)

- [x] round bubble, gradient, always visible (floating + sticky in i3), drag to move
- [x] click toggles the chat card next to the bubble, Esc hides it, header drags the card
- [x] pi SDK backend with default extensions, skills, context files and settings model
- [x] re-apply the settings default model after extensions bind (claude-bridge registers late)
- [x] streaming replies, stop button while busy
- [x] transcript from pi's session entries, generic (no per-tool code); thinking/tools/results collapsed
- [x] full markdown in a WebKit view: GFM tables, hr, task lists, highlighted code + copy, mermaid, links open in browser
- [x] compaction divider, error cards, retried failures folded into the log, status line (tool / compaction / retry)
- [x] hang-proof: strings capped in the backend, render runs in WebKit's process, live updates coalesced
- [x] clean shutdown: stdin EOF -> session.dispose(), 1.5 s kill fallback
- [x] headless e2e in Xvfb + i3 + picom (`just e2e`, `test/e2e.sh`)
- [x] justfile: start/stop/restart/status/logs/run; `just start` is single instance
- [ ] single instance inside the app too (socket), so a second `./nesa` just toggles the chat
- [ ] i3 autostart: `exec --no-startup-id ~/personal/nesa/nesa`
- [x] global hotkey: Alt+n grabbed by nesa itself (`ui/hotkey.py`, ctypes XGrabKey, NumLock/CapsLock variants),
      focused -> hide, else show + focus input; `NESA_HOTKEY` to change; Ctrl+T in chat = new chat
- [ ] remember bubble position across restarts (~/.config/nesa/state.json)
- [ ] new chat button (`/new` -> fresh session); for now each launch is a new pi session
- [ ] extension UI requests (ctx.ui.confirm/select/input) shown as inline cards. These no-op today
- [ ] slash commands and skill commands (`/skill:...`) work through prompt(). Add autocomplete
- [ ] copy button on whole replies (code blocks have one)
- [ ] KaTeX math, if wanted (a local copy exists in ~/personal/dottharun.github.io/node_modules)
- [ ] CLI built-ins the SDK doesn't load: codemode, tool_search, MCP (`createMcpExtension` etc.) if needed

## Later: hardening (prototype for now)

- [ ] stress tests as a real suite (`test/render.sh`): 150k replies, one giant line, 5000 tool steps, broken
      markup, rapid live updates, web process crash -> replay. One-off checks passed (GTK never stalled
      > 10 ms; page < 0.4 s per extreme case); the throwaway harness was /tmp/nesa-render/web_test.py
- [ ] unit test for backend/transcript.mjs (every entry type, cycles, BigInt, caps)
- [ ] check the transcript under long real sessions: memory of the WebKit process, scroll stickiness
- [ ] mermaid: re-fit diagrams on chat resize / zoom

## Phase 2: screenshots

- [x] agent `screenshot` tool: whole screen, no child processes (raw X11 socket + node:zlib PNG),
      saved to `$NESA_CWD/screenshots/`, image block returned to the model
- [x] nesa left out of the shot: opacity 0 (no unmap, so focus/pointer/stacking untouched), wait on root
      DAMAGE + probe pixels instead of sleeps, overlapping windows hidden one by one; e2e checks
- [ ] untested on real hardware with picom glx+vsync end to end (Xvfb can't run that picom mode);
      root DAMAGE under glx was checked on the real display
- [ ] multi-screen (Zaphod) and non-24-bit roots are rejected with an error; fine for now
- [ ] camera button and hotkey: `maim -s` (region) or `maim -i $(xdotool getactivewindow)` -> base64 -> `prompt.images`
- [x] hide bubble and card while capturing (done for the tool; reuse for the button)
- [x] paste image from clipboard: saved to `$NESA_CWD/pastes/`, path inserted in the input
- [ ] thumbnail preview in the input box before sending
- [ ] backend: `session.prompt(text, { images })`

## Phase 3: computer use

- [x] computer-use-linux for nesa only: `vendor/` (`just cu-install`) + `additionalExtensionPaths` in agent.mjs,
      extension file only (no package skill), `NESA_CU=0` to turn off; CLI pi untouched
- [x] prompt: screenshot when the user wants the screen seen; CU ladder (bash > tree > element actions >
      run_batch > window shot > full shot); no per-step asking, only before irreversible actions
- [ ] verify on the real desktop: doctor (blockers []), gedit type+save, firefox scroll, a 10+ step run, ■ mid-run
- [ ] i3 abort hotkey: `bindsym` that sends `{"type":"abort"}` to the running backend
- [ ] approval gate extension: tool_call hook -> confirm card in the chat before clicks/typing (if ever wanted)
- [ ] keep nesa windows out of the agent's view and clicks (hide hook around CU captures + empty input shape)
- [ ] image pruning for very long runs (batched, cache-aware), only if context grows too fast
- [ ] browser use (chrome-devtools-mcp --autoConnect), if ever
- [ ] codemode (`createCodemodeExtension` + `applyOverrides`), if traces show many round trips
- [ ] optional: run the agent on its own display (agent-sh/agent-workspace-linux)
- [ ] if long autonomous runs need crash-safe resume and sleep-until-approved: move the backend to pi-durable.
      The UI keeps the same JSONL protocol, so only agent.mjs changes

## Notes

- i3 enforces `floating_minimum_size` (75x50 by default), so the bubble window ends up wider than the bubble.
  The extra strip is click-through via an input shape. Optional i3 line: `floating_minimum_size 40 x 40`.
- Rounded corners and transparency need picom (already started from the i3 config).
- The agent's cwd is `~/personal/nesa-works` (override with `NESA_CWD`), and logs go to its `logs/`. SDK path override: `NESA_PI_SDK`.
- Sessions save like CLI sessions under ~/.pi/agent/sessions, so `pi -r` can pick them up.
