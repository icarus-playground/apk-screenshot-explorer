#!/usr/bin/env bash
# Runs inside the android-emulator-runner step, while the emulator is up.
# Everything diagnostic must be written to $OUT here: after this step the
# emulator is gone and the upload step only sees files.
set -u

APK="${1:?usage: capture.sh <app.apk> <out-dir>}"
OUT="${2:?usage: capture.sh <app.apk> <out-dir>}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$OUT"

finish() {
  adb logcat -d -v threadtime > "$OUT/logcat.txt" 2>/dev/null || true
  adb shell dumpsys activity top > "$OUT/activity-top.txt" 2>/dev/null || true
}
trap finish EXIT

adb wait-for-device
timeout 120 bash -c 'until [ "$(adb shell getprop sys.boot_completed | tr -d "\r")" = 1 ]; do sleep 2; done' || true
adb shell input keyevent 82                       # unlock
adb shell svc power stayon true
adb shell settings put system font_scale 1.0
adb shell cmd uimode night no
adb shell settings put global window_animation_scale 0
adb shell settings put global transition_animation_scale 0
adb shell settings put global animator_duration_scale 0
if [ "${OFFLINE:-false}" = "true" ]; then
  adb shell svc wifi disable || true
  adb shell svc data disable || true
fi
adb shell getprop > "$OUT/getprop.txt" 2>/dev/null || true
adb shell getprop ro.product.cpu.abilist >> "$OUT/getprop.txt" 2>/dev/null || true

if [ "${USE_FIXTURE:-false}" = "true" ]; then
  bash "$ROOT/scripts/build_fixture.sh" "$APK" | tee "$OUT/fixture-build.txt" || exit 1
fi

# Full static recon now that the SDK (aapt2/apkanalyzer) is installed.
python3 "$ROOT/tools/apk_info.py" "$APK" --out "$OUT/apk-info.json" \
  | tee "$OUT/apk-info-summary.txt"

adb logcat -c || true
echo "installing $APK"
if ! adb install -r -g "$APK" > "$OUT/install.txt" 2>&1; then
  echo "install -g failed, retrying without permission grant" >> "$OUT/install.txt"
  if ! adb install -r "$APK" >> "$OUT/install.txt" 2>&1; then
    cat "$OUT/install.txt"
    exit 1
  fi
fi
cat "$OUT/install.txt"

ARGS=(--info "$OUT/apk-info.json" --out "$OUT"
      --max-actions "${MAX_ACTIONS:-120}"
      --max-screenshots "${MAX_SCREENSHOTS:-60}"
      --time-budget "${TIME_BUDGET:-600}")
[ "${DEEP_LINKS:-true}" = "true" ] && ARGS+=(--deep-links)
[ "${EXPORTED_ACTIVITIES:-false}" = "true" ] && ARGS+=(--exported-activities)

set +e
python3 "$ROOT/tools/explore.py" "${ARGS[@]}" 2>&1 | tee "$OUT/explore.log"
EXPLORE_STATUS=${PIPESTATUS[0]}
set -e

SHOTS=$(find "$OUT/screenshots" -name '*.png' 2>/dev/null | wc -l)
echo "screenshots captured: $SHOTS (explorer exit $EXPLORE_STATUS)"
if [ "$SHOTS" -eq 0 ]; then
  echo "::error::no screenshots captured"
  exit 1
fi
if [ "$EXPLORE_STATUS" -ne 0 ]; then
  echo "::warning::explorer exited $EXPLORE_STATUS but captured $SHOTS screenshots; see explore.log"
fi
exit 0
