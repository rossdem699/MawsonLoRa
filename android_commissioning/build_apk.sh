#!/usr/bin/env bash
set -euo pipefail

SDK="/home/ross/Android/Sdk"
BT="$SDK/build-tools/35.0.0"
PLATFORM="$SDK/platforms/android-35/android.jar"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD="$DIR/build"

rm -rf "$BUILD"
mkdir -p "$BUILD/gen" "$BUILD/classes" "$BUILD/dex" "$BUILD/res_compiled"

echo "[1/5] Compiling & linking resources + manifest with aapt2..."
"$BT/aapt2" compile --dir "$DIR/res" -o "$BUILD/res_compiled/resources.zip"
"$BT/aapt2" link \
  -I "$PLATFORM" \
  --manifest "$DIR/AndroidManifest.xml" \
  --java "$BUILD/gen" \
  -o "$BUILD/app-unaligned.apk" \
  "$BUILD/res_compiled/resources.zip"

echo "[2/5] Compiling Java sources (JDK 17 -> Java 11 bytecode)..."
javac -source 11 -target 11 \
  -classpath "$PLATFORM" \
  -d "$BUILD/classes" \
  "$DIR/src/au/gov/aad/mawsonlora/MainActivity.java" \
  "$BUILD/gen/au/gov/aad/mawsonlora/R.java"

echo "[3/5] Converting bytecode to DEX with d8..."
"$BT/d8" --min-api 29 --lib "$PLATFORM" --output "$BUILD/dex" \
  $(find "$BUILD/classes" -name "*.class")

echo "[4/5] Packaging & zipaligning APK..."
cp "$BUILD/dex/classes.dex" "$BUILD/classes.dex"
(cd "$BUILD" && zip -q -u app-unaligned.apk classes.dex)
"$BT/zipalign" -f 4 "$BUILD/app-unaligned.apk" "$BUILD/app-aligned.apk"

echo "[5/5] Signing debug APK..."
KEYSTORE="$HOME/.android/debug.keystore"
KEYTOOL="$(dirname "$(readlink -f "$(which java)")")/keytool"
if [[ ! -f "$KEYSTORE" ]]; then
  mkdir -p "$HOME/.android"
  "$KEYTOOL" -genkey -v -keystore "$KEYSTORE" -storepass android -alias androiddebugkey \
    -keypass android -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=MawsonLoRa,O=AAD,C=AU" >/dev/null 2>&1
fi
"$BT/apksigner" sign --ks "$KEYSTORE" --ks-pass pass:android --key-pass pass:android \
  --out "$DIR/MawsonLoRaField.apk" "$BUILD/app-aligned.apk"

ls -lh "$DIR/MawsonLoRaField.apk"
echo "BUILD SUCCESS: $DIR/MawsonLoRaField.apk"
