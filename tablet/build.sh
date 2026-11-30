#!/bin/sh
set -eu
cd "$(dirname "$0")"
case "${1:-}" in
    '') release=false ;;
    --release) release=true; shift ;;
    *) printf '%s\n' 'Usage: tablet/build.sh [--release]' >&2; exit 2 ;;
esac
if [ "$#" -ne 0 ]; then
    printf '%s\n' 'Usage: tablet/build.sh [--release]' >&2
    exit 2
fi
if [ "$release" = true ]; then
    if [ -n "${GIG_TABLET_CA:-}${GIG_TABLET_HOST:-}" ]; then
        printf '%s\n' 'Release APKs cannot embed a private backend or CA.' >&2
        exit 2
    fi
    key="${GIG_TABLET_KEYSTORE:?Set the release keystore path}"
    test -f "$key"
    : "${GIG_TABLET_STORE_PASSWORD:?Set the release keystore password}"
    GIG_TABLET_KEY_PASSWORD="${GIG_TABLET_KEY_PASSWORD:-$GIG_TABLET_STORE_PASSWORD}"
    export GIG_TABLET_STORE_PASSWORD GIG_TABLET_KEY_PASSWORD
    output=build/hey-gig-android.apk
else
    output=build/hey-gig.apk
fi
sdk="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-/opt/homebrew/share/android-commandlinetools}}"
if [ -z "${JAVA_HOME:-}" ] && [ "$(uname -s)" = Darwin ]; then
    if ! JAVA_HOME=$(/usr/libexec/java_home -v 17 2>/dev/null); then
        brew_jdk=$(brew --prefix openjdk@17 2>/dev/null || true)
        jdk="$brew_jdk/libexec/openjdk.jdk/Contents/Home"
        if [ ! -x "$jdk/bin/javac" ]; then
            printf '%s\n' 'Install JDK 17 or set JAVA_HOME.' >&2
            exit 2
        fi
        JAVA_HOME="$jdk"
    fi
    export JAVA_HOME
fi
java_bin="${JAVA_HOME:+$JAVA_HOME/bin/}"
tools="$sdk/build-tools/34.0.0"
android="$sdk/platforms/android-34/android.jar"
build="$(mktemp -d)"
trap 'rm -rf "$build"' EXIT
mkdir -p "$build/classes" "$build/dex" "$build/res/xml" "$build/assets" build
cp ../gig/hud.html "$build/assets/companion.html"
cp ../gig/vendor/markdown-it.min.js ../gig/vendor/markdown-it.LICENSE "$build/assets/"
cp ../gig/vendor/katex.min.js ../gig/vendor/mhchem.min.js ../gig/vendor/katex.LICENSE \
    ../gig/math_markdown.js "$build/assets/"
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
"${java_bin}javac" --release 8 -classpath "$android" -d "$build/classes" src/org/heygig/companion/*.java
"${java_bin}jar" cf "$build/classes.jar" -C "$build/classes" .
"$tools/d8" --lib "$android" --min-api 29 --output "$build/dex" "$build/classes.jar"
"$tools/aapt2" link -I "$android" --manifest AndroidManifest.xml -A "$build/assets" -o "$build/base.apk" "$build/resources.zip"
(cd "$build/dex" && zip -q "$build/base.apk" classes.dex)
"$tools/zipalign" -f 4 "$build/base.apk" "$build/aligned.apk"
if [ "$release" = true ]; then
    "$tools/apksigner" sign --ks "$key" --ks-key-alias "${GIG_TABLET_KEY_ALIAS:-heygig-release}" \
      --ks-pass env:GIG_TABLET_STORE_PASSWORD --key-pass env:GIG_TABLET_KEY_PASSWORD \
      --out "$build/signed.apk" "$build/aligned.apk"
else
    key="$HOME/.android/hey-gig-debug.keystore"
    if [ ! -f "$key" ]; then
        mkdir -p "$HOME/.android"
        "${java_bin}keytool" -genkeypair -keystore "$key" -storepass android -keypass android \
          -alias heygig -keyalg RSA -keysize 2048 -validity 10000 -dname 'CN=Hey GIG Development'
    fi
    "$tools/apksigner" sign --ks "$key" --ks-pass pass:android --out "$build/signed.apk" "$build/aligned.apk"
fi
"$tools/apksigner" verify "$build/signed.apk"
mv "$build/signed.apk" "$output"
printf '%s\n' "$PWD/$output"
