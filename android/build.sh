#!/usr/bin/env bash
# Build the small, dependency-free native client with the official Android SDK.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/.." && pwd)
sdk=${ANDROID_SDK_ROOT:-${ANDROID_HOME:-"$HOME/Library/Android/sdk"}}
tools="$sdk/build-tools/36.0.0"
platform="$sdk/platforms/android-36/android.jar"
java_home=${JAVA_HOME:-}
if [ -z "$java_home" ] && [ "$(uname -s)" = Darwin ]; then
  java_home=$(/usr/libexec/java_home -v 21)
fi
if [ -n "$java_home" ]; then export JAVA_HOME="$java_home"; export PATH="$JAVA_HOME/bin:$PATH"; fi
for required in "$tools/aapt2" "$tools/d8" "$tools/zipalign" "$tools/apksigner" "$platform"; do
  [ -e "$required" ] || { echo "Install Android SDK platform 36 and build-tools 36.0.0." >&2; exit 1; }
done
mkdir -p "$here/build"
work=$(mktemp -d "$here/build/.compile-XXXXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/res/drawable" "$work/generated" "$work/classes" "$work/dex" "$work/test"
cp -R "$here/src/main/res/." "$work/res/"
cp "$repo/src/ai_orchestrator/harness/web/icon-192.png" "$work/res/drawable/relay_icon.png"
"$tools/aapt2" compile --dir "$work/res" -o "$work/resources.zip"
"$tools/aapt2" link -I "$platform" --manifest "$here/src/main/AndroidManifest.xml" \
  --java "$work/generated" -o "$work/unsigned.apk" "$work/resources.zip"
javac -encoding UTF-8 -source 8 -target 8 -bootclasspath "$tools/core-lambda-stubs.jar:$platform" -d "$work/classes" \
  "$here/src/main/java/io/henriquegomes/relay/"*.java "$work/generated/io/henriquegomes/relay/R.java"
jar cf "$work/classes.jar" -C "$work/classes" .
"$tools/d8" --min-api 26 --lib "$platform" --output "$work/dex" "$work/classes.jar"
(cd "$work/dex" && zip -q -j "$work/unsigned.apk" classes*.dex)
"$tools/zipalign" -f 4 "$work/unsigned.apk" "$work/aligned.apk"

# Run the platform-independent URL, deep-link and notification identity tests.
javac -encoding UTF-8 -d "$work/test" \
  "$here/src/main/java/io/henriquegomes/relay/RelayOrigin.java" \
  "$here/src/main/java/io/henriquegomes/relay/RelayAlertIdentity.java" \
  "$here/tests/RelayOriginTest.java" "$here/tests/RelayAlertIdentityTest.java"
java -cp "$work/test" io.henriquegomes.relay.RelayOriginTest
java -cp "$work/test" io.henriquegomes.relay.RelayAlertIdentityTest

# Retain a single private signing identity for subsequent sideloaded updates.
# Never put the key or its password in the repository or the APK.
signing=${RELAY_ANDROID_SIGNING_DIR:-"$HOME/.local/share/relay-android"}
mkdir -p "$signing"
chmod 700 "$signing"
key="$signing/relay.p12"
password="$signing/password"
if [ ! -e "$key" ] && [ ! -e "$password" ]; then
  openssl rand -hex 32 > "$password"
  keytool -genkeypair -keystore "$key" -storetype PKCS12 -alias relay \
    -storepass:file "$password" -keypass:file "$password" -keyalg RSA -keysize 3072 \
    -validity 10000 -dname "CN=Relay Android"
fi
[ -f "$key" ] && [ -f "$password" ] && [ ! -L "$key" ] && [ ! -L "$password" ] || {
  echo "The existing signing identity is incomplete or invalid; restore it rather than replacing it." >&2
  exit 1
}
chmod 600 "$key" "$password"
"$tools/apksigner" sign --ks "$key" --ks-key-alias relay --ks-pass "file:$password" \
  --out "$work/Relay.apk" "$work/aligned.apk"
"$tools/apksigner" verify --verbose "$work/Relay.apk"
output=${1:-"$here/build/Relay.apk"}
mkdir -p "$(dirname "$output")"
cp "$work/Relay.apk" "$output"
printf 'Signed APK: %s\n' "$output"
