"""Android / HyperOS location mocking, driven entirely from the host over adb.

On HyperOS a temporary dex runs through app_process under the shell UID.
No APK is installed. The dex is unlinked once the receiver is ready.
  In AOSP's
``frameworks/base`` ``LocationManagerService.addTestProvider`` the only gate is
the ``android:mock_location`` AppOps mode for the calling uid, and the shell uid
(2000) can be granted that mode on retail *user* builds, so the test-provider
shell API is enough.  Those ``cmd location providers`` verbs were added in
Android 12 (API 31); older releases need a device-side mock app, so they are
rejected here instead of half-working.

Two behaviours that look like bugs until you know why:

* Both ``gps`` and ``network`` are always driven together.  Mocking only
  ``gps`` leaves the real network provider feeding live fixes into Play
  Services' fused location, and the reported position then flaps.
* The location is re-pushed at 1 Hz forever.  A single injected fix goes stale
  because consumers filter on elapsed realtime -- every existing
  implementation of this (Appium's settings app, scrcpy-style helpers, the
  open-source mock apps) re-pushes for the same reason.
"""

import os
import queue
import secrets
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

from .gpx import playback_points

# See the module docstring: mocking only gps lets real fixes leak through
# fused location.
PROVIDERS = ("gps", "network")


def providers_for(adb):
    # HyperOS keeps a separate, sometimes stale fused fix.
    return PROVIDERS + ("fused",) if is_miui(adb) else PROVIDERS


def matching_providers(adb, target):
    """Read current fixes only. Never retain the dump or log real coordinates."""
    try:
        dump = adb.shell(["dumpsys", "location"], timeout=5, check=False)
    except AndroidError:
        return None
    # Passive caches the last fix received from *another* provider, even
    # after that provider has been removed. Only count a provider's own fix.
    section = None
    fixes = []
    for line in dump.splitlines():
        header = re.match(r"^\s*(\w+) provider\b", line)
        if header:
            section = header[1]
            continue
        fix = re.match(r"^\s*last location=Location\[(gps|network|fused) "
                       r"(-?\d+\.\d+),\s*(-?\d+\.\d+)(.*)", line)
        if fix and fix[1] == section:
            fixes.append(fix.groups())
    if not fixes:
        return None
    return {name for name, lat, lon, tail in fixes
            if re.search(r"\bmock\b", tail)
            and abs(float(lat) - target[0]) < 0.00001
            and abs(float(lon) - target[1]) < 0.00001}


INJECT_INTERVAL_S = 1.0

# Some firmware (Samsung, observed in the field) tears the test provider down
# while a mock run is in progress, so registration is redone periodically.
REARM_EVERY_TICKS = 10

# ``--time`` is deliberately never passed.  Samsung's PositionManager silently
# discards mock fixes whose timestamp disagrees with the device clock ("ignore
# mock location for time validation"), and the host clock is not the device
# clock.  Accuracy is the only extra field set; it is what consumers read.
ACCURACY_M = "3"

MIN_TEST_PROVIDER_API = 31

# adb exits 0 even when the command *inside* `adb shell` failed, so the return
# code alone would turn every device-side refusal into a silent success.
_SHELL_ERROR = re.compile(
    r"Exception|SecurityException|Permission denial|Permission denied"
    r"|inaccessible or not found|Unknown command|No shell command|ERROR:", re.I
)


class AndroidError(RuntimeError):
    """An Android operation the device refused, or that could not be started."""


# MIUI and HyperOS refuse adb's AppOps/settings writes until Developer options
# > "USB debugging (Security settings)" is on, and the refusal is a bare
# "Permission Denial ... from uid 2000" that says nothing about that toggle.
# The property names differ by generation, so both are probed.
MIUI_PROPS = ("ro.mi.os.version.name", "ro.miui.ui.version.name")

# Both properties look like "OS2.0.1.0.VNCCNXM" on HyperOS or "V14.0.5.0.TKCCNXM"
# on MIUI.  Anchoring on that shape keeps an adb transport error ("error:
# device offline") from being mistaken for a Xiaomi version string.
_MIUI_VERSION = re.compile(r"^(OS|V)\d")

MIUI_HINT = (
    "Xiaomi (MIUI/HyperOS) blocks adb from granting mock location until "
    "Developer options > \"USB debugging (Security settings)\" is enabled; "
    "that toggle needs a signed-in Mi account and a SIM card. Turn it on, "
    "re-plug the cable, accept the debugging prompt again, then retry.")


def is_miui(adb):
    """True when the bound device reports itself as MIUI or HyperOS."""
    for prop in MIUI_PROPS:
        try:
            if _MIUI_VERSION.match(adb.shell(["getprop", prop], check=False).strip()):
                return True
        except AndroidError:
            continue
    return False


def with_platform_hint(adb, error):
    """Attach the Xiaomi-specific remedy to an already-failed grant.

    Called only after a command failed, so a working device pays nothing for
    the probe.  The device's own words are kept: they name the operation that
    was refused, and the hint answers the natural next question ("why?").
    """
    try:
        if is_miui(adb):
            return AndroidError(f"{error}\n{MIUI_HINT}")
    except Exception:
        pass
    return error


def xiaomi_usb_present():
    """Query live Windows USB devices even when the phone exposes only MTP."""
    if os.name != "nt":
        return False
    import ctypes
    try:
        cm = ctypes.WinDLL("cfgmgr32")
        size = ctypes.c_ulong()
        flags = 0x10000000 | 1  # CM_GETIDLIST_FILTER_PRESENT | FILTER_ENUMERATOR
        if cm.CM_Get_Device_ID_List_SizeW(ctypes.byref(size), "USB", flags):
            return False
        buf = ctypes.create_unicode_buffer(size.value)
        if cm.CM_Get_Device_ID_ListW("USB", buf, size, flags):
            return False
        return any(d.upper().startswith("USB\\VID_2717&") for d in buf[:].split("\0"))
    except (OSError, AttributeError):
        return False


def find_adb():
    """Locate an adb executable, or None.

    ``shutil.which`` alone is not enough: adb normally lives inside an SDK
    ``platform-tools`` directory that is not on PATH, and quietly returning
    then would make a plugged-in Android phone indistinguishable from no phone.
    """
    exe = "adb.exe" if os.name == "nt" else "adb"
    override = os.environ.get("FAKEGPS_ADB")
    if override:
        return override

    candidates = []
    # A bundled copy wins: it is the version FakeGPS was tested against, and
    # mixing it with a stranger adb from an unrelated SDK invites the
    # "adb server version (N) doesn't match this client (M)" restart dance.
    if getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(getattr(sys, "_MEIPASS", ""),
                                       "platform-tools", exe))
    for variable in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(variable)
        if root:
            candidates.append(os.path.join(root, "platform-tools", exe))
    home = os.path.expanduser("~")
    candidates += [
        os.path.join(home, "Library", "Android", "sdk", "platform-tools", exe),
        os.path.join(home, "Android", "Sdk", "platform-tools", exe),
        os.path.join(os.environ.get("LOCALAPPDATA", home),
                     "Android", "Sdk", "platform-tools", exe),
    ]
    for path in candidates:
        if not (path and os.path.isfile(path)):
            continue
        ready = _make_executable(path)
        if ready:
            return ready
    return shutil.which("adb")


def _make_executable(path):
    """Return *path*, restoring the executable bit if a lost one cleared it.

    PyInstaller copies bundled files without guaranteeing their mode, and a
    non-executable adb inside the .app would otherwise look like "adb was not
    found" -- the least helpful possible diagnosis for the one copy we control.
    """
    if os.name == "nt":
        return path
    if os.access(path, os.X_OK):
        return path
    try:
        os.chmod(path, 0o755)
    except OSError:
        return path if os.path.isfile(path) else None
    return path if os.access(path, os.X_OK) else None


@dataclass
class AndroidDevice:
    serial: str
    model: str
    state: str

    @property
    def usable(self):
        return self.state == "device"


class Adb:
    """A thin, checked wrapper around one adb invocation."""

    def __init__(self, executable, serial=None):
        # ``executable`` may be a sequence so tests can drive a script through
        # the interpreter instead of relying on an executable bit.
        self.executable = executable
        self.serial = serial

    def for_device(self, serial):
        return Adb(self.executable, serial)

    def _argv(self, args):
        prefix = [self.executable] if isinstance(self.executable, str) else list(self.executable)
        if self.serial:
            prefix += ["-s", self.serial]
        return prefix + list(args)

    def run(self, args, timeout=20):
        try:
            return subprocess.run(self._argv(args), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace",
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                  timeout=timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            raise AndroidError(f"adb could not run: {exc}") from exc

    def shell(self, command, timeout=20, check=True):
        output = ""
        proc = self.run(["shell"] + list(command), timeout=timeout)
        output = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode != 0:
            raise AndroidError(output or f"adb {' '.join(command)} exited "
                                         f"{proc.returncode}")
        if check and _SHELL_ERROR.search(output):
            raise AndroidError(output)
        return output


def list_devices(adb):
    """Every device adb reports, including the ones it cannot talk to.

    ``unauthorized`` and ``offline`` are surfaced rather than filtered: a phone
    waiting on the "Allow USB debugging" dialog otherwise looks identical to an
    unplugged one.
    """
    proc = adb.run(["devices", "-l"])
    if proc.returncode != 0:
        raise AndroidError((proc.stderr or proc.stdout or "adb devices failed").strip())
    devices = []
    for line in (proc.stdout or "").splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        fields = line.split()
        if len(fields) < 2:
            continue
        model = ""
        for token in fields[2:]:
            if token.startswith("model:"):
                model = token.split(":", 1)[1].replace("_", " ")
        devices.append(AndroidDevice(serial=fields[0], model=model, state=fields[1]))
    return devices


def device_name(adb, fallback):
    """Prefer the user's device name, then a retail name over an OEM SKU."""
    for cmd in (["settings", "get", "global", "device_name"],
                ["getprop", "ro.product.marketname"]):
        try:
            value = adb.shell(cmd, timeout=4).strip()
        except AndroidError:
            continue
        if value and value.lower() not in ("null", "unknown") and len(value) <= 100 and "\n" not in value:
            return value
    return fallback


def os_version(adb):
    """Return ``(release, api_level)`` for a device bound to this Adb."""
    release = adb.shell(["getprop", "ro.build.version.release"]).strip()
    raw_api = adb.shell(["getprop", "ro.build.version.sdk"]).strip()
    try:
        api = int(raw_api)
    except ValueError as exc:
        raise AndroidError(
            f"device reported unreadable API level {raw_api!r}; is it still "
            "authorising the connection?") from exc
    return (release or "Unknown"), api


class LocationStream:
    """One serial-bound, temporary Android process per HyperOS session."""

    def __init__(self, adb):
        self.adb = adb
        self.remote = "/data/local/tmp/fakegps-stream-" + secrets.token_hex(12) + ".jar"
        self.process = None
        self.replies = queue.Queue()
        self.last_target = None
        self.phase = 0

    def open(self):
        jar = os.path.join(os.path.dirname(__file__), "location-stream.jar")
        result = self.adb.run(["push", jar, self.remote])
        if result.returncode:
            raise AndroidError(result.stderr or result.stdout or "Unable to transfer location helper")
        self.adb.shell(["chmod", "444", self.remote])
        # Allow the reader to see EOF and release providers on USB hangup.
        cmd = self.adb._argv(["shell", "-T", "trap '' HUP; exec env CLASSPATH=" + self.remote,
                              "app_process", "/system/bin", "LocationStream"])
        try:
            proc = self.process = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            raise AndroidError(str(error)) from error

        def read():
            try:
                for line in proc.stdout:
                    self.replies.put(line.strip())
            finally:
                self.replies.put(None)

        threading.Thread(target=read, daemon=True).start()
        self._expect("ready")
        # The VM has loaded the dex. Unlink while the cable is still connected.
        self.adb.shell(["rm", self.remote])
        self.remote = None

    def _expect(self, expected):
        deadline = time.monotonic() + 6
        last = ""
        while True:
            try:
                reply = self.replies.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise AndroidError(last or "Android location helper timed out") from None
            if reply == expected:
                return
            if reply is None or reply.startswith("error "):
                raise AndroidError(reply or last or "Android location helper disconnected")
            last = reply

    def push(self, target):
        # AMap on HyperOS stops following repeated identical fixes. Send
        # every new target exactly, then vary by at most 0.112 m while held.
        point = target
        if target is not None and target == self.last_target:
            dy, dx = ((1, 0), (0, 1), (-1, 0), (0, -1))[self.phase % 4]
            self.phase += 1
            point = (max(-90, min(90, target[0] + dy * 1e-6)),
                     max(-180, min(180, target[1] + dx * 1e-6)))
        else:
            self.phase = 0
        self.last_target = target
        line = "" if point is None else "%.7f %.7f" % point
        try:
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as error:
            raise AndroidError("Android location helper disconnected") from error
        self._expect("ok")

    def close(self):
        proc, self.process = self.process, None
        if proc:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()
        if self.remote:
            self.adb.shell(["rm", "-f", self.remote], check=False)
            self.remote = None


class MockSession:
    """Holds a mock location on an Android device by re-injecting it."""

    MAX_CONSECUTIVE_FAILURES = 3

    def __init__(self, adb, name="", release="Unknown", api=0):
        self.adb = adb
        self.name = name
        self.release = release
        self.api = api
        self.providers = PROVIDERS
        self.verified = False
        self.stream = None
        self.error = None
        # Called with the reason when the mock stops holding on its own.  A
        # phone that revokes the provider mid-run otherwise looks exactly like
        # a successful set: the UI badge says "active" while the device has
        # already fallen back to real GPS.
        self.on_die = None
        self._target = None
        self._thread = None
        self._failures = 0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()

    @property
    def label(self):
        return f"{self.name or self.adb.serial} (Android {self.release})"

    def start(self, latitude, longitude):
        self.set(latitude, longitude)
        self.begin()

    def begin(self):
        """Arm the device and start re-injecting whatever target is set.

        With no target yet set the loop stays idle, which is what GPX playback
        needs: the provider must be live before the first point arrives.
        """
        self.providers = providers_for(self.adb)
        self._arm()
        try:
            self._rearm()
            if "fused" in self.providers:
                self.stream = LocationStream(self.adb)
                self.stream.open()
            # A rejected first fix must reach the caller before it reports success.
            self._wake.clear()
            self._push()
            if self._target is not None:
                for attempt in range(3):
                    seen = matching_providers(self.adb, self._target)
                    if seen is None:
                        break
                    missing = set(self.providers) - seen
                    if not missing:
                        self.verified = True
                        break
                    if attempt == 2:
                        raise AndroidError("Android 未确认模拟坐标 / Unconfirmed: " +
                                           ", ".join(sorted(missing)))
                    time.sleep(0.3)
                    self._push()
        except AndroidError:
            try:
                self._teardown()
            except AndroidError:
                pass  # preserve the original device error
            raise
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def set(self, latitude, longitude):
        with self._lock:
            self._target = (float(latitude), float(longitude))
        self._wake.set()

    def _arm(self):
        # HyperOS rejects writes to the system switch even when already on.
        enabled = self.adb.shell(["cmd", "location", "is-location-enabled"]).strip()
        if enabled.lower() == "false":
            raise AndroidError("请在手机上开启定位服务后重试。 / Turn on Location on the phone and retry.")
        # Per-uid grant; it does not survive a reboot, so it is re-asserted
        # every session.  Setting it again when already allowed is a no-op.
        try:
            self.adb.shell(["appops", "set", "2000", "android:mock_location", "allow"])
        except AndroidError as exc:
            raise with_platform_hint(self.adb, exc) from exc

    def _rearm(self):
        for provider in self.providers:
            # A provider left behind by an earlier crash makes the next
            # add-test-provider throw, so it is always removed first.
            self.adb.shell(["cmd", "location", "providers",
                            "remove-test-provider", provider], check=False)
            try:
                self.adb.shell(["cmd", "location", "providers",
                                "add-test-provider", provider])
                self.adb.shell(["cmd", "location", "providers",
                                "set-test-provider-enabled", provider, "true"])
            except AndroidError as exc:
                raise with_platform_hint(self.adb, exc) from exc

    def _push(self):
        with self._lock:
            target = self._target
        if self.stream:
            return self.stream.push(target)
        if target is None:
            return
        latitude, longitude = target
        location = f"{latitude:.7f},{longitude:.7f}"
        for provider in self.providers:
            self.adb.shell(["cmd", "location", "providers",
                            "set-test-provider-location", provider,
                            "--location", location,
                            "--accuracy", ACCURACY_M])

    def _loop(self):
        ticks = 0
        while not self._stop.is_set():
            self._wake.wait(INJECT_INTERVAL_S)
            self._wake.clear()
            if self._stop.is_set():
                break
            ticks += 1
            try:
                if not self.stream and ticks % REARM_EVERY_TICKS == 0:
                    self._rearm()
                self._push()
            except AndroidError as exc:
                self._failures += 1
                self.error = str(exc)
                if self._failures >= self.MAX_CONSECUTIVE_FAILURES:
                    # Give up rather than retry forever, and say so: the
                    # injection thread is the only thing keeping the phone
                    # mocked, so its death is a failure the caller must know.
                    if self.stream:
                        try:
                            self.stream.close()
                        except AndroidError:
                            pass
                    self._report_death(self.error)
                    return
            else:
                self._failures = 0
                self.error = None

    @property
    def alive(self):
        return bool(self._thread and self._thread.is_alive())

    def _report_death(self, message):
        """Tell the owner the mock stopped, without letting it raise here.

        The callback runs on the injection thread; an exception in the UI layer
        must not turn into an unhandled thread traceback that hides the real
        cause the message carries.
        """
        callback = self.on_die
        if callback is None:
            return
        try:
            callback(message)
        except Exception:
            pass

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)
            self._thread = None
        self._teardown()

    def _teardown(self):
        try:
            if self.stream:
                self.stream.close()
        finally:
            if self.stream:
                # The VM also removes providers on exit. Disabling an
                # already removed provider throws on Android 17.
                for provider in self.providers:
                    self.adb.shell(["cmd", "location", "providers",
                                    "remove-test-provider", provider])
            else:
                remove_test_providers(self.adb, self.providers)


def remove_test_providers(device_adb, providers=None):
    """Drop FakeGPS's test providers without a live session.

    Needed after an app restart: the mock keeps running on the phone, but this
    process no longer holds a MockSession to stop it with.
    """
    for provider in providers or providers_for(device_adb):
        device_adb.shell(["cmd", "location", "providers",
                          "set-test-provider-enabled", provider, "false"],
                         check=False)
        device_adb.shell(["cmd", "location", "providers",
                          "remove-test-provider", provider], check=False)


def open_session(adb, serial, name=""):
    """Build a MockSession, refusing devices whose Android is too old."""
    device_adb = adb.for_device(serial)
    release, api = os_version(device_adb)
    if api < MIN_TEST_PROVIDER_API:
        raise AndroidError(
            f"Android {release} (API {api}) has no `cmd location providers`; "
            "mocking there needs an app installed on the phone, which FakeGPS "
            "does not ship. Use Android 12 or newer.")
    return MockSession(device_adb, name=name, release=release, api=api)


def play_gpx(session, filepath, speed_kmh=5.0, cancel=None, progress=None):
    """Feed scheduled fixes to the active mock session until stopped."""
    points = playback_points(filepath, speed_kmh)
    for index, (latitude, longitude, delay) in enumerate(points, 1):
        if cancel is not None:
            if cancel.wait(delay):
                return False
        elif delay:
            time.sleep(delay)
        session.set(latitude, longitude)
        if progress:
            progress(index, len(points), latitude, longitude)
    return True
