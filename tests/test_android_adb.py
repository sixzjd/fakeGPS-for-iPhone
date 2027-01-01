"""Offline verification of the Android adb command layer (no device needed).

A fake adb executable records every argv it is handed and returns canned
output, so this pins the *command sequence* rather than device behaviour.
That distinction matters: the failure modes of the test-provider API all look
like success from the host's point of view.  Injecting only `gps`, passing
`--time`, or adding a provider without removing a crashed leftover each leave
the phone showing its real location while adb exits 0.

Run directly (`python3 tests/test_android_adb.py`) or through CI on both platforms.
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fakegps import android  # noqa: E402

# A real `adb devices -l` header plus one usable phone and two that are not,
# so the parser is exercised on the states that must not be silently dropped.
FAKE_DEVICE_LIST = """List of devices attached
RFCR1234567         device product:panther model:Pixel_7 device:panther transport_id:1
ZZZZ00000001        unauthorized product:taro model:Pixel_6 transport_id:2
ZZZZ00000002        offline product:haotian model:Redmi_K70 transport_id:3

"""

FAKE_ADB = '''
import json, os, sys

args = sys.argv[1:]
with open(os.environ["FAKE_ADB_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")

joined = " ".join(args)
fail_on = os.environ.get("FAKE_ADB_FAIL_ON", "")
if fail_on and fail_on in joined:
    sys.stdout.write(os.environ.get(
        "FAKE_ADB_SHELL_ERROR",
        "SecurityException: android from uid 2000 not allowed to perform MOCK_LOCATION"))
elif "app_process" in args:
    print("ready", flush=True)
    for line in sys.stdin:
        with open(os.environ["FAKE_ADB_LOG"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps(["stream", line.strip()]) + "\\n")
        print("ok", flush=True)
elif "is-location-enabled" in joined:
    sys.stdout.write(os.environ.get("FAKE_LOCATION_ENABLED", "true"))
elif args[:2] == ["devices", "-l"]:
    sys.stdout.write(os.environ["FAKE_ADB_DEVLIST"])
elif "getprop ro.build.version.release" in joined:
    sys.stdout.write(os.environ.get("FAKE_ADB_RELEASE", "14"))
elif "getprop ro.build.version.sdk" in joined:
    sys.stdout.write(os.environ.get("FAKE_ADB_SDK", "34"))
elif "getprop ro.mi.os.version.name" in joined:
    sys.stdout.write(os.environ.get("FAKE_ADB_MIUI", ""))
sys.exit(0)
'''


class Harness:
    def __init__(self, root):
        # One directory per harness.  Sharing a single adb call log across
        # cases made one test see the commands another had recorded, so every
        # ordering assertion below would pass or fail on execution order
        # rather than on the behaviour under test.
        tmp = tempfile.mkdtemp(prefix="case-", dir=root)
        self.tmp = tmp
        self.log = os.path.join(tmp, "adb-calls.jsonl")
        open(self.log, "a", encoding="utf-8").close()
        self.devlist = FAKE_DEVICE_LIST
        os.environ["FAKE_ADB_LOG"] = self.log
        os.environ["FAKE_ADB_DEVLIST"] = self.devlist
        os.environ.pop("FAKE_ADB_FAIL_ON", None)
        os.environ.pop("FAKE_ADB_SDK", None)
        os.environ.pop("FAKE_ADB_RELEASE", None)
        os.environ.pop("FAKE_ADB_MIUI", None)
        fake = os.path.join(tmp, "fake-adb.py")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(FAKE_ADB)
        self.fake_path = fake
        self.adb = android.Adb([sys.executable, fake])

    def calls(self):
        """Every argv list the fake adb was invoked with, in order."""
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def shell_commands(self):
        """The argument lists passed after `adb [-s serial] shell`."""
        commands = []
        for argv in self.calls():
            if "shell" not in argv:
                continue
            index = argv.index("shell")
            commands.append(argv[index + 1:])
        return commands


def check(label, condition, detail=""):
    if not condition:
        raise AssertionError(f"{label}{(': ' + detail) if detail else ''}")
    return True


def test_device_parsing(h):
    devices = android.list_devices(h.adb)
    check("three devices listed", len(devices) == 3, str(devices))
    usable = [d for d in devices if d.usable]
    check("only the authorised one is usable",
          [d.serial for d in usable] == ["RFCR1234567"], str(usable))
    check("model underscores normalised", usable[0].model == "Pixel 7", usable[0].model)
    states = {d.serial: d.state for d in devices}
    check("unauthorised reported", states["ZZZZ00000001"] == "unauthorized")
    check("offline reported", states["ZZZZ00000002"] == "offline")


def test_version_probe(h):
    release, api = android.os_version(h.adb.for_device("RFCR1234567"))
    check("release read", release == "14", release)
    check("api read", api == 34, str(api))


def test_old_android_refused(h):
    """API < 31 has no `cmd location providers`; say so instead of half-working."""
    os.environ["FAKE_ADB_SDK"] = "30"
    os.environ["FAKE_ADB_RELEASE"] = "11"
    try:
        android.open_session(h.adb, "RFCR1234567", name="Pixel 5")
    except android.AndroidError as exc:
        message = str(exc)
    else:
        raise AssertionError("Android 11 was accepted; it cannot work without an APK")
    check("refusal names the OS version", "Android 11" in message, message)
    check("refusal names the requirement", "API 30" in message, message)
    check("refusal points at the real blocker", "app" in message.lower(), message)
    check("no mock command was attempted", _device_commands(h) == [],
          str(_device_commands(h)))


def test_injection_sequence(h):
    session = android.open_session(h.adb, "RFCR1234567", name="Pixel 7")
    session.start(39.9073, 116.3912)
    # stop() joins the injection thread, so by the time it returns every
    # command the session issued is already in the log and the ordering below
    # is deterministic instead of racing the 1 Hz tick.
    session.stop()

    flat = _device_commands(h)

    expected = [
        "cmd location is-location-enabled",
        "appops set 2000 android:mock_location allow",
        "cmd location providers remove-test-provider gps",
        "cmd location providers add-test-provider gps",
        "cmd location providers set-test-provider-enabled gps true",
        "cmd location providers remove-test-provider network",
        "cmd location providers add-test-provider network",
        "cmd location providers set-test-provider-enabled network true",
        "cmd location providers set-test-provider-location gps "
        "--location 39.9073000,116.3912000 --accuracy 3",
        "cmd location providers set-test-provider-location network "
        "--location 39.9073000,116.3912000 --accuracy 3",
    ]
    check("setup order matches the documented sequence", flat[:10] == expected,
          "\n  got: " + "\n  got: ".join(flat[:10]))

    teardown = [
        "cmd location providers set-test-provider-enabled gps false",
        "cmd location providers remove-test-provider gps",
        "cmd location providers set-test-provider-enabled network false",
        "cmd location providers remove-test-provider network",
    ]
    check("teardown disables before removing, per provider",
          flat[-4:] == teardown, str(flat[-4:]))

    pushes = [line for line in flat if "set-test-provider-location" in line]
    providers_pushed = {line.split()[4] for line in pushes}
    check("both providers receive the fix",
          providers_pushed == {"gps", "network"}, str(providers_pushed))
    check("--time is never passed", not any("--time" in line for line in flat),
          str([line for line in flat if "--time" in line]))
    check("every add-test-provider is preceded by a remove",
          all(flat[i - 1].endswith("remove-test-provider " + line.split()[4])
              for i, line in enumerate(flat) if "add-test-provider" in line))


def _device_commands(h):
    """Recorded `adb shell` invocations as strings, minus getprop probes."""
    return [" ".join(command) for command in h.shell_commands()
            if "getprop" not in command]


def test_session_dies_on_repeated_refusal(h):
    """adb exits 0 even when the inner command failed, so text must be checked."""
    os.environ["FAKE_ADB_FAIL_ON"] = "add-test-provider"
    session = android.open_session(h.adb, "RFCR1234567", name="Pixel 7")
    try:
        session.start(39.9073, 116.3912)
    except android.AndroidError as exc:
        check("refusal surfaces the device's own words",
              "MOCK_LOCATION" in str(exc), str(exc))
        return
    raise AssertionError("a SecurityException reported by the device was swallowed")


def test_miui_grant_failure_names_the_toggle(h):
    """A Xiaomi refusal must name the toggle; a bare SecurityException is useless.

    MIUI and HyperOS gate adb's AppOps writes behind Developer options > "USB
    debugging (Security settings)".  Without it the grant fails with a
    Permission Denial from uid 2000, the phone keeps its real location, and the
    user has no way to know that a phone-side toggle is the missing piece.
    """
    os.environ["FAKE_ADB_FAIL_ON"] = "appops set"
    os.environ["FAKE_ADB_MIUI"] = "OS2.0.1.0.VNCCNXM"
    session = android.open_session(h.adb, "RFCR1234567", name="Xiaomi 14")
    try:
        session.start(39.9073, 116.3912)
    except android.AndroidError as exc:
        text = str(exc)
        check("the device's own refusal is kept", "MOCK_LOCATION" in text, text)
        check("the Xiaomi toggle is named",
              "USB debugging (Security settings)" in text, text)
        return
    raise AssertionError("a Xiaomi permission denial was swallowed")


def test_non_xiaomi_refusal_stays_plain(h):
    """The Xiaomi advice must not be sprayed onto every failed grant."""
    os.environ["FAKE_ADB_FAIL_ON"] = "add-test-provider"
    session = android.open_session(h.adb, "RFCR1234567", name="Pixel 7")
    try:
        session.start(39.9073, 116.3912)
    except android.AndroidError as exc:
        check("no Xiaomi advice on a non-Xiaomi device",
              "Xiaomi" not in str(exc), str(exc))
        return
    raise AssertionError("a permission denial was swallowed")


def test_dead_mock_is_reported(h):
    """A mock that stops holding must call back: silence reads as success.

    The injection thread is the whole mock.  If the phone revokes the provider
    (some firmware does this mid-run, and MIUI's background management is
    aggressive), the UI used to keep showing "location active" while the device
    was back on real GPS.
    """
    session = android.open_session(h.adb, "RFCR1234567", name="Xiaomi 14")
    died = []
    session.on_die = died.append
    session.start(39.9073, 116.3912)
    os.environ["FAKE_ADB_FAIL_ON"] = "set-test-provider-location"
    deadline = time.monotonic() + 15
    while not died and time.monotonic() < deadline:
        time.sleep(0.2)
    session.stop()
    check("the death was reported", bool(died), "no callback within 15 s")
    check("the device's reason is carried", "MOCK_LOCATION" in str(died[0]), str(died))


def test_stale_mock_death_is_ignored(h):
    """Only the session the UI is currently showing may report a failure."""
    from fakegps.gui import API

    recorder = _WindowRecorder()
    api = API()
    api.set_window(recorder)
    stale = object()
    api._active_sim = "newer session"
    api._android_died(stale, "boom")
    check("a superseded session's death is ignored",
          not any("boom" in call for call in recorder.calls), str(recorder.calls))

    api._active_sim = stale
    api._android_died(stale, "boom")
    joined = " ".join(recorder.calls)
    check("the active session's death is reported", "boom" in joined, joined)
    check("the UI stops claiming the location is active",
          "locationFailed" in joined, joined)


def test_idle_session_pushes_nothing(h):
    """begin() without a target must stay idle -- that is how GPX starts."""
    session = android.open_session(h.adb, "RFCR1234567", name="Pixel 7")
    session.begin()
    time.sleep(1.3)  # more than one 1 Hz tick
    pushes = [c for c in _device_commands(h) if "set-test-provider-location" in c]
    session.stop()
    check("no location pushed before the first target arrives", pushes == [], str(pushes))


def test_loop_stops_instead_of_retrying_forever(h):

    session = android.open_session(h.adb, "RFCR1234567", name="Pixel 7")
    session.start(39.9073, 116.3912)
    os.environ["FAKE_ADB_FAIL_ON"] = "set-test-provider-location"
    deadline = time.monotonic() + 6
    while session.alive and time.monotonic() < deadline:
        time.sleep(0.1)
    check("injection thread gave up rather than looping on a dead grant",
          not session.alive)
    check("the reason is readable", session.error and "MOCK_LOCATION" in session.error,
          str(session.error))
    pushes = [c for c in _device_commands(h) if "set-test-provider-location" in c]
    check("it retried a bounded number of times, not forever",
          2 < len(pushes) <= 2 + android.MockSession.MAX_CONSECUTIVE_FAILURES * 2,
          str(pushes))
    session.stop()


def test_adb_discovery(h):
    tmp = h.tmp
    installed = Path(tmp) / "sdk" / "platform-tools"
    installed.mkdir(parents=True, exist_ok=True)
    exe = installed / ("adb.exe" if os.name == "nt" else "adb")
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(0o755)

    saved = {key: os.environ.get(key) for key in
             ("FAKEGPS_ADB", "ANDROID_HOME", "ANDROID_SDK_ROOT", "PATH",
              "HOME", "USERPROFILE", "LOCALAPPDATA")}
    try:
        # Point the home directory at the sandbox.  Without this the
        # ~/Library/Android/sdk candidate resolves against the machine running
        # the test, so the "adb is missing" case silently depends on whether
        # the developer happens to have an SDK installed.
        os.environ["HOME"] = tmp
        os.environ["USERPROFILE"] = tmp
        os.environ["LOCALAPPDATA"] = tmp
        os.environ.pop("FAKEGPS_ADB", None)
        os.environ.pop("ANDROID_HOME", None)
        os.environ.pop("ANDROID_SDK_ROOT", None)
        os.environ["PATH"] = ""

        check("no adb anywhere reports None instead of raising",
              android.find_adb() is None, str(android.find_adb()))

        os.environ["ANDROID_HOME"] = str(Path(tmp) / "sdk")
        check("ANDROID_HOME/platform-tools found", android.find_adb() == str(exe),
              str(android.find_adb()))

        os.environ["FAKEGPS_ADB"] = "/opt/custom/adb"
        check("FAKEGPS_ADB overrides discovery", android.find_adb() == "/opt/custom/adb")

        os.environ.pop("FAKEGPS_ADB")
        os.environ.pop("ANDROID_HOME")
        os.environ["ANDROID_SDK_ROOT"] = str(Path(tmp) / "sdk")
        check("ANDROID_SDK_ROOT honoured", android.find_adb() == str(exe))

        os.environ.pop("ANDROID_SDK_ROOT")
        os.environ["PATH"] = str(installed)
        check("PATH used as last resort", android.find_adb() is not None)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_gpx_pacing(h):
    """Use distance pacing when only one endpoint has a timestamp."""

    gpx = Path(h.tmp) / "track.gpx"
    gpx.write_text(
        '<?xml version="1.0"?><gpx version="1.1" creator="t"'
        ' xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
        '<trkpt lat="39.9073" lon="116.3912"><time>2026-01-01T00:00:00Z</time></trkpt>'
        '<trkpt lat="39.9083" lon="116.3912"></trkpt>'
        '</trkseg></trk></gpx>', encoding="utf-8")

    session = android.open_session(h.adb, "RFCR1234567", name="Pixel 7")
    session.begin()
    try:
        # The two points are ~111 m apart; at 3600 km/h the leg sleeps ~0.11 s,
        # which keeps the test fast while still exercising distance/speed pacing.
        finished = android.play_gpx(session, str(gpx), speed_kmh=3600.0)
        check("playback reported completion", finished is True)
        # The loop pushes at 1 Hz, so the second target only reaches the device
        # on the next tick. Wait for it rather than asserting on a race.
        deadline = time.monotonic() + 3.0
        while "39.9083000" not in " ".join(_device_commands(h)):
            if time.monotonic() > deadline:
                break
            time.sleep(0.1)
    finally:
        session.stop()

    joined = " ".join(c for c in _device_commands(h)
                      if "set-test-provider-location" in c)
    check("first track point reached the device", "39.9073000" in joined, joined)
    check("second track point reached the device", "39.9083000" in joined, joined)


def test_gpx_cancel_stops_playback(h):
    gpx = Path(h.tmp) / "long.gpx"
    # ~111 km apart at the 5 km/h default would take ~22 h, so only a cancel
    # can end this promptly.
    gpx.write_text(
        '<?xml version="1.0"?><gpx version="1.1" creator="t"'
        ' xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
        '<trkpt lat="39.9073" lon="116.3912"></trkpt>'
        '<trkpt lat="40.9073" lon="116.3912"></trkpt>'
        '</trkseg></trk></gpx>', encoding="utf-8")

    session = android.open_session(h.adb, "RFCR1234567", name="Pixel 7")
    cancel = threading.Event()
    cancel.set()
    finished = android.play_gpx(session, str(gpx), speed_kmh=5.0, cancel=cancel)
    check("an already-cancelled track returns without sleeping", finished is False)

    cancel.clear()
    timer = threading.Timer(0.2, cancel.set)
    timer.start()
    try:
        finished = android.play_gpx(session, str(gpx), speed_kmh=5.0, cancel=cancel)
    finally:
        timer.cancel()
    check("cancel interrupts the inter-point sleep", finished is False)


class _WindowRecorder:
    """Stand-in for the pywebview window: captures every evaluate_js call."""

    def __init__(self):
        self.calls = []

    def evaluate_js(self, code):
        self.calls.append(code)


@patch("fakegps.core.list_connected_devices", return_value=[])
def test_api_lists_android_device(h, _list_ios):
    """The gap this closes: Android used to be logged but never listed.

    gui.API resolves adb through the android module, so both are patched here;
    no iPhone is connected, which is the condition under which the Android
    path is supposed to win.
    """
    from fakegps.gui import API

    original_find = android.find_adb
    original_adb = android.Adb
    fake = h.fake_path
    android.find_adb = lambda: "fake-adb"
    android.Adb = lambda executable, serial=None: original_adb(
        [sys.executable, fake], serial)
    recorder = _WindowRecorder()
    try:
        api = API()
        api.set_window(recorder)
        api.refresh_devices()
        deadline = time.monotonic() + 30
        while not any("updateDeviceList" in call for call in recorder.calls):
            if time.monotonic() > deadline:
                break
            time.sleep(0.1)
    finally:
        android.find_adb = original_find
        android.Adb = original_adb

    listing = next((c for c in recorder.calls if "updateDeviceList" in c), "")
    check("a device list was pushed to the frontend", bool(listing),
          str(recorder.calls))
    check("the Android phone is in it", "Pixel 7" in listing, listing)
    check("captioned as Android, not iOS", "Android 14" in listing, listing)
    check("no iOS label leaked onto it", "(iOS" not in listing, listing)


@patch("pymobiledevice3.usbmux.list_devices", return_value=[])
def test_clear_without_a_session_still_reaches_android(h, _list_devices):
    """After a restart no MockSession exists, but the phone is still mocked."""
    from fakegps.gui import API

    original_find = android.find_adb
    original_adb = android.Adb
    fake = h.fake_path
    android.find_adb = lambda: "fake-adb"
    android.Adb = lambda executable, serial=None: original_adb(
        [sys.executable, fake], serial)
    recorder = _WindowRecorder()
    try:
        api = API()
        api.set_window(recorder)
        api.clear_location()
        deadline = time.monotonic() + 30
        while not any("Mock removed" in call for call in recorder.calls):
            if time.monotonic() > deadline:
                break
            time.sleep(0.1)
    finally:
        android.find_adb = original_find
        android.Adb = original_adb

    removals = [c for c in _device_commands(h) if "remove-test-provider" in c]
    check("providers are removed on the phone", len(removals) == 2, str(removals))
    check("both providers covered",
          {c.split()[4] for c in removals} == {"gps", "network"}, str(removals))
    check("no iPhone teardown was attempted",
          not any("Stop command sent" in call for call in recorder.calls),
          str(recorder.calls))


def test_set_location_holds_the_android_session(h):
    """The GUI must keep the session and listen for its death.

    The mock only lives in that thread; losing the reference or skipping the
    callback turns "location set" into a silent lie the moment the phone
    revokes the provider.
    """
    from fakegps.gui import API

    session = android.open_session(h.adb, "RFCR1234567", name="Pixel 7")
    original = API._open_android_session
    API._open_android_session = lambda self: session
    recorder = _WindowRecorder()
    try:
        api = API()
        api.set_window(recorder)
        api.set_location(39.9073, 116.3912)
        deadline = time.monotonic() + 10
        while not any("showLocationActive" in call for call in recorder.calls):
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
    finally:
        API._open_android_session = original

    check("the UI is told the location is active",
          any("showLocationActive" in call for call in recorder.calls),
          str(recorder.calls))
    check("the session is the active one", api._active_sim is session)
    check("a death callback is registered", session.on_die is not None)
    session.stop()


def test_overlapping_device_ops_are_refused(h):
    """One impatient user must not open several device operations at once.

    The field log on an iPad (iOS 15.8) showed three Set-Location clicks
    printing three "Mounting..." lines in the same second, then
    BrokenPipeError/IncompleteReadError: every click spawned its own worker on
    one shared event loop and their awaits interleaved over the same transport.
    A second click now gets refused while the first is still in flight, and the
    lock has to be released afterwards rather than wedging the app.
    """
    import fakegps.core as core
    from fakegps.gui import API

    original_set = core.set_location
    original_session = API._open_android_session
    started = []

    async def slow_set(lat, lng, serial=None):
        started.append((lat, lng))
        await asyncio.sleep(1.5)
        return {"ios_major": 15, "lockdown": None, "sim": None}

    core.set_location = slow_set
    API._open_android_session = lambda self: None
    recorder = _WindowRecorder()
    try:
        api = API()
        api.set_window(recorder)
        api.set_location(1.0, 2.0)
        deadline = time.monotonic() + 5
        while not started and time.monotonic() < deadline:
            time.sleep(0.05)
        api.set_location(3.0, 4.0)
        time.sleep(0.3)
        check("a click while busy is refused",
              any("still running" in call for call in recorder.calls),
              str(recorder.calls))
        check("a refused click is not reported to the UI as a failure",
              not any("locationFailed" in call for call in recorder.calls),
              str(recorder.calls))
        check("the refused click never reached the device", len(started) == 1,
              str(started))

        deadline = time.monotonic() + 15
        while api._active_op is not None and time.monotonic() < deadline:
            time.sleep(0.1)
        check("the operation releases its claim when it ends",
              api._active_op is None, str(api._active_op))

        api.set_location(5.0, 6.0)
        deadline = time.monotonic() + 10
        while len(started) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        check("the next click after completion runs", len(started) == 2,
              str(started))
    finally:
        core.set_location = original_set
        API._open_android_session = original_session


def test_a_wedged_operation_is_abandoned(h):
    """A claim that never clears must not lock the user out for the session.

    The same field log that motivated the single-flight guard then showed one
    hung mount refusing every click for 32 minutes, so the guard needs an exit:
    past its staleness ceiling a new operation takes over and says so.
    """
    import fakegps.core as core
    from fakegps.gui import API

    original_set = core.set_location
    original_session = API._open_android_session
    started = []

    async def wedged_set(lat, lng, serial=None):
        started.append(lat)
        await asyncio.sleep(3)
        return {"ios_major": 15, "lockdown": None, "sim": None}

    core.set_location = wedged_set
    API._open_android_session = lambda self: None
    recorder = _WindowRecorder()
    try:
        api = API()
        api._OP_STALE_AFTER = 0
        api.set_window(recorder)
        api.set_location(1.0, 2.0)
        deadline = time.monotonic() + 5
        while not started and time.monotonic() < deadline:
            time.sleep(0.05)
        api.set_location(3.0, 4.0)
        deadline = time.monotonic() + 5
        while len(started) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        check("a stale claim is taken over", len(started) == 2, str(started))
        check("the takeover is said out loud",
              any("abandoned" in call for call in recorder.calls),
              str(recorder.calls))
    finally:
        core.set_location = original_set
        API._open_android_session = original_session


def test_first_fix_rejected(h):
    os.environ["FAKE_ADB_FAIL_ON"] = "set-test-provider-location network"
    session = android.open_session(h.adb, "RFCR1234567")
    try:
        session.start(39.9073, 116.3912)
    except android.AndroidError as error:
        check("first failure returned", "MOCK_LOCATION" in str(error))
        check("no background session", not session.alive)
        check("providers removed", _device_commands(h)[-1].endswith("remove-test-provider network"))
        return
    raise AssertionError("a partial first fix was accepted")


def test_discovery_changes(h):
    from fakegps.gui import API
    api = API()
    with patch.object(android, "find_adb", return_value="adb"), \
         patch.object(android, "xiaomi_usb_present", return_value=True), \
         patch.object(android, "list_devices", return_value=[]) as scan, \
         patch("pymobiledevice3.usbmux.list_devices", return_value=[]), \
         patch.object(api, "_scan_and_publish") as publish:
        check("USB only", "Enable USB debugging" in api._scan_android()[2])
        api.poll_devices()
        api.poll_devices()
        scan.return_value = [android.AndroidDevice("1", "Pixel", "device"),
                             android.AndroidDevice("2", "Mi", "unauthorized")]
        api.poll_devices()
        _, ready, note = api._scan_android()
        check("mixed states", len(ready) == 1 and "unauthorized" in note)
        scan.return_value[1].state = "device"
        api.poll_devices()
        check("only changed lists refresh", publish.call_count == 3)


def test_location_off(h):
    session = android.open_session(h.adb, "RFCR1234567")
    with patch.dict(os.environ, {"FAKE_LOCATION_ENABLED": "false"}):
        try:
            session.start(39.9, 116.4)
        except android.AndroidError as exc:
            check("ask to enable location", "Turn on Location" in str(exc))
            check("no writes", _device_commands(h) == ["cmd location is-location-enabled"])
            return
    raise AssertionError("started with Location off")


def test_readback(h):
    dev = h.adb.for_device("RFCR1234567")
    with patch.object(dev, "shell", return_value="""
    passive provider:
      last location=Location[fused 39.907300,116.391215 hAcc=3.0 mock]
    gps provider [mock]:
      last location=Location[gps 39.907300,116.391215 hAcc=3.0 mock]
    network provider:
      last location=Location[network 39.907300,116.391215 hAcc=5.0]
    fused provider:
      last location=Location[fused 40.000000,116.391215 hAcc=3.0 mock]
      last mock location=Location[fused 39.907300,116.391215 hAcc=3.0 mock]
"""):
        check("only confirmed current fix", android.matching_providers(
            dev, (39.9073,116.391215)) == {"gps"})


def test_xiaomi_fused(h):
    os.environ["FAKE_ADB_MIUI"] = "OS4.0"
    session = android.open_session(h.adb, "RFCR1234567")
    with patch.object(android, "matching_providers", return_value={"gps", "network"}):
        try:
            session.start(39.9073, 116.391215)
        except android.AndroidError as exc:
            check("missing fused fix reported", "fused" in str(exc))
            check("fused removed", _device_commands(h)[-1].endswith("remove-test-provider fused"))
            return
    raise AssertionError("unconfirmed fused fix accepted")


def test_xiaomi_stream(h):
    os.environ["FAKE_ADB_MIUI"] = "OS4.0"
    session = android.open_session(h.adb, "RFCR1234567")
    session.start(39.9073, 116.391215)
    session.set(39.9073, 116.391215)
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        if len([x for x in h.calls() if x[0] == "stream"]) >= 3:
            break
        time.sleep(0.05)
    session.stop()
    calls = h.calls()
    offsets = [(float(lat)-39.9073, float(lon)-116.391215)
               for arg in calls if arg[0] == "stream" for lat, lon in [arg[1].split()]]
    check("consecutive fixed coordinates vary within 12 cm",
          len(set(offsets)) >= 3 and all(x*x+y*y < 1.1e-12 for x,y in offsets))
    check("native Android sender receives fixed point",
          ["stream", "39.9073000 116.3912150"] in calls)
    check("do not disable already removed providers",
          not any("set-test-provider-enabled" in c and c[-1] == "false" for c in calls))
    check("temporary sender removed",
          any("rm" in call and call[-1].endswith(".jar") for call in calls))


def test_failed_restore_not_reported(h):
    from fakegps.gui import API
    api = API()
    recorder = _WindowRecorder()
    api.set_window(recorder)
    session = android.MockSession(h.adb)
    api._active_sim = session
    with patch.object(session, "stop", side_effect=android.AndroidError("lost USB")):
        api.clear_location()
        deadline = time.monotonic() + 5
        while api._active_op and time.monotonic() < deadline:
            time.sleep(.05)
    check("failed removal must not say removed",
          not any("test providers removed" in c for c in recorder.calls))
    check("restore failure shown", any("lost USB" in c for c in recorder.calls))


def test_multiple_phones_and_reconnect(h):
    from fakegps.gui import API
    from fakegps.core import DeviceInfo
    api = API()
    api.set_window(_WindowRecorder())
    phone = android.AndroidDevice("android-test", "Xiaomi", "device")
    with patch("fakegps.core.list_connected_devices", return_value=[DeviceInfo("ios-test", "iPhone", "27")]), \
         patch.object(api, "_scan_android", return_value=(h.adb, [phone], "")) as scan, \
         patch.object(android, "device_name", return_value="Xiaomi"), \
         patch.object(android, "os_version", return_value=("17", 37)):
        api._scan_and_publish()
        check("default to first listed phone", api._target == ("ios", "ios-test"))
        check("select Android", not api.select_device("android", phone.serial))
        scan.return_value = (h.adb, [], "")
        api._scan_and_publish()
        check("unplug never redirects to iPhone", api._target == ("android", phone.serial))
        scan.return_value = (h.adb, [phone], "")
        api._scan_and_publish()
        check("reconnect retains Android", api._target == ("android", phone.serial))


def test_resume_same_phone_only(h):
    from fakegps.gui import API
    api = API()
    api.set_window(_WindowRecorder())
    session = android.MockSession(h.adb.for_device("selected"))
    api._devices = {("android", "selected"), ("ios", "other")}
    api.select_device("android", "selected")
    api._active_sim = session
    session.set(39.9, 116.4)
    session.stream = object()
    api._android_died(session, "Android location helper disconnected")
    check("a dead session no longer blocks selection", api._active_sim is None)
    with patch.object(api, "_start_location") as start:
        api._resume_android(["different"])
        check("do not resume another phone", not start.called)
        api._resume_android(["selected"])
        check("retry same point", start.call_args.args[:2] == (39.9,116.4))
        api.select_device("ios","other")
        start.reset_mock()
        api._resume_android(["selected"])
        check("manual selection cancels retry", not start.called)


def test_repeat_disconnect(h):
    from fakegps.gui import API
    api = API()
    api.set_window(_WindowRecorder())
    api._target = ("android", "selected")
    pending = (api._target, (39.9, 116.4), time.monotonic() + 45)
    api._pending_fix = pending
    with patch.object(api, "_open_android_session",
                      side_effect=android.AndroidError("adb.e: device 'selected' not found")), \
         patch("threading.Thread.start", lambda thread: thread.run()):
        api._resume_android(["selected"])
        check("second loss keeps original deadline", api._pending_fix is pending)
        check("retry released operation", api._active_op is None)
        api.clear_location()
        check("restore cancels repeated retry", api._pending_fix is None)


CHECKS = [
    ("repeat disconnect", test_repeat_disconnect),
    ("resume original phone", test_resume_same_phone_only),
    ("multiple devices", test_multiple_phones_and_reconnect),
    ("restore failure", test_failed_restore_not_reported),
    ("HyperOS stream", test_xiaomi_stream),
    ("mock readback", test_readback),
    ("HyperOS fused", test_xiaomi_fused),
    ("location off", test_location_off),
    ("first fix rejected", test_first_fix_rejected),
    ("discovery changes", test_discovery_changes),
    ("device parsing", test_device_parsing),
    ("version probe", test_version_probe),
    ("old android refused", test_old_android_refused),
    ("injection sequence", test_injection_sequence),
    ("device refusal surfaced", test_session_dies_on_repeated_refusal),
    ("Xiaomi refusal names the toggle", test_miui_grant_failure_names_the_toggle),
    ("non-Xiaomi refusal stays plain", test_non_xiaomi_refusal_stays_plain),
    ("dead mock reported", test_dead_mock_is_reported),
    ("stale death ignored", test_stale_mock_death_is_ignored),
    ("idle session stays quiet", test_idle_session_pushes_nothing),
    ("loop gives up", test_loop_stops_instead_of_retrying_forever),
    ("adb discovery", test_adb_discovery),
    ("gpx pacing", test_gpx_pacing),
    ("gpx cancel", test_gpx_cancel_stops_playback),
    ("api lists android device", test_api_lists_android_device),
    ("clear without a session", test_clear_without_a_session_still_reaches_android),
    ("set location holds the session", test_set_location_holds_the_android_session),
    ("single-flight device ops", test_overlapping_device_ops_are_refused),
    ("wedged operation abandoned", test_a_wedged_operation_is_abandoned),
]


def main():
    failed = []
    with tempfile.TemporaryDirectory(prefix="fakegps-adb-") as tmp:
        for name, function in CHECKS:
            harness = Harness(tmp)
            try:
                function(harness)
                print(f"ok   {name}")
            except Exception as exc:
                failed.append(f"{name}: {type(exc).__name__}: {exc}")
                print(f"FAIL {name}: {exc}")
    print(f"android adb command checks: {len(CHECKS) - len(failed)}/{len(CHECKS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
