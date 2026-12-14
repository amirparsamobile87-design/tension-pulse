#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
: "${ANDROID_HOME:?Set ANDROID_HOME}"
bt=${BUILD_TOOLS:-"$ANDROID_HOME/build-tools/35.0.0"}
jar=${ANDROID_JAR:-"$ANDROID_HOME/platforms/android-35/android.jar"}
tmp=$(mktemp -d)
mkdir -p "$tmp/classes" "$tmp/dex"
sed "s|__PORTAL__|${PULSE_PORTAL:-}|" PulseActivity.java > "$tmp/PulseActivity.java"
java com.sun.tools.javac.Main -source 8 -target 8 -encoding UTF-8 -bootclasspath "$bt/core-lambda-stubs.jar:$jar" -d "$tmp/classes" "$tmp/PulseActivity.java"
"$bt/d8" --min-api 26 --lib "$jar" --output "$tmp/dex" "$tmp"/classes/app/tensionpulse/mobile/*.class
"$bt/aapt" package -f -M AndroidManifest.xml -S res -I "$jar" -F "$tmp/base.apk"
(cd "$tmp/dex" && zip -q "$tmp/base.apk" classes.dex)
"$bt/zipalign" -f -p 4 "$tmp/base.apk" "$tmp/aligned.apk"
if [ ! -f "$ANDROID_HOME/pulse-debug.jks" ]; then
 keytool -genkeypair -keystore "$ANDROID_HOME/pulse-debug.jks" -storepass android -keypass android -alias debug -keyalg RSA -keysize 2048 -validity 3650 -dname "CN=Pulse Test"
fi
"$bt/apksigner" sign --ks "$ANDROID_HOME/pulse-debug.jks" --ks-pass pass:android --out "$tmp/Pulse.apk" "$tmp/aligned.apk"
"$bt/apksigner" verify --verbose "$tmp/Pulse.apk"
cp "$tmp/Pulse.apk" "${APK_OUT:-Pulse.apk}"
