#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
SDK="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-$HOME/Android/Sdk}}"
BT="$SDK/build-tools/34.0.0"
ANDROID_JAR="$SDK/platforms/android-34/android.jar"
API="$ROOT/../libs/api-82.jar"
KS="$ROOT/debug.keystore"

if [ ! -f "$ANDROID_JAR" ]; then
  echo "Missing android.jar: $ANDROID_JAR" >&2
  exit 1
fi
if [ ! -f "$API" ]; then
  echo "Missing XposedBridge API jar: $API" >&2
  exit 1
fi

if [ ! -f "$KS" ]; then
  echo "== Generating local debug keystore =="
  keytool -genkeypair -v -keystore "$KS" -storepass android -keypass android \
    -alias shuzhi -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=ShuzhiTracker, OU=OpenSource, O=Local, L=Local, ST=Local, C=CN"
fi

rm -rf "$ROOT/out"
mkdir -p "$ROOT/out/classes"

echo "== javac =="
javac -source 8 -target 8 -nowarn -encoding UTF-8 -bootclasspath "$ANDROID_JAR" \
  -cp "$API" -d "$ROOT/out/classes" \
  "$ROOT/src/com/shuzhi/tracker/MainActivity.java" \
  "$ROOT/src/com/shuzhi/tracker/OverlayService.java" \
  "$ROOT/src/com/shuzhi/bfix/HookMain.java" \
  "$ROOT/src/com/shuzhi/bfix/TrackHook.java" \
  "$ROOT/src/com/shuzhi/bfix/NetHook.java"

echo "== d8 =="
jar cf "$ROOT/out/classes.jar" -C "$ROOT/out/classes" .
"$BT/d8" --lib "$ANDROID_JAR" --min-api 26 --output "$ROOT/out" "$ROOT/out/classes.jar"

echo "== aapt2 link =="
"$BT/aapt2" link -o "$ROOT/out/base.apk" -I "$ANDROID_JAR" \
  --manifest "$ROOT/AndroidManifest.xml" -A "$ROOT/assets" --auto-add-overlay

echo "== add dex =="
python3 "$ROOT/adddex.py"

echo "== align + sign =="
"$BT/zipalign" -f 4 "$ROOT/out/unsigned.apk" "$ROOT/out/aligned.apk"
"$BT/apksigner" sign --ks "$KS" --ks-pass pass:android --key-pass pass:android \
  --ks-key-alias shuzhi --out "$ROOT/out/shuzhi-tracker.apk" "$ROOT/out/aligned.apk"

ls -lh "$ROOT/out/shuzhi-tracker.apk"
