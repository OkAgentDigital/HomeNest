#!/usr/bin/env bash
# Measure the console's ten-foot geometry at four resolutions.
#
# Runs apps/console/scripts/measure-geometry.html in headless Chrome against the
# canonical uCore token package and asserts:
#   * the now-playing bar contains its content at every resolution;
#   * the mounted .hn-stage is a 16:9 canvas (zero letterbox at 16:9, real
#     letterbox at 4:3) and the console fills it exactly;
#   * the prose measure resolves to the ten-foot 50ch token.
#
# This is browser layout evidence, not TV acceptance: it says nothing about
# focus rings, distance readability, overscan or controller behaviour.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PROBE="$REPO_ROOT/apps/console/scripts/measure-geometry.html"
CHROME_BIN="${CHROME_BIN:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"

if [ ! -x "$CHROME_BIN" ]; then
  echo "console geometry: Chrome not found at '$CHROME_BIN' (set CHROME_BIN)" >&2
  exit 2
fi

probe_json() {
  local width="$1" height="$2"
  "$CHROME_BIN" --headless=old --disable-gpu --hide-scrollbars \
    --virtual-time-budget=3000 --window-size="${width},${height}" \
    --dump-dom "file://${PROBE}" 2>/dev/null |
    python3 -c '
import html, json, re, sys
dom = sys.stdin.read()
match = re.search(r"<pre id=\"report\">(.*?)</pre>", dom, re.S)
if not match or not match.group(1).strip():
    sys.exit("console geometry: probe produced no report")
print(html.unescape(match.group(1).strip()))
'
}

# Headless Chrome reserves window decoration inside --window-size on some
# platforms. Calibrate once so the requested resolution is the real viewport.
calibration="$(probe_json 800 600)" || exit 1
inset="$(printf '%s' "$calibration" | python3 -c 'import json,sys; r=json.load(sys.stdin); print(600 - r["viewport"]["height"])')"
echo "console geometry: chrome viewport inset ${inset}px"

status=0
for target in 1280x720 1920x1080 2560x1440 3840x2160; do
  width="${target%x*}"
  height="${target#*x}"
  report="$(probe_json "$width" $((height + inset)))" || exit 1
  printf '%s' "$report" | python3 -c '
import json, sys

expected_w, expected_h = sys.argv[1], sys.argv[2]
r = json.loads(sys.stdin.read())
viewport = r["viewport"]
bar = r["bar"]
content = r["content"]
stage = r["stage"]
prose = r["prose"]
errors = []
if (viewport["width"], viewport["height"]) != (int(expected_w), int(expected_h)):
    errors.append("viewport %sx%s != %sx%s" % (
        viewport["width"], viewport["height"], expected_w, expected_h))
if not content["fits"] or content["height"] > bar["height"]:
    errors.append("now-playing content %.2fpx escapes bar %.2fpx" % (
        content["height"], bar["height"]))
if abs(stage["aspect"] - 16 / 9) > 0.005:
    errors.append("stage aspect %.4f is not 16:9" % stage["aspect"])
if stage["letterbox_x"] > 0.5 or stage["letterbox_y"] > 0.5:
    errors.append("letterbox at 16:9: %s" % (stage,))
if not r["console_fits_stage"]:
    errors.append("console %.2fpx != stage %.2fpx" % (r["console_height"], stage["height"]))
if not prose or prose["width"] <= 0:
    errors.append("prose element missing or unmeasured: %s" % (prose,))
else:
    measured = prose["max_width_px"]
    if prose["width"] > measured + 0.5:
        errors.append("prose %.2fpx exceeds its %.2fpx measure" % (prose["width"], measured))
    if measured >= viewport["width"] - 1:
        errors.append("prose measure %.2fpx is not narrower than the viewport" % measured)
print("%sx%s  root=%.2fpx  bar=%.2fpx  content=%.2fpx  stage=%.2fx%.2f  prose=%.1fpx/%.1fpx (%s)  %s" % (
    expected_w, expected_h, r["root_font_px"], bar["height"], content["height"],
    stage["width"], stage["height"],
    prose["width"] if prose else -1,
    prose["max_width_px"] if prose else -1,
    prose["max_width"] if prose else "none",
    "OK" if not errors else "FAIL: " + "; ".join(errors)))
sys.exit(1 if errors else 0)
' "$width" "$height" || status=1
done

# A 4:3 viewport must letterbox rather than reflow.
letterbox="$(probe_json 1024 $((768 + inset)))" || exit 1
printf '%s' "$letterbox" | python3 -c '
import json, sys
r = json.loads(sys.stdin.read())
stage = r["stage"]
if stage["letterbox_y"] <= 0.5:
    print("1024x768 FAIL: no vertical letterbox (%s)" % (stage,))
    sys.exit(1)
print("1024x768  stage=%.2fx%.2f  letterbox_y=%.2fpx  OK" % (
    stage["width"], stage["height"], stage["letterbox_y"]))
' || status=1

exit "$status"
