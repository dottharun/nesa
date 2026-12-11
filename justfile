# nesa: floating pi assistant. `just` lists recipes.

ui  := justfile_directory() / "ui/nesa.py"
log := env("NESA_LOG", env("HOME") / "personal/nesa-works/logs/nesa.log")

default:
    @just --list

# start detached (no-op if already running); logs go to ~/personal/nesa-works/logs/nesa.log
start:
    #!/bin/sh
    if pgrep -f "python3 {{ui}}" >/dev/null; then echo "nesa already running"; exit 0; fi
    mkdir -p "$(dirname "{{log}}")"
    setsid -f python3 "{{ui}}" >"{{log}}" 2>&1 </dev/null
    echo "nesa started (log: {{log}})"

# stop cleanly (SIGTERM -> pi session disposed -> exit)
stop:
    #!/bin/sh
    if ! pkill -TERM -f "python3 {{ui}}"; then echo "nesa not running"; exit 0; fi
    for i in $(seq 1 30); do pgrep -f "python3 {{ui}}" >/dev/null || { echo "nesa stopped"; exit 0; }; sleep 0.1; done
    pkill -KILL -f "python3 {{ui}}"; echo "nesa killed (did not stop in 3s)"

restart: stop start

# running or not, with pids of ui and its pi backend
status:
    #!/bin/sh
    p=$(pgrep -f "python3 {{ui}}") || { echo "stopped"; exit 0; }
    echo "running  ui=$p  backend=$(pgrep -P $p node || echo none)"

# follow the log
logs:
    tail -f "{{log}}"

# run in the foreground (Ctrl+C to quit), logs in this terminal
run:
    python3 "{{ui}}"

# install computer use for nesa only (vendor/, version pinned in vendor/package.json); restart nesa after
cu-install:
    cd vendor && vp install

# headless test in Xvfb + i3 + picom, never touches your screen
e2e:
    bash test/e2e.sh

# e2e plus one real prompt (one model call); screenshots in /tmp/nesa-e2e
e2e-live:
    NESA_E2E_PROMPT=1 bash test/e2e.sh
