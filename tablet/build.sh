#!/bin/sh
set -eu
cd "$(dirname "$0")"
sdk="${ANDROID_SDK_ROOT:-/opt/homebrew/share/android-commandlinetools}"
java_bin="${JAVA_HOME:-/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home}/bin"
export JAVA_HOME="${java_bin%/bin}"
tools="$sdk/build-tools/34.0.0"
android="$sdk/platforms/android-34/android.jar"
build="$(mktemp -d)"
trap 'rm -rf "$build"' EXIT
mkdir -p "$build/classes" "$build/dex" "$build/res/xml" "$build/assets" build
cp ../gig/hud.html "$build/assets/companion.html"
if [ -n "${GIG_TABLET_CA:-}" ] || [ -n "${GIG_TABLET_HOST:-}" ]; then
    test -f "${GIG_TABLET_CA:?Missing tablet CA certificate}"
    printf '%s' "${GIG_TABLET_HOST:?Missing tablet hostname}" |
      LC_ALL=C grep -Eq '^[A-Za-z0-9][A-Za-z0-9.-]*$'
    mkdir -p "$build/res/raw"
    cp "$GIG_TABLET_CA" "$build/res/raw/tablet_ca.pem"
    printf 'https://%s:%s' "$GIG_TABLET_HOST" "${GIG_TABLET_PORT:-18766}" > "$build/assets/backend.txt"
    trust="<domain-config><domain>$GIG_TABLET_HOST</domain><trust-anchors><certificates src='@raw/tablet_ca'/><certificates src='system'/></trust-anchors></domain-config>"
else
    trust=""
fi
cat > "$build/res/xml/network_security.xml" <<EOF
<network-security-config>
  <base-config cleartextTrafficPermitted="false"/>
  <domain-config cleartextTrafficPermitted="true"><domain>127.0.0.1</domain></domain-config>
  $trust
</network-security-config>
EOF
"$tools/aapt2" compile --dir "$build/res" -o "$build/resources.zip"
"$java_bin/javac" --release 8 -classpath "$android" -d "$build/classes" src/org/heygig/companion/MainActivity.java
"$java_bin/jar" cf "$build/classes.jar" -C "$build/classes" .
"$tools/d8" --lib "$android" --min-api 29 --output "$build/dex" "$build/classes.jar"
"$tools/aapt2" link -I "$android" --manifest AndroidManifest.xml -A "$build/assets" -o "$build/base.apk" "$build/resources.zip"
(cd "$build/dex" && zip -q "$build/base.apk" classes.dex)
"$tools/zipalign" -f 4 "$build/base.apk" "$build/aligned.apk"
key="$HOME/.android/hey-gig-debug.keystore"
if [ ! -f "$key" ]; then
    "$java_bin/keytool" -genkeypair -keystore "$key" -storepass android -keypass android \
      -alias heygig -keyalg RSA -keysize 2048 -validity 10000 -dname 'CN=Hey GIG Development'
fi
"$tools/apksigner" sign --ks "$key" --ks-pass pass:android --out build/hey-gig.apk "$build/aligned.apk"
"$tools/apksigner" verify build/hey-gig.apk
