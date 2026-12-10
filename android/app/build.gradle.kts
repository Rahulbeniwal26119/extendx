import java.security.KeyStore
import java.security.cert.X509Certificate

plugins {
    id("com.android.application") // AGP 9 compiles Kotlin itself (built-in Kotlin)
}

// One version for the whole project, from ../VERSION (e.g. 0.1.0 -> versionCode 100).
val extendxVersion = rootProject.file("../VERSION").readText().trim()
val extendxVersionCode = extendxVersion.split(".").map { it.toInt() }
    .let { (major, minor, patch) -> major * 10000 + minor * 100 + patch }

// Release signing key: from ~/.gradle/gradle.properties or environment variables (CI).
// Debug builds remain available without a release key.
fun signingProp(name: String): String? =
    providers.gradleProperty(name).orNull ?: providers.environmentVariable(name).orNull
val releaseKeystore = signingProp("EXTENDX_KEYSTORE")?.takeIf { it.isNotBlank() }

val checkReleaseSigning by tasks.registering {
    group = "verification"
    description = "Require a non-debug signing key before building a release."
    doLast {
        require(releaseKeystore != null) {
            "Set EXTENDX_KEYSTORE in ~/.gradle/gradle.properties (see docs/SIGNING.md)."
        }
        val password = signingProp("EXTENDX_KEYSTORE_PASSWORD")
        require(!password.isNullOrBlank()) { "Set EXTENDX_KEYSTORE_PASSWORD." }
        val keyFile = file(releaseKeystore)
        require(keyFile.isFile) { "The configured release keystore does not exist." }
        val alias = signingProp("EXTENDX_KEY_ALIAS") ?: "extendx"
        val store = KeyStore.getInstance(keyFile, password.toCharArray())
        val cert = store.getCertificate(alias) as? X509Certificate
        require(store.isKeyEntry(alias) && cert != null) {
            "EXTENDX_KEY_ALIAS must name a private-key entry in the keystore."
        }
        require(!cert.subjectX500Principal.name.contains("CN=Android Debug", ignoreCase = true)) {
            "A release must use your release key, not an Android debug certificate."
        }
    }
}

tasks.matching { it.name == "preReleaseBuild" }.configureEach {
    dependsOn(checkReleaseSigning)
}

android {
    namespace = "com.extendx.display"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.extendx.display"
        minSdk = 24
        targetSdk = 36
        versionCode = extendxVersionCode
        versionName = extendxVersion
    }

    signingConfigs {
        if (releaseKeystore != null) {
            create("release") {
                storeFile = file(releaseKeystore)
                storePassword = signingProp("EXTENDX_KEYSTORE_PASSWORD")
                keyAlias = signingProp("EXTENDX_KEY_ALIAS") ?: "extendx"
                keyPassword = signingProp("EXTENDX_KEY_PASSWORD") ?: signingProp("EXTENDX_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}
