# Signing the Android app

Use your existing JKS to sign every release. The private key stays on your machine; only
the signed APK and its public certificate go into a release.

## Configure your existing key

Keep the JKS outside the repository. If you do not know its alias, run this command and
enter the keystore password at the prompt:

```bash
keytool -list -keystore /absolute/path/to/extendx-release.jks
```

Add the following entries to **`~/.gradle/gradle.properties`**, outside the project:

```properties
EXTENDX_KEYSTORE=/absolute/path/to/extendx-release.jks
EXTENDX_KEYSTORE_PASSWORD=your-keystore-password
EXTENDX_KEY_ALIAS=your-existing-key-alias
```

If the key entry has a different password, also set `EXTENDX_KEY_PASSWORD`. Otherwise it
defaults to the keystore password. Use an absolute path, with no quotes or `~`. This is a
Java properties file: backslashes introduce escapes, so a literal backslash in a password
must be written as `\\`. Environment variables with the same names are also supported;
Gradle properties take precedence.

Restrict access to the file:

```bash
chmod 600 ~/.gradle/gradle.properties
```

Do not put the JKS, passwords, or a real signing configuration into the repository or a
GitHub issue. Back up the key and passwords securely. The repository ignores common key
formats as an additional precaution.

## Build and verify

From the project root:

```bash
./release.sh apk
```

The script uses Gradle to sign the app, verifies it with Android SDK `apksigner`, and saves
`dist/ExtendX-<version>.apk`. It prints the public signing-certificate SHA-256 fingerprint.
Release builds fail when the key is missing, the alias is invalid, or the certificate is
an Android debug certificate. For development without a release key, use
`cd android && ./gradlew assembleDebug`.

To verify a previously built release again:

```bash
./release.sh verify
```

The script finds `apksigner` on `PATH`, in `ANDROID_HOME` / `ANDROID_SDK_ROOT`, in
`android/local.properties`, or in `~/Android/Sdk`. Set `APKSIGNER` to the full executable
path to select it explicitly. Set `JAVA_HOME` to your compatible JDK; on Linux the script
also recognizes an Android Studio runtime at `~/android-studio/jbr`.

You can inspect the public certificate directly:

```bash
"$ANDROID_HOME/build-tools/<installed-version>/apksigner" verify --verbose --print-certs \
    dist/ExtendX-<version>.apk
keytool -list -v -keystore /absolute/path/to/extendx-release.jks -alias your-existing-key-alias
```

Compare the APK's certificate SHA-256 fingerprint with the JKS entry's SHA256 fingerprint
(ignore colons and letter case). `apksigner verify` checks signature validity; matching the
fingerprints also confirms which key signed it. Certificate details are public and can be
read from any signed APK, so check that the certificate subject contains only information
you intend to distribute.

## Installing updates

Keep the application ID and signing key the same, and increase the version in `VERSION`
for each release. A release signed with another key cannot replace an installed APK in the
normal update flow. A debug build and a release build use different keys: switching between
them may require uninstalling the old app, which removes its local settings and pairing data.

Signing does not require uploading the JKS to GitHub. See [Releasing](RELEASING.md) for the
local-signing workflow.

References: [Android app signing](https://developer.android.com/studio/publish/app-signing)
and [apksigner](https://developer.android.com/tools/apksigner).
