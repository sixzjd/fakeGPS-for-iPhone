"""Android / HyperOS location mocking, driven entirely from the host over adb.

Nothing is installed on the phone.  In AOSP's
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
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

from .gpx import haversine_m, parse_gpx

# See the module docstring: mocking only gps lets real fixes leak through
# fused location.
PROVIDERS = ("gps", "network")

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
    r"|inaccessible or not found|Unknown command|No shell command|ERROR:"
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
                                  text=True, timeout=timeout)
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


class MockSession:
    """Holds a mock location on an Android device by re-injecting it."""

    MAX_CONSECUTIVE_FAILURES = 3

    def __init__(self, adb, name="", release="Unknown", api=0):
        self.adb = adb
        self.name = name
        self.release = release
        self.api = api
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
        self._arm()
        self._rearm()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def set(self, latitude, longitude):
        with self._lock:
            self._target = (float(latitude), float(longitude))
        self._wake.set()

    def _arm(self):
        # Per-uid grant; it does not survive a reboot, so it is re-asserted
        # every session.  Setting it again when already allowed is a no-op.
        try:
            self.adb.shell(["appops", "set", "2000", "android:mock_location", "allow"])
            self.adb.shell(["cmd", "location", "set-location-enabled", "true"])
        except AndroidError as exc:
            raise with_platform_hint(self.adb, exc) from exc

    def _rearm(self):
        for provider in PROVIDERS:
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
        if target is None:
            return
        latitude, longitude = target
        location = f"{latitude:.7f},{longitude:.7f}"
        for provider in PROVIDERS:
            self.adb.shell(["cmd", "location", "providers",
                            "set-test-provider-location", provider,
                            "--location", location,
                            "--accuracy", ACCURACY_M])

    def _loop(self):
        ticks = 0
        while not self._stop.is_set():
            try:
                if ticks and ticks % REARM_EVERY_TICKS == 0:
                    self._rearm()
                self._push()
            except AndroidError as exc:
                self._failures += 1
                self.error = str(exc)
                if self._failures >= self.MAX_CONSECUTIVE_FAILURES:
                    # Give up rather than retry forever, and say so: the
                    # injection thread is the only thing keeping the phone
                    # mocked, so its death is a failure the caller must know.
                    self._report_death(self.error)
                    return
            else:
                self._failures = 0
                self.error = None
            # Sleep at most one re-injection interval, but wake immediately
            # when a new point arrives: only the latest target is ever pushed,
            # so sleeping unconditionally made every GPX point closer together
            # than INJECT_INTERVAL_S disappear.
            self._wake.wait(INJECT_INTERVAL_S)
            self._wake.clear()
            ticks += 1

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
        remove_test_providers(self.adb)


def remove_test_providers(device_adb):
    """Drop FakeGPS's test providers without a live session.

    Needed after an app restart: the mock keeps running on the phone, but this
    process no longer holds a MockSession to stop it with.
    """
    for provider in PROVIDERS:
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


def play_gpx(session, filepath, speed_kmh=5.0, cancel=None):
    """Walk a GPX track, handing each point to a running MockSession.

    ``<time>`` tags are ignored: unlike iOS there is no timestamped playback to
    delegate to, so pacing is always distance / speed.  Returns False when
    *cancel* fired before the track finished.
    """
    points = parse_gpx(filepath)
    if not points:
        raise ValueError(f"GPX file contains no track points: {filepath}")
    speed_ms = float(speed_kmh) * 1000.0 / 3600.0
    if speed_ms <= 0:
        raise ValueError("GPX playback speed must be greater than 0 km/h")

    for index, (latitude, longitude, _elevation, _time) in enumerate(points):
        if cancel is not None and cancel.is_set():
            return False
        if index:
            previous = points[index - 1]
            delay = haversine_m(previous[0], previous[1], latitude, longitude) / speed_ms
            if delay > 0:
                if cancel is not None:
                    if cancel.wait(delay):
                        return False
                else:
                    time.sleep(delay)
        session.set(latitude, longitude)
    return True
