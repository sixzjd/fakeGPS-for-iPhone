# FakeGPS v6.2.6 - iPhone Virtual Location Tool

[中文](README.md) · **English**

FakeGPS lets you set a virtual location on your iPhone over USB from macOS or Windows. You don’t need to jailbreak your iPhone or set up a development environment.

![macOS](https://img.shields.io/badge/macOS-FakeGPS.app-blue?logo=apple) ![Windows](https://img.shields.io/badge/Windows-FakeGPS.exe-blue?logo=windows) ![License](https://img.shields.io/badge/license-MIT-green)

## Features

- **Virtual location** — Select a point on the map, enter coordinates, or use a preset. You can preview how a location appears in a check-in or social post. Individual apps may reject simulated locations.
- **Interactive map** — The desktop app uses pywebview and Leaflet with AMap and global map tiles. Search for a place and choose a result from the list.
- **GPX playback** — Play tracks, routes, and waypoints. FakeGPS uses timestamps first, then recorded speed. If neither is available, it uses the fallback speed, which defaults to 5 km/h.
- **Coordinate conversion** — FakeGPS converts between AMap's GCJ-02 coordinates and WGS-84 GPS coordinates.
- **Update checks** — Check GitHub Releases at startup or manually under **Settings → General**. You can disable automatic checks and choose when to download an update.
- **Restore Real GPS** — Stop simulation and let the phone resume normal positioning. Keep USB connected until the stop command has been sent.
- **Desktop support** — macOS uses WebKit. Windows uses Edge WebView2.
- **Android support (beta)** — On Android 12 and later, FakeGPS uses the Android test provider through adb. No phone app is required.

## Download and installation

### GitHub Releases

Download the latest installer from [GitHub Releases](https://github.com/sixzjd/fakeGPS-for-iPhone/releases/latest). The packaged apps include their dependencies, so you do not need Python.

| Platform | File | Installation |
| --- | --- | --- |
| macOS | `FakeGPS-macOS.dmg` | Open the disk image and drag FakeGPS into Applications. |
| Windows | `FakeGPS-Windows-Setup.exe` | Run the installer and choose the destination folder. |

> **First launch**
>
> Only proceed if you downloaded FakeGPS from this project’s GitHub Releases page or official website and trust the file.
>
> **Windows** — If SmartScreen displays “Windows protected your PC,” select **More info → Run anyway**.
>
> **macOS** — If macOS can’t verify the developer, open **System Settings → Privacy & Security**. Scroll down to **Security**, click **Open Anyway** next to FakeGPS, and confirm.

### Official website

Both installers are also available at [fakegps.sixzjd.sbs](https://fakegps.sixzjd.sbs).

### Run from source

```bash
git clone https://github.com/sixzjd/fakeGPS-for-iPhone.git
cd fakeGPS-for-iPhone
pip install -r requirements.txt
python run_gui.py
```

## Device setup

### iPhone

1. Connect the iPhone using a USB cable that supports data transfer.
2. Tap **Trust** when the iPhone asks whether to trust the computer, then enter your passcode.
3. On iOS 16 or later, enable **Settings → Privacy & Security → Developer Mode**.
4. On iOS 17 or later, the computer may ask for administrator approval the first time FakeGPS starts the `tunneld` service.

On iOS 15 and 16, FakeGPS uses Apple's location simulation service without administrator privileges. On first use, it downloads a matching developer disk image (about 10 MB) from GitHub and caches it on the computer.

### Android and Xiaomi HyperOS (beta)

- Use Android 12 or later. Older versions lack the interface this project uses.
- Enable **USB debugging** in Developer options. Connect the phone and approve the USB debugging prompt.
- On Xiaomi MIUI and HyperOS, also enable **USB debugging (Security settings)**. Compatibility on Xiaomi hardware remains unverified.
- The installers include adb. If you set `FAKEGPS_ADB`, FakeGPS uses that executable first.

## Using FakeGPS

1. Launch FakeGPS and check the selected device. If you connected the phone after opening the app, click the refresh button beside the device name.
2. Click the map or search for a place. To type coordinates, double-click the coordinates at the bottom left. Enter WGS-84 latitude first, then longitude. Both `39.9073, 116.391215` and `39°54′26.3″N 116°23′28.4″E` are accepted.
3. Click **Select on map** to preview typed coordinates. Click **Set Location** to apply the point to the phone. **Quick Places** buttons apply the location immediately.
4. For a route, click **Browse**, select a GPX file, then click **Play GPX**. By default, the phone stays at the last point when playback ends.
5. Click **Restore Real GPS** to stop playback and simulation. Check the phone's map for a fresh location before disconnecting.

Switching devices keeps each phone at its own simulated location. Setting a point or restoring real GPS affects only the selected phone. Stop GPX playback before switching.

## Quick Places

| Place | Latitude (WGS-84) | Longitude (WGS-84) |
| --- | ---: | ---: |
| Tiananmen, Beijing | 39.9073 | 116.391215 |
| Beijing CBD | 39.90775 | 116.455672 |
| Bird’s Nest, Beijing | 39.991497 | 116.390159 |
| The Bund, Shanghai | 31.240807 | 121.485998 |
| Canton Tower, Guangzhou | 23.109 | 113.319111 |
| Eiffel Tower, Paris | 48.8584 | 2.2945 |
| Times Square, New York | 40.7580 | -73.9855 |
| Tokyo Tower | 35.6586 | 139.7454 |
| Big Ben, London | 51.5007 | -0.1246 |
| Colosseum, Rome | 41.8902 | 12.4922 |

## Settings

Click the gear in the upper-right corner or press **Command + comma** on macOS. The interface uses a dark theme.

- **General** — Follow the system language or choose Simplified Chinese or English. Manage startup update checks, location restoration on exit, and whether to remember the map view.
- **Map & search** — Choose the map source, coordinate display format, starting city, and AMap key. Auto mode uses a global overview and switches to local detail where available.
- **GPX playback** — Set the fallback speed in km/h, follow playback on the map, and choose whether to hold the last point or restore GPS at the end.
- **Data & service** — Clear individual caches or confirm a full cleanup. Clearing all caches removes the saved AMap key, cached map data, saved view, current search, GPX path, and app logs. It preserves preferences, original GPX files, and device pairing. Resetting preferences preserves the key.
- **About** — View the version, release notes, and project links.

## Optional AMap search

1. Sign in to the [AMap developer console](https://console.amap.com/dev/key/app).
2. Create an application and copy a **Web Service** API key.
3. Under **Settings → Map & search**, enter the key, click **Test**, then **Save**.

You can select a point or type coordinates without an AMap key.

## Windows notes

Install [Apple Devices](https://apps.microsoft.com/store/detail/apple-devices/9NP83LWLPZ9K) to connect an iPhone. The iOS 17+ tunnel service requires administrator privileges.

## Technology

| Component | Role |
| --- | --- |
| [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) | iOS communication over USB and the tunnel service |
| [pywebview](https://pywebview.flowrl.com/) | Native WebKit and Edge WebView2 windows |
| [Leaflet](https://leafletjs.com/) | Interactive map rendering |
| [AMap](https://www.amap.com/) | Map tiles and place search |
| [PyInstaller](https://pyinstaller.org/) | Standalone desktop builds |

## Build

After installing the source dependencies, run the following commands from the repository root.

```bash
pip install pyinstaller
pyinstaller packaging/fakegps.spec --clean -y
```

The output is `dist/FakeGPS.app` on macOS and `dist/FakeGPS/` on Windows. To bundle adb locally, extract the appropriate [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools) into `vendor/platform-tools/` before building. GitHub Actions downloads these tools automatically.

Pushes to `main` and pull requests trigger version checks, tests, and builds for both platforms. To prepare a release, run the CI workflow manually on `main` with the version from `fakegps/__init__.py`. Once both installers pass testing and SHA-256 verification, the workflow creates a draft for device testing before publication.

## FAQ

### Do I need a jailbreak or Xcode?

No. FakeGPS communicates with iPhones running iOS 15 or later over USB. You do not need to install an app on the iPhone.

### Can apps detect a simulated location?

Yes. On iOS 15 and later, apps can check [`isSimulatedBySoftware`](https://developer.apple.com/documentation/corelocation/cllocationsourceinformation/issimulatedbysoftware). On Android 12 and later, they can check [`Location.isMock()`](https://developer.android.com/reference/android/location/Location#isMock()). Each app decides whether to check the flag and whether to accept the location.

### Why does Maps still show the simulated location after I stop?

The stop command can complete before the phone reports a new location. In Apple Maps, tap the location arrow to recenter. A wide blue circle indicates that the position is still approximate. See [Apple's guide to Location Services](https://support.apple.com/en-us/102515).

### Does FakeGPS support HarmonyOS?

HarmonyOS 2–4 may work on devices that expose the required Android interfaces. Compatibility is unconfirmed. HarmonyOS NEXT is unsupported.

## Disclaimer

FakeGPS is intended for learning and research. Follow applicable laws and the rules of the services you use. You are responsible for how you use the software.

## License

[MIT](LICENSE)
