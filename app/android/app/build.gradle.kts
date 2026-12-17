import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

// The Play upload key, from an untracked keystore.properties next to
// settings.gradle.kts (storeFile, storePassword, keyAlias, keyPassword), a symlink
// to ~/.googleplaystore/flyfun-weather-keystore.properties. Without it the release
// build is unsigned; see designs/android-play-release.md.
val uploadKey = rootProject.file("keystore.properties").takeIf { it.exists() }
    ?.let { f -> Properties().apply { f.inputStream().use(::load) } }

// The Firebase project's app config (FCM push), untracked like the upload key: download it
// from the Firebase console (project flyfun-weather-494e0) into this directory. Without it
// the app builds with push off (CI, other checkouts); a release build refuses to, so a Play
// upload can't ship without push. See designs/android-play-release.md.
val hasFirebaseConfig = file("google-services.json").exists()
if (hasFirebaseConfig) {
    apply(plugin = libs.plugins.google.services.get().pluginId)
} else {
    tasks.matching { it.name == "bundleRelease" || it.name == "assembleRelease" }.configureEach {
        doFirst {
            throw GradleException("app/google-services.json is missing: a release build would have no push")
        }
    }
}

android {
    namespace = "aero.flyfun.weather"
    compileSdk = 37

    defaultConfig {
        applicationId = "aero.flyfun.weather"
        minSdk = 31
        targetSdk = 36
        versionCode = 17
        versionName = "1.7.1"

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        // The flight-capture journey drives the live app against the devserver: run only by
        // scripts/capture/android.py (`am instrument -e class …`), never with the journeys.
        testInstrumentationRunnerArguments["notClass"] = "aero.flyfun.weather.journeys.FlightCaptureJourney"
    }

    signingConfigs {
        if (uploadKey != null) {
            create("upload") {
                storeFile = rootProject.file(uploadKey.getProperty("storeFile"))
                storePassword = uploadKey.getProperty("storePassword")
                keyAlias = uploadKey.getProperty("keyAlias")
                keyPassword = uploadKey.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            // R8: Play flags a release with 0% obfuscation. Rules in proguard-rules.pro;
            // mapping.txt goes up with the bundle so Play deobfuscates crash stacks.
            isMinifyEnabled = true
            isShrinkResources = true
            if (uploadKey != null) signingConfig = signingConfigs.getByName("upload")
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }

    // The mock API fixtures shared with iOS (#895): app/fixtures/api/*.json, read from the
    // classpath as `api/<name>.json` by FixtureFiles in the app, androidTest and JVM unit tests.
    // Main, not debug: the login screen's demo mode serves them in release too.
    sourceSets {
        getByName("main") {
            resources.srcDir("../../fixtures")
        }
        // The store-screenshot showcase (app/fixtures/showcase/*.json) rides in the test APK only,
        // as assets: ShowcaseScreenshotJourney copies it into the app's files dir and passes the
        // paths as launch extras, so neither the debug nor the release app carries it.
        getByName("androidTest") {
            assets.srcDir("../../fixtures/showcase")
        }
    }

    packaging {
        resources {
            // Only api/ is the app's: the live-scenario ticks and the App Store showcase in the
            // same folder are test data for the iOS journeys and the Python suite.
            excludes += listOf("/live-scenarios/**", "/showcase/**", "/README.md")
        }
    }
}

dependencies {
    implementation(project(":flyfun-common"))
    implementation(project(":rzflight"))
    implementation(project(":rzskewt"))

    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(libs.androidx.lifecycle.viewmodel.ktx)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.activity.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.ui)
    implementation(libs.androidx.ui.graphics)
    implementation(libs.androidx.ui.tooling.preview)
    implementation(libs.androidx.material3)
    implementation(libs.androidx.material.icons.extended)
    implementation(libs.androidx.material3.adaptive)
    implementation(libs.androidx.material3.adaptive.layout)
    implementation(libs.androidx.material3.adaptive.navigation)
    implementation(libs.androidx.navigation.compose)
    implementation(libs.androidx.datastore.preferences)
    implementation(libs.androidx.browser)
    // In-app rating prompt (ReviewPromptStore).
    implementation(libs.play.review)
    implementation(libs.androidx.fragment)
    implementation(libs.kotlinx.coroutines.android)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.okhttp)
    implementation(libs.okhttp.sse)
    implementation(libs.coil.compose)
    implementation(platform(libs.firebase.bom))
    implementation(libs.firebase.messaging)

    debugImplementation(libs.androidx.ui.tooling)
    debugImplementation(libs.androidx.ui.test.manifest)

    androidTestImplementation(platform(libs.androidx.compose.bom))
    androidTestImplementation(libs.androidx.ui.test.junit4)
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestImplementation(libs.androidx.test.ext.junit)
    // Compose ui-test pulls espresso-core 3.5.0, which calls InputManager.getInstance — gone on
    // API 35+, so every journey failed in onIdle on a current emulator. 3.7.0 is the first fix.
    androidTestImplementation(libs.androidx.espresso.core)

    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)
    testImplementation(libs.okhttp.mockwebserver)
}
