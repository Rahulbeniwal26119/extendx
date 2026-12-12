#!/bin/sh
# build: local .deb + signed APK + checksums; apk: signed APK only;
# verify: recheck the APK; publish: finish and publish the matching GitHub draft.
set -eu
cd "$(dirname "$0")"
VERSION=$(cat VERSION)
TAG="v$VERSION"
APK="dist/ExtendX-$VERSION.apk"

die() { echo "$*" >&2; exit 1; }

setup_java() {
    if [ -z "${JAVA_HOME:-}" ] && [ -d "$HOME/android-studio/jbr" ]; then
        JAVA_HOME="$HOME/android-studio/jbr"
        export JAVA_HOME
    fi
    if [ -n "${JAVA_HOME:-}" ]; then
        PATH="$JAVA_HOME/bin:$PATH"
        export PATH
    fi
}

find_apksigner() {
    if [ -n "${APKSIGNER:-}" ]; then
        [ -x "$APKSIGNER" ] || die "APKSIGNER must point to an executable."
        return
    fi
    if command -v apksigner >/dev/null 2>&1; then
        APKSIGNER=$(command -v apksigner)
        return
    fi
    sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
    if [ -z "$sdk" ] && [ -f android/local.properties ]; then
        sdk=$(sed -n 's/^sdk\.dir=//p' android/local.properties | tail -n 1)
    fi
    sdk="${sdk:-$HOME/Android/Sdk}"
    APKSIGNER=$(for tool in "$sdk"/build-tools/*/apksigner; do
        [ ! -x "$tool" ] || echo "$tool"
    done | sort -V | tail -n 1)
    [ -n "$APKSIGNER" ] || die "Install Android SDK Build Tools or set APKSIGNER."
}

verify_apk() {
    [ -f "$APK" ] || die "No $APK. Run ./release.sh apk first."
    setup_java
    find_apksigner
    certs=$("$APKSIGNER" verify --print-certs "$APK") || die "APK signature verification failed."
    if printf '%s\n' "$certs" | grep -iq 'certificate DN:.*CN=Android Debug'; then
        die "Refusing an APK signed with the Android debug key. See docs/SIGNING.md."
    fi
    echo "== APK signature verified"
    printf '%s\n' "$certs" | grep 'certificate SHA-256 digest:'
}

build_apk() {
    echo "== Android app"
    setup_java
    find_apksigner
    # Gradle checks the effective signing properties, including ~/.gradle settings.
    (cd android && ./gradlew checkReleaseSigning assembleRelease --console=plain -q)
    mkdir -p dist
    cp android/app/build/outputs/apk/release/app-release.apk "$APK"
    verify_apk
    echo "$(pwd)/$APK"
}

case "${1:-build}" in
build)
    echo "== Linux package"
    packaging/build-deb.sh
    build_apk
    arch=$(dpkg --print-architecture)
    (cd dist && sha256sum "extendx_${VERSION}_${arch}.deb" "ExtendX-$VERSION.apk" > SHA256SUMS)
    echo "== done: $(pwd)/dist"
    ;;
apk)
    build_apk
    ;;
verify)
    verify_apk
    ;;
publish)
    command -v gh >/dev/null 2>&1 || die "Install the GitHub CLI (gh) first."
    [ -z "$(git status --porcelain)" ] || die "Commit or remove local changes before publishing."
    tagged=$(git rev-parse "$TAG^{commit}" 2>/dev/null) || die "Create and push $TAG first."
    [ "$(git rev-parse HEAD)" = "$tagged" ] || die "Check out $TAG before publishing."
    draft=$(gh release view "$TAG" --json isDraft --jq .isDraft) || die "Wait for the Release workflow to draft $TAG."
    [ "$draft" = true ] || die "Release $TAG is already published; refusing to replace it."
    build_apk
    # Hash the exact draft package rather than any stale .deb in local dist/.
    publish_dir=$(mktemp -d dist/.publish.XXXXXX)
    trap 'rm -rf "$publish_dir"' EXIT
    trap 'exit 1' HUP INT TERM
    gh release download "$TAG" --pattern "extendx_${VERSION}_*.deb" --dir "$publish_dir"
    gh release download "$TAG" --pattern "ExtendX-Setup-$VERSION.exe" --dir "$publish_dir"
    (cd "$publish_dir" && sha256sum "extendx_${VERSION}"_*.deb "ExtendX-Setup-$VERSION.exe") \
        > dist/SHA256SUMS
    (cd dist && sha256sum "ExtendX-$VERSION.apk") >> dist/SHA256SUMS
    gh release upload "$TAG" "$APK" dist/SHA256SUMS --clobber
    gh release edit "$TAG" --draft=false
    echo "== published $TAG: $(gh release view "$TAG" --json url --jq .url)"
    ;;
*)
    echo "usage: $0 [build|apk|verify|publish]" >&2; exit 64 ;;
esac
