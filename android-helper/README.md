# Android location stream

On MIUI and HyperOS, FakeGPS sends coordinates to a temporary Android process using the existing authorized ADB shell. No APK is installed. The process uses Android test providers, so positions remain marked as mock. It receives a line per fix, writes an acknowledgement after updating all three providers and exits on EOF or 15 seconds without input. Closing the process attempts to remove the providers. If USB is lost, reconnect and use Restore Real GPS to confirm removal.

The first fix and each new point are exact. Repeated fixes cycle within 0.112 m of the target, well inside the declared 3 m horizontal accuracy. Synthetic altitude (45 m), speed (0 m/s), bearing (0 degrees) and satellite count (9) are test values. Do not use them as physical measurements or for navigation.

## Rebuild

From the repository root, use JDK 17 and D8 from [Google R8 8.3.37](https://storage.googleapis.com/r8-releases/raw/8.3.37/r8.jar). The R8 jar used for this build has SHA-256 900dfbc649519969fc5a4c7520d6b7355338e565fa1249874e0190b8d61b1199.

    mkdir -p build/android
    javac --release 11 -d build/android android-helper/LocationStream.java
    java -cp r8.jar com.android.tools.r8.D8 --min-api 31 --output fakegps/location-stream.jar build/android/LocationStream.class

Keep the source and bundled dex jar together. PyInstaller collects the jar as data. Run the Android command tests and the frozen self-test after changes. On a real Xiaomi check fixed points, switching, GPX and cleanup. Device-level readback cannot establish the location displayed by an individual map app.
