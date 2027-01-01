#!/usr/bin/env bash
# Build the fixture APK with SDK build-tools only (no Gradle): javac + d8 +
# aapt2 link + zipalign + apksigner. Deterministic smoke-test target for the
# explorer; contains onboarding, a form, tabs, a scrollable list, a dialog,
# and destructive buttons the explorer must never tap.
set -euo pipefail

OUT_APK="${1:?usage: build_fixture.sh <output.apk>}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}}"
BUILD_TOOLS="$(ls -d "$SDK"/build-tools/* | sort -V | tail -1)"
ANDROID_JAR="$(ls "$SDK"/platforms/android-*/android.jar | sort -V | tail -1)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

echo "build-tools: $BUILD_TOOLS"
echo "android.jar: $ANDROID_JAR"

mkdir -p "$WORK/classes" "$WORK/dex"
find "$ROOT/fixture/src" -name '*.java' > "$WORK/sources.txt"
javac -source 8 -target 8 -bootclasspath "$ANDROID_JAR" \
  -d "$WORK/classes" @"$WORK/sources.txt" 2>/dev/null || \
javac --release 8 -cp "$ANDROID_JAR" -d "$WORK/classes" @"$WORK/sources.txt"

"$BUILD_TOOLS/d8" --lib "$ANDROID_JAR" --min-api 26 \
  --output "$WORK/dex" $(find "$WORK/classes" -name '*.class')

"$BUILD_TOOLS/aapt2" link -o "$WORK/unsigned.apk" -I "$ANDROID_JAR" \
  --manifest "$ROOT/fixture/AndroidManifest.xml" \
  --min-sdk-version 26 --target-sdk-version 35

(cd "$WORK/dex" && zip -q "$WORK/unsigned.apk" classes.dex)
"$BUILD_TOOLS/zipalign" -f 4 "$WORK/unsigned.apk" "$WORK/aligned.apk"

if [ ! -f "$WORK/debug.keystore" ]; then
  keytool -genkeypair -keystore "$WORK/debug.keystore" -storepass android \
    -keypass android -alias androiddebugkey -keyalg RSA -keysize 2048 \
    -validity 10000 -dname "CN=Android Debug,O=Android,C=US" >/dev/null 2>&1
fi
mkdir -p "$(dirname "$OUT_APK")"
"$BUILD_TOOLS/apksigner" sign --ks "$WORK/debug.keystore" \
  --ks-pass pass:android --key-pass pass:android \
  --out "$OUT_APK" "$WORK/aligned.apk"
echo "fixture APK: $OUT_APK ($(stat -c%s "$OUT_APK") bytes)"
