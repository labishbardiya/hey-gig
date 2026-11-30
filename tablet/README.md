# Hey GIG for Android

## Install

Download `hey-gig-android.apk` from [Hey GIG Releases](https://github.com/labishbardiya/hey-gig/releases). Open the file on a device running Android 10 or newer. If Android prompts for permission to install from your browser or file manager, grant it for the installation.

The public APK includes the companion interface. It uses the access token and address of a running Hey GIG backend for live camera, voice, and document actions. See the [backend setup](../README.md) to run it on your computer.

- **USB** — Start the backend on your computer on port `18765`, connect your Android device with USB debugging enabled, and run `adb reverse tcp:18765 tcp:18765` on the computer. Use the app's default loopback address and enter the backend's access token.
- **Wi-Fi** — Open **Glasses connection → Backend address**, enter the HTTPS origin of the computer running Hey GIG, and enter its access token. Android must trust the HTTPS certificate for that address. For a private development CA, the per-machine build below can bundle the public CA certificate for that host.

If an existing development build uses a different signing key, Android requires removing it before installing the release build with the same package name. Removing the app resets its device-local backend settings. The backend's documents and activity live on the computer.

## Build

Install JDK 17, Android SDK Platform 34, and Build Tools 34.0.0. Set `JAVA_HOME` and `ANDROID_SDK_ROOT` if installed at custom locations.

Run `./tablet/build.sh` for the local development APK at `tablet/build/hey-gig.apk`. Set `GIG_TABLET_HOST` and `GIG_TABLET_CA` together to bundle a development backend address and its public CA certificate.

Run `./tablet/build.sh --release` for the signed, portable APK at `tablet/build/hey-gig-android.apk`. Set `GIG_TABLET_KEYSTORE` and `GIG_TABLET_STORE_PASSWORD` in the environment. Set `GIG_TABLET_KEY_PASSWORD` if the signing key uses its own password. The default signing alias is `heygig-release`. Keep the signing key and passwords outside the repository and retain the same key for future upgrades. The release mode rejects embedded backend and CA settings.

Maintainers can also use the **Signed Android APK** workflow. Set `ANDROID_KEYSTORE_BASE64` and `ANDROID_STORE_PASSWORD` as secrets in the `android-release` environment. Set `ANDROID_KEY_PASSWORD` only when needed. Run the workflow on the intended release commit, then attach the resulting APK and checksum to the GitHub release for that commit. The workflow only builds artifacts, so publishing is a separate step.
