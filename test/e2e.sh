#!/bin/bash
# Headless e2e: Xvfb + i3 + picom + nesa on display :77. Everything started here is killed before exit.
# NESA_E2E_PROMPT=1 also sends one real prompt (costs a model call). Screenshots land in $OUT.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
D=:77
OUT=${OUT:-/tmp/nesa-e2e}
mkdir -p "$OUT"
export DISPLAY=$D
export NESA_CWD="$OUT/works"  # test screenshots and agent files stay out of ~/personal/nesa-works
rm -rf "$NESA_CWD/screenshots" "$NESA_CWD/pastes"
fail=0
check() { if eval "$2"; then echo "ok    $1"; else echo "FAIL  $1"; fail=1; fi; }

cat > "$OUT/i3.conf" <<'EOF'
font pango:monospace 8
default_floating_border pixel 0
for_window [class="^.*"] border pixel 0
EOF
Xvfb $D -screen 0 1280x800x24 >/dev/null 2>&1 & XV=$!
sleep 0.7
i3 -c "$OUT/i3.conf" >/dev/null 2>&1 & I3=$!
sleep 0.5
picom --backend xrender >/dev/null 2>&1 & PC=$!
sleep 0.4

T0=$(date +%s%N)
python3 "$ROOT/ui/nesa.py" >"$OUT/app.err" 2>&1 & APP=$!  # stdout: web page console
W=
for _ in $(seq 1 60); do W=$(xdotool search --name '^nesa-bubble$' 2>/dev/null | head -1); [ -n "$W" ] && break; sleep 0.05; done
echo "bubble visible after $(( ($(date +%s%N)-T0)/1000000 )) ms"
check "bubble window exists" '[ -n "$W" ]'
sleep 0.5

tree=$(i3-msg -t get_tree)
check "i3 floats bubble" 'echo "$tree" | grep -q "\"floating\":\"auto_on\""'
check "i3 sticky bubble" 'echo "$tree" | grep -q "\"sticky\":true"'

eval "$(xdotool getwindowgeometry --shell "$W")"; X0=$X; Y0=$Y
CX=$((X+28)); CY=$((Y+28))
xdotool mousemove $CX $CY mousedown 1
for s in $(seq 1 10); do xdotool mousemove $((CX-20*s)) $((CY-10*s)); sleep 0.02; done
xdotool mouseup 1; sleep 0.3
eval "$(xdotool getwindowgeometry --shell "$W")"
check "drag moves bubble" '[ $X -lt $X0 ] && [ $Y -lt $Y0 ]'
check "drag does not open chat" '! xdotool search --onlyvisible --name "^nesa$" >/dev/null'

xdotool mousemove $((X+28)) $((Y+28)) click 1; sleep 0.6
check "click opens chat" 'xdotool search --onlyvisible --name "^nesa$" >/dev/null'
C=$(xdotool search --onlyvisible --name '^nesa$' | head -1)

# typing goes into the input (focus + caret)
xdotool type --delay 5 'caret check'
import -window root "$OUT/1-chat.png"

# screenshot tool: SIGUSR1 runs the same capture as the tool, without a model call
last_shot() { grep '^screenshot ' "$OUT/app.err" | tail -1; }
shots() { grep -c '^screenshot ' "$OUT/app.err"; }
where() { echo "$(xdotool getwindowfocus) $(xdotool getmouselocation | cut -d' ' -f1-2)"; }
eval "$(xdotool getwindowgeometry --shell "$C")"
PX=$((X+40)); PY=$((Y+HEIGHT/3))  # empty transcript area of the chat
pix() { convert "$1" -format "%[pixel:p{$PX,$PY}]" info:; }
BE=$(pgrep -P $APP node); n0=$(shots); W0=$(where)
kill -USR1 "$BE"
for _ in $(seq 1 60); do [ "$(shots)" -gt "$n0" ] && break; sleep 0.05; done
W1=$(where); LINE=$(last_shot); SHOT=$(echo "$LINE" | cut -d' ' -f2)
echo "      $LINE"
check "screenshot is a full-screen PNG" 'file "$SHOT" | grep -q "PNG image data, 1280 x 800, 8-bit/color RGB"'
check "screenshot waited until nesa was gone" 'echo "$LINE" | grep -q nesa-hidden'
check "nesa not in the screenshot" '[ "$(pix "$SHOT")" != "$(pix "$OUT/1-chat.png")" ]'
check "screenshot keeps focus and pointer" '[ "$W0" = "$W1" ]'
sleep 0.2; import -window root "$OUT/1b-after-shot.png"
check "nesa visible again after screenshot" '[ "$(pix "$OUT/1b-after-shot.png")" = "$(pix "$OUT/1-chat.png")" ]'

# resize: bottom-right corner +80,+60
eval "$(xdotool getwindowgeometry --shell "$C")"; X0=$X; Y0=$Y; W0=$WIDTH; H0=$HEIGHT
xdotool mousemove $((X+W0-2)) $((Y+H0-2)) mousedown 1
for s in $(seq 1 8); do xdotool mousemove $((X+W0-2+10*s)) $((Y+H0-2+5*s)); sleep 0.03; done
xdotool mousemove $((X+W0+78)) $((Y+H0+58)); sleep 0.05; xdotool mouseup 1; sleep 0.3
eval "$(xdotool getwindowgeometry --shell "$C")"
echo "      corner resize: ${W0}x$H0 -> ${WIDTH}x$HEIGHT"
check "corner resize grows chat" '[ $WIDTH -gt $((W0+60)) ] && [ $HEIGHT -gt $((H0+40)) ] && [ $X -eq $X0 ]'

# resize: left edge -60 (x moves left, width grows, right edge stays)
W1=$WIDTH; X1=$X; MID=$((Y+HEIGHT/2))
xdotool mousemove $((X+2)) $MID mousedown 1
for s in $(seq 1 6); do xdotool mousemove $((X+2-10*s)) $MID; sleep 0.03; done
xdotool mouseup 1; sleep 0.3
eval "$(xdotool getwindowgeometry --shell "$C")"
echo "      left resize: x $X1 -> $X, w $W1 -> $WIDTH"
check "left-edge resize keeps right edge" '[ $X -lt $X1 ] && [ $((X+WIDTH)) -eq $((X1+W1)) ]'

# screenshot again: the grown chat now covers the bubble, so they hide one after the other
CX0=$X; CY0=$Y
eval "$(xdotool getwindowgeometry --shell "$W")"; BX=$((X+28)); BY=$((Y+16))
X=$CX0; Y=$CY0
n0=$(shots); kill -USR1 "$BE"
for _ in $(seq 1 60); do [ "$(shots)" -gt "$n0" ] && break; sleep 0.05; done
LINE=$(last_shot); SHOT=$(echo "$LINE" | cut -d' ' -f2)
echo "      $LINE"
black() { [ "$(convert "$SHOT" -format "%[pixel:p{$1,$2}]" info:)" = "srgb(0,0,0)" ]; }
check "overlapping chat and bubble both left out" 'echo "$LINE" | grep -q nesa-hidden && black $BX $BY && black $PX $PY'

# zoom: Ctrl+= x3, screenshot, Ctrl+- x3 back
xdotool key ctrl+equal ctrl+equal ctrl+equal; sleep 0.3
import -window root "$OUT/2-zoomed.png"
xdotool key ctrl+minus ctrl+minus ctrl+minus; sleep 0.2

# session id chip: right of the "nesa" title, click copies
sleep 1
xdotool mousemove $((X+6+16+60)) $((Y+6+12+11)) click 1; sleep 0.3
import -window root "$OUT/3-copied.png"
SID=$(xclip -o -selection clipboard 2>/dev/null)
echo "      clipboard: $SID"
check "click copies session id" 'echo "$SID" | grep -Eq "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"'
xdotool key ctrl+a BackSpace

# paste: an image becomes a file and its path lands in the input; text still pastes as text
input_text() { xdotool key ctrl+a ctrl+c; sleep 0.3; xclip -o -selection clipboard 2>/dev/null; }
xclip -selection clipboard -t image/png -i "$OUT/1-chat.png" >/dev/null 2>&1
xdotool type --delay 5 'see'; xdotool key ctrl+v; sleep 0.5
import -window root "$OUT/3a-paste.png"
PASTED=$(ls "$NESA_CWD"/pastes/*.png 2>/dev/null | head -1)
check "pasted image saved unchanged" '[ -n "$PASTED" ] && cmp -s "$PASTED" "$OUT/1-chat.png"'
check "pasted image path in the input" '[ "$(input_text)" = "see $PASTED " ]'
printf %s "$SID" | xclip -selection clipboard >/dev/null 2>&1
xdotool key ctrl+a BackSpace ctrl+v; sleep 0.3
check "text still pastes as text" '[ "$(input_text)" = "$SID" ]'
xdotool key ctrl+a BackSpace

# new chat: "+" left of the close button starts a fresh session
eval "$(xdotool getwindowgeometry --shell "$C")"
xdotool mousemove $((X+WIDTH-6-14-24-8-12)) $((Y+6+12+14)) click 1; sleep 0.3
import -window root "$OUT/3b-newchat.png"
# polls the session chip until the id changes; sets SID2
wait_new_sid() {
  SID2=$SID
  for _ in $(seq 1 40); do
    sleep 0.5
    xdotool mousemove $((X+6+16+60)) $((Y+6+12+11)) click 1; sleep 0.1
    SID2=$(xclip -o -selection clipboard 2>/dev/null)
    [ "$SID2" != "$SID" ] && break
  done
}
wait_new_sid
echo "      new chat session: $SID2"
check "new chat gives a new session id" '[ "$SID2" != "$SID" ] && echo "$SID2" | grep -Eq "^[0-9a-f-]{36}$"'
SID=$SID2

# Ctrl+T: same as "+"
xdotool key ctrl+t
wait_new_sid
check "Ctrl+T gives a new session id" '[ "$SID2" != "$SID" ] && echo "$SID2" | grep -Eq "^[0-9a-f-]{36}$"'
SID=$SID2

if [ "${NESA_E2E_PROMPT:-0}" = 1 ]; then
  # tool call + rich markdown: exercises groups, tables, code, mermaid, links
  xdotool type --delay 4 'Run the bash command: echo nesa-e2e. Then reply with: a 2x3 markdown table, a bold word, a horizontal rule, a python code block, a mermaid flowchart A-->B, and the link https://example.com'
  xdotool key Return
  F=""
  for _ in $(seq 1 180); do
    F=$(ls ~/.pi/agent/sessions/*/*_"$SID".jsonl 2>/dev/null | head -1)
    [ -n "$F" ] && grep -q '"stopReason":"stop"' "$F" && break
    sleep 0.5
  done
  sleep 2  # let the page render the final message and diagram
  import -window root "$OUT/4-answer.png"
  echo "      answer screenshot: $OUT/4-answer.png"
  check "session file exists for copied id (pi --session $SID)" '[ -n "$F" ]'
  check "run finished" 'grep -q "\"stopReason\":\"stop\"" "$F"'
  check "tool ran" 'grep -q "nesa-e2e" "$F"'
  check "no page JS errors" '! grep -q "CONSOLE JS ERROR" "$OUT/app.err"'

  # the model calls the screenshot tool itself
  n0=$(shots)
  xdotool type --delay 4 'Call the screenshot tool once. Then say in a few words what you see.'
  xdotool key Return
  for _ in $(seq 1 180); do
    [ "$(grep -c '"stopReason":"stop"' "$F")" -ge 2 ] && break
    sleep 0.5
  done
  sleep 1
  import -window root "$OUT/5-screenshot-tool.png"
  check "model called the screenshot tool" 'grep -q "\"name\":\"screenshot\"" "$F"'
  check "tool capture left nesa out" '[ "$(shots)" -gt "$n0" ] && last_shot | grep -q nesa-hidden'
  check "image reached the model" 'grep -q "\"mimeType\":\"image/png\"" "$F"'
fi

xdotool key Escape; sleep 0.3
check "Esc hides chat" '! xdotool search --onlyvisible --name "^nesa$" >/dev/null'

# global hotkey: hidden -> shown + focused, focused -> hidden; also with NumLock on
visible() { xdotool search --onlyvisible --name '^nesa$' >/dev/null; }
check "hotkey grabbed" '! grep -q "hotkey off" "$OUT/app.err"'
xdotool key alt+n; sleep 0.4
C=$(xdotool search --onlyvisible --name '^nesa$' | head -1)
check "Alt+n shows chat" '[ -n "$C" ]'
check "Alt+n focuses chat" '[ "$(xdotool getwindowfocus)" = "$C" ]'
xdotool key alt+n; sleep 0.3
check "Alt+n on focused chat hides it" '! visible'
xdotool key Num_Lock alt+n; sleep 0.4
check "Alt+n works with NumLock on" 'visible'
xdotool key alt+n Num_Lock; sleep 0.3
check "Alt+n hides with NumLock on" '! visible'

BE=$(pgrep -P $APP node)
T2=$(date +%s%N); kill -TERM $APP; wait $APP
echo "shutdown took $(( ($(date +%s%N)-T2)/1000000 )) ms"
check "backend exited" '[ -z "$BE" ] || ! kill -0 $BE 2>/dev/null'

kill $PC $I3 $XV 2>/dev/null; wait 2>/dev/null
if [ -s "$OUT/app.err" ]; then echo "--- app stderr"; tail -20 "$OUT/app.err"; fi
exit $fail
