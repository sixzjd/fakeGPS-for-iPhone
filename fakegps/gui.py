"""Web-based GUI for FakeGPS using pywebview (system native webview).

Replaces PyQt6-WebEngine to dramatically reduce bundle size.
Uses the system's native webview (WebKit on macOS, Edge on Windows)
instead of bundling Chromium (~200MB savings).
"""

import sys
import os
import json
import time
import threading
import tempfile
import subprocess
import urllib.request
import urllib.error
import shlex
from pathlib import Path

from . import __version__


_LATEST_RELEASE_URL = "https://api.github.com/repos/sixzjd/fakeGPS-for-iPhone/releases/latest"
# The official site is backed by R2 and is far faster than GitHub in mainland China,
# so it is tried first; the GitHub asset URL remains the canonical fallback.
_MIRROR_BASE_URL = "https://fakegps.sixzjd.sbs/dl"


def _download_first(urls, suffix):
    """Stream the first reachable URL into a temp file and return its path."""
    last_error = None
    for url in urls:
        fd, path = tempfile.mkstemp(prefix="fakegps-update-", suffix=suffix)
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "FakeGPS"})
            with urllib.request.urlopen(request, timeout=30) as response:
                expected = int(response.headers.get("Content-Length") or 0)
                with os.fdopen(fd, "wb") as output:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
            size = os.path.getsize(path)
            if expected and size != expected:
                raise OSError(f"incomplete download ({size}/{expected} bytes)")
            return path
        except Exception as exc:
            last_error = exc
            try:
                os.close(fd)
            except OSError:
                pass
            os.unlink(path)
    raise last_error or RuntimeError("No download source available")


def _resource_path(relative_path):
    """Get absolute path to resource, works for dev and PyInstaller."""
    if hasattr(sys, '_MEIPASS'):
        return Path(sys._MEIPASS) / 'fakegps' / relative_path
    return Path(__file__).parent / relative_path


def app_log_path():
    """Persistent log file for full tracebacks (sidebar only shows one line)."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "FakeGPS.log")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Logs/FakeGPS.log")
    return os.path.expanduser("~/.fakegps.log")


def _dump_traceback(context):
    """Append the current traceback to app_log_path() for post-mortem."""
    try:
        import traceback as _tb
        with open(app_log_path(), "a", encoding="utf-8") as fh:
            fh.write(f"--- {context} @ {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
            fh.write(_tb.format_exc())
            fh.write("\n")
    except Exception:
        pass


def _js_literal(value):
    """Render *value* as a JavaScript string literal, quotes included.

    ``json.dumps`` emits a JSON string, which is also a valid JavaScript one,
    so it escapes quotes, backslashes, newlines and control characters
    correctly.  The hand-rolled ``.replace("'", "\\'")`` escaping this
    replaces only covered quotes: an exception message containing a newline
    (pymobiledevice3 tracebacks do) or a Windows path containing a backslash
    produced a JavaScript syntax error, ``evaluate_js`` raised, and the
    message never reached the UI at all.
    """
    return json.dumps(str(value), ensure_ascii=False)


def _js_call(function, *args):
    """Build a ``function(arg, ...)`` statement with every argument quoted."""
    return function + "(" + ", ".join(_js_literal(arg) for arg in args) + ")"


def _exception_chain(exc):
    """Return *exc* and everything it was raised ``from``, outermost first."""
    chain = []
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def _describe_error(exc):
    """Render an exception chain as a non-empty, human-readable string.

    ``core`` wraps device failures in ``ConnectionError("...: {last_error}")``,
    but some pymobiledevice3 exceptions (``StartServiceError``) call
    ``super().__init__()`` with no message at all, so that wrapped text came
    out empty and the user saw "failed after 3 attempts: " with nothing after
    it.  Naming the innermost exception fixes that.
    """
    root = _exception_chain(exc)[-1]
    name = type(root).__name__
    text = str(root).strip()
    return f"{name}: {text}" if text else name


def _device_failure_hint(exc, tunneld_ready):
    """Map a device-path exception onto the most likely actionable cause.

    The iOS 17+ path needs more than "a tunnel is running" -- Developer Mode
    and a mounted Developer Disk Image are separate prerequisites -- so
    reporting every failure as a tunneld problem sent users chasing the wrong
    thing.  Classifying on the innermost exception is what makes this
    reliable, because the outermost one is always our own generic wrapper.
    """
    from .core import last_ios_major

    chain = _exception_chain(exc)
    names = {type(item).__name__ for item in chain}
    text = " ".join(str(item) for item in chain)

    if names & {"StartServiceError", "InvalidServiceError", "DeviceFeatureNotSupportedError"}:
        return ("The device refused the developer service. iOS 16 and below need a "
                "Developer Disk Image mounted -- FakeGPS downloads and mounts it "
                "automatically, which requires network access and an unlocked "
                "device. iOS 17+ also needs Settings > Privacy & Security > "
                "Developer Mode. Unlock the device and retry.")
    if names & {"PasswordRequiredError", "PasswordProtectedError"} or "PasswordProtected" in text:
        return "Unlock the iPhone, tap Trust on the prompt, then retry."
    if names & {"UserDeniedPairingError", "InvalidHostIDError"} or "UserDenied" in text:
        return ("This computer is not trusted. On the iPhone open Settings > General > "
                "Transfer or Reset iPhone > Reset > Reset Location & Privacy, reconnect "
                "the cable and tap Trust, then retry.")
    if "NoDeviceConnectedError" in names:
        return "No iPhone found over USB. Reconnect the cable and retry."
    if names & {"BrokenPipeError", "IncompleteReadError", "ReadError", "WriteError",
                "ConnectionResetError", "RemoteDisconnected"}:
        # Almost always the developer-image stream being cut (device slept,
        # cable moved, network dropped) -- nothing to do with tunneld.
        return ("The USB session dropped mid-operation. Keep the device unlocked "
                "and connected and retry; if it happened during the developer "
                "image download, the image is cached after the first success.")
    if "Developer image" in text:
        # Same wording the mount itself logged, so the two can never drift.
        from .core import mount_advice
        return mount_advice()
    if "TunneldConnectionError" in names or "tunneld" in text.lower():
        return ("tunneld could not start automatically. Approve the password/UAC "
                "prompt and retry.")
    # iOS 16 and below never start tunneld, so "not running" is not a
    # diagnosis there -- only offer the prompt advice when the device could
    # actually be on the tunnel path.
    major = last_ios_major()
    if major is None:
        return ("FakeGPS could not confirm the iPhone's iOS version, so the "
                "cause is not clear. Reconnect the cable, unlock the phone and "
                "retry; the traceback saved to the log file says where it "
                "stopped.")
    if major >= 17 and not tunneld_ready():
        return ("tunneld could not start automatically. Approve the password/UAC "
                "prompt and retry.")
    return ("The iPhone rejected the operation. Keep it unlocked and connected "
            "and retry; the traceback saved to the log file names the exact "
            "step that failed.")


def _win_clipboard():
    """Return (write, read) callables for the Windows clipboard via ctypes.

    ``clip.exe`` is the usual shortcut, but it needs a byte-order mark for
    UTF-16 and silently garbles or drops non-ASCII input without one -- in a
    Chinese log that looks exactly like "Copy did nothing", while still
    exiting 0.  Writing CF_UNICODETEXT directly has no encoding guesswork and
    can be read back for an exact comparison.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    # Without these, HANDLEs are truncated to 32-bit on x64 and the copy
    # appears to work while corrupting the payload.
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [ctypes.c_uint]

    def write(text):
        if not user32.OpenClipboard(wintypes.HWND(0)):
            raise OSError(f"OpenClipboard failed ({ctypes.GetLastError()}); "
                          "another app may be holding the clipboard")
        try:
            user32.EmptyClipboard()
            payload = text.encode("utf-16-le") + b"\x00\x00"
            handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
            if not handle:
                raise OSError("GlobalAlloc returned no memory")
            locked = kernel32.GlobalLock(handle)
            if not locked:
                kernel32.GlobalFree(handle)
                raise OSError("GlobalLock failed")
            ctypes.memmove(locked, payload, len(payload))
            kernel32.GlobalUnlock(handle)
            # On success the clipboard owns the handle -- never free it here.
            if not user32.SetClipboardData(CF_UNICODETEXT, handle):
                kernel32.GlobalFree(handle)
                raise OSError(f"SetClipboardData failed ({ctypes.GetLastError()})")
        finally:
            user32.CloseClipboard()

    def read():
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        if not user32.OpenClipboard(wintypes.HWND(0)):
            return None
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            locked = kernel32.GlobalLock(handle)
            if not locked:
                return None
            try:
                size = kernel32.GlobalSize(handle)
                raw = ctypes.string_at(locked, size)
            finally:
                kernel32.GlobalUnlock(handle)
            return raw.decode("utf-16-le", "replace").rstrip("\x00")
        finally:
            user32.CloseClipboard()

    return write, read


_CONFIG_FILE = Path.home() / ".fakegps_config.json"


def build_banner():
    """A one-line identification of *this* artifact, for the on-screen log.

    Two different builds can carry the same version number, and a tester
    reporting "still broken" then cannot say which one they ran.  The frozen
    bundle's mtime is the PyInstaller build time, so it separates them.  adb is
    named too, because Android support lives or dies on whether the bundle
    carries it.
    """
    from . import android

    if getattr(sys, "frozen", False):
        try:
            stamp = time.strftime(
                "%Y-%m-%d %H:%M",
                time.localtime(os.path.getmtime(sys.executable)))
        except OSError:
            stamp = "unknown"
    else:
        stamp = "from source"
    adb = android.find_adb()
    return (f"FakeGPS {__version__} (built {stamp}) | adb: "
            + (adb if adb else "NOT FOUND -- Android is unavailable"))


class API:
    """Python API exposed to JavaScript via pywebview bridge."""

    def __init__(self):
        self._window = None
        self._active_sim = None
        self._gpx_future = None
        self._gpx_cancel = None
        self._gpx_thread = None
        self._scanning = False
        self._banner_logged = False
        self._op_lock = threading.Lock()
        self._active_op = None
        # A device operation that has produced nothing for this long is treated
        # as lost; see _claim.
        self._OP_STALE_AFTER = 600
        self._ready = threading.Event()

    def set_window(self, window):
        self._window = window

    def _claim(self, operation):
        """Start *operation* unless another device operation is in flight.

        Every iOS path opens its own lockdown connection, and the developer
        image download over that connection is not safe to run twice at once:
        the field log showed three Set-Location clicks producing three
        concurrent "Mounting..." lines and then BrokenPipeError.  A second
        click is refused instead of corrupting the first one's session.

        The claim carries its start time because a refused click is only good
        advice while the first operation is actually progressing.  The same
        field log then showed that one hung mount refusing every click for 32
        minutes and counting -- an app that is quietly dead.  Past
        ``_OP_STALE_AFTER`` the old operation is abandoned instead: its
        connection leaks, which is far cheaper than locking the user out.
        """
        now = time.monotonic()
        with self._op_lock:
            active = self._active_op
            if active is not None:
                name, started = active
                waited = int(now - started)
                if waited < self._OP_STALE_AFTER:
                    self._log(f"{name} is still running ({waited} s) -- "
                              f"{operation} ignored. Wait for it to finish.", "warn")
                    return False
                self._log(f"{name} has produced nothing for {waited} s, so it is "
                          f"being abandoned and {operation} started instead. If "
                          "this repeats, the iPhone's developer image download is "
                          "the step to look at.", "error")
            self._active_op = (operation, now)
        return True

    def _release(self):
        with self._op_lock:
            self._active_op = None

    def _scan_android(self):
        """Return ``(adb, usable_devices, note)`` for the Android side.

        *note* carries the reason an Android phone produced no usable target
        (adb missing, or a device stuck unauthorised).  Without it those cases
        are indistinguishable from "nothing plugged in".
        """
        from . import android

        adb_path = android.find_adb()
        if not adb_path:
            # Releases bundle platform-tools inside the app, so reaching here
            # means the bundle is incomplete -- an installed SDK is the only
            # way an ordinary user could get adb at all.
            return None, [], ("adb was not found. This build should ship its "
                              "own copy inside the app; reinstall the latest "
                              "package, or point FAKEGPS_ADB at a "
                              "platform-tools adb")
        adb = android.Adb(adb_path)
        try:
            devices = android.list_devices(adb)
        except android.AndroidError as exc:
            return adb, [], f"adb could not enumerate devices: {exc}"
        usable = [d for d in devices if d.usable]
        note = ""
        if not usable and devices:
            stuck = ", ".join(f"{d.serial[:10]} ({d.state})" for d in devices)
            note = (f"adb sees a device but cannot drive it: {stuck} — accept the "
                    "\"Allow USB debugging\" prompt on the phone")
        return adb, usable, note

    def _open_android_session(self):
        """Open (but do not start) an Android mock session, or None for iOS.

        An iPhone always wins, because that is the behaviour every existing
        build had and the frontend offers no way to choose between devices:
        #deviceSelect has no change handler and no serial is ever passed back.
        """
        from . import android

        ios_present = None
        try:
            from pymobiledevice3.usbmux import list_devices as list_usbmux
            from .core import run_async
            ios_present = bool(run_async(list_usbmux()))
        except Exception as exc:
            # Windows without Apple's Mobile Device Service fails here, and an
            # unknown iPhone must not be treated as a present one -- that would
            # send an Android-only user down the iOS path and report an
            # iOS-shaped error.
            self._log(f"iPhone enumeration failed: {exc}", "warn")
        if ios_present:
            return None

        adb, usable, note = self._scan_android()
        if note:
            self._log(note, "warn")
        if not usable:
            return None
        device = usable[0]
        name = device.model or f"{device.serial[:8]}..."
        self._log(f"Target: {name} via adb (no iPhone connected)")
        return android.open_session(adb, device.serial, name=name)

    def _is_android_session(self):
        from . import android
        sim = self._active_sim
        return sim if isinstance(sim, android.MockSession) else None

    def _android_teardown_target(self):
        """An Android phone to drop test providers from, when no session ran.

        After an app restart the mock is still live on the phone but this
        process holds no MockSession, and without this the Android user's
        "Restore Real GPS" would fall through to the iOS path and fail.
        """
        from . import android

        ios_present = False
        try:
            from pymobiledevice3.usbmux import list_devices as list_usbmux
            from .core import run_async
            ios_present = bool(run_async(list_usbmux()))
        except Exception as exc:
            # "Cannot enumerate the iPhone" is not "an iPhone is connected".
            # Treating the two alike made Restore Real GPS fall through to the
            # iOS path on any host without Apple's Mobile Device Service -- the
            # *only* host an Android user has -- and the phone was left mocked.
            self._log(f"iPhone enumeration failed: {exc}", "warn")
        if ios_present:
            return None
        adb, usable, _note = self._scan_android()
        if adb is None or not usable:
            return None
        device = usable[0]
        return adb.for_device(device.serial), (device.model or f"{device.serial[:8]}...")

    def _android_died(self, session, message):
        """Report a mock that stopped holding on its own.

        The injection thread is the only thing keeping the phone mocked, so if
        it gives up the badge must stop claiming the location is active --
        otherwise the user believes the spoof is live while the device reports
        its real GPS.  Ignored when a later operation has already replaced this
        session: that thread finishing then is not a failure of the new set.
        """
        if self._active_sim is not session:
            return
        self.stop_gpx()
        self._log(f"Android mock stopped: {message}", "error")
        self._js(_js_call("showToast", "Mock stopped — see the log", "error"))
        self._js("locationFailed()")

    def _cleanup_active_sim(self):
        """Close previous location simulation to free the DVT session."""
        if self._active_sim:
            sim = self._active_sim
            self._active_sim = None
            from . import android
            if isinstance(sim, android.MockSession):
                try:
                    sim.stop()
                except android.AndroidError:
                    pass
                return
            try:
                ios_major = sim.get("ios_major", 0)
                if ios_major >= 17:
                    # iOS 17+: close LocationSimulation and DvtProvider
                    loc_sim = sim.get("sim")
                    provider = sim.get("provider")
                    if loc_sim:
                        from .core import run_async
                        run_async(loc_sim.__aexit__(None, None, None))
                    if provider:
                        from .core import run_async
                        run_async(provider.__aexit__(None, None, None))
                else:
                    # iOS <17: close lockdown
                    from .core import run_async
                    lockdown = sim.get("lockdown")
                    if lockdown:
                        run_async(lockdown.close())
            except Exception:
                pass

    def _js(self, code):
        """Evaluate JavaScript in the webview."""
        if self._window:
            self._window.evaluate_js(code)

    def _log(self, message, level=None):
        """Append a line to the in-app log with safe quoting."""
        if level is None:
            self._js(_js_call("logMsg", message))
        else:
            self._js(_js_call("logMsg", message, level))

    # ── Device Management ──

    def refresh_devices(self):
        """Scan for connected phones over both transports and update the UI."""
        from . import android
        from .core import DeviceInfo, list_connected_devices, run_async

        if self._scanning:
            # Each click used to spawn its own scan thread; a field log showed
            # thirteen scans inside two seconds from one impatient user, each
            # of which re-ran adb and the iPhone enumeration.
            return
        self._scanning = True

        def _worker():
            try:
                if not self._banner_logged:
                    self._banner_logged = True
                    self._log(build_banner())
                devices = []
                try:
                    devices = run_async(list_connected_devices())
                except Exception as e:
                    # A broken iPhone transport -- no Apple Mobile Device
                    # Service on Windows, for instance -- must not also hide
                    # Android phones, so report it and carry on.
                    self._log(f"iPhone scan failed: {_describe_error(e)}", "warn")
                adb, android_devices, note = self._scan_android()
                infos = list(devices)
                for d in android_devices:
                    try:
                        release, _api = android.os_version(adb.for_device(d.serial))
                    except android.AndroidError:
                        release = "Unknown"
                    infos.append(DeviceInfo(udid=d.serial,
                                            name=d.model or f"{d.serial[:8]}...",
                                            os_version=release,
                                            platform="android"))
                if not infos:
                    self._js("updateDeviceList([])")
                    if note:
                        self._log(note, "warn")
                    self._log('No devices found. Check Apple Devices/ADB and USB trust.')
                    return
                for d in infos:
                    # A device name is user-controlled and routinely contains an
                    # apostrophe ("John's iPhone"), which used to inject a syntax
                    # error here and abort the refresh before the list was sent.
                    self._log(f"Device: {d.label} | UDID: {d.udid[:12]}...")
                devs_json = json.dumps([{
                    "udid": d.udid,
                    "name": d.name,
                    "platform": d.platform,
                    "label": d.label
                } for d in infos])
                self._js(f"updateDeviceList({devs_json})")
                if note:
                    self._log(note, "warn")
                if android_devices:
                    self._log(f"Found {len(android_devices)} Android device(s) via adb.",
                              "success")
                if devices:
                    # "iPhone" is wrong for the iPad this same path serves.
                    self._log(f"Found {len(devices)} iOS device(s).", "success")
            except Exception as e:
                err = _describe_error(e)
                self._js(_js_call("setDeviceError", err))
                self._log(f"Device scan error: {err}", "error")
            finally:
                self._scanning = False

        threading.Thread(target=_worker, daemon=True).start()

    # ── Location ──

    def set_location(self, lat, lng):
        """Set simulated GPS location on the connected phone."""
        from . import android
        from .core import set_location, check_tunneld_running, run_async

        if not self._claim("Set location"):
            # A refused duplicate click is not a failed one.  Reporting it as
            # locationFailed() told the UI to drop the "location active" badge
            # even though the spoof from the previous click was still holding,
            # and printed "Failed" while the first operation was merely still
            # downloading the developer image -- which is what the field user
            # read as "肿么还 failed 了".  The hint stays on "Setting location...",
            # which is the truth, and the in-flight operation resolves it.
            self._js("showToast('A location operation is already running: "
                     "this click was ignored', 'info')")
            return

        if self._gpx_cancel is not None:
            self._release()
            self._js("showToast('Stop GPX playback before setting a point.', 'info')")
            return

        # Clean up previous simulation if any
        self._cleanup_active_sim()

        # Coerce to float (JS might pass strings)
        try:
            lat = float(lat)
            lng = float(lng)
        except (TypeError, ValueError) as e:
            self._release()
            self._log(f"Invalid coordinates: {e}", "error")
            self._js("locationFailed()")
            return

        def _worker():
            try:
                self._log(f"Setting location: {lat}, {lng}")
                session = self._open_android_session()
                if session is not None:
                    # Held alive because the mock only persists while a thread
                    # keeps re-injecting it.  Registered before start() so the
                    # very first tick's failure is reported too.
                    self._active_sim = session
                    session.on_die = (lambda message, s=session:
                                      self._android_died(s, message))
                    session.start(lat, lng)
                    self._log(f"Location set to ({lat}, {lng}) on {session.label} "
                              f"[API {session.api}]", "success")
                    self._js("showToast('Location set!', 'success')")
                    self._js(f"showLocationActive({lat}, {lng})")
                    return
                result = run_async(set_location(lat, lng))
                # Keep references alive so the simulation persists
                self._active_sim = result
                ios_major = result.get("ios_major", "?")
                self._log(f"Location set to ({lat}, {lng}) [iOS {ios_major}]", "success")
                self._js("showToast('Location set!', 'success')")
                self._js(f"showLocationActive({lat}, {lng})")
            except Exception as e:
                _dump_traceback("set_location")
                err = _describe_error(e)
                self._log(f"Set location error: {err}", "error")
                self._js(_js_call("showToast", f"Failed: {err}", "error"))
                self._js("locationFailed()")
                self._log(f"Full traceback saved to {app_log_path()}", "warn")
                # An AndroidError already names its own remedy; the tunneld
                # hint below is iOS-only and would misdirect.
                if not isinstance(e, android.AndroidError):
                    self._log(_device_failure_hint(e, check_tunneld_running), "warn")
            finally:
                self._release()

        threading.Thread(target=_worker, daemon=True).start()

    def clear_location(self):
        """Clear simulated location (restore real GPS)."""
        from .core import clear_location, run_async

        if not self._claim("Restore location"):
            self._js("showToast('Device busy. Retry restore when the operation finishes.', 'info')")
            return

        def _worker():
            from . import android
            try:
                self._js("document.getElementById('coordsHint').textContent = 'Stopping simulation...'")
                self._stop_and_wait_for_gpx()
                session = self._is_android_session()
                # Clean up active simulation first; a running MockSession
                # tears its own providers down there, so only the no-session
                # case needs a device.
                self._cleanup_active_sim()
                target = None
                if session is not None:
                    target = (session.label, None)
                else:
                    resolved = self._android_teardown_target()
                    if resolved is not None:
                        device_adb, name = resolved
                        target = (f"{name} (Android)", device_adb)

                self._log("Restoring real location...")
                if target is not None:
                    label, device_adb = target
                    if device_adb is not None:
                        android.remove_test_providers(device_adb)
                    # Dropping our own test providers is the most a host may
                    # do on Android: if the phone has some *other* app
                    # designated as its mock provider, real GPS is still
                    # masked, so claiming "restored" here would be false.
                    self._log(f"FakeGPS test providers removed from {label}. If "
                              "another mock-location app is selected on the phone, "
                              "clear it there too.", "success")
                    self._js(_js_call("showToast", "Mock removed", "success"))
                    self._js("document.getElementById('coordsHint')"
                             ".textContent = 'Mock removed'")
                else:
                    run_async(clear_location())
                    message = "Stop command sent. Wait for a fresh location in Maps."
                    self._log(message, "success")
                    self._js(_js_call("showToast", message, "success"))
                    self._js("document.getElementById('coordsHint').textContent = "
                             "'Simulation stopped. Check Maps for a fresh location.'")
                self._js("hideLocationActive()")
            except Exception as e:
                _dump_traceback("clear_location")
                err = _describe_error(e)
                self._log(f"Error: {err}", "error")
                self._js("document.getElementById('coordsHint').textContent = "
                         "'Restore failed. Check the connection and retry.'")
                self._js(_js_call("showToast", f"Restore failed: {err}", "error"))
            finally:
                self._release()

        threading.Thread(target=_worker, daemon=True).start()

    # ── GPX ──

    def browse_gpx(self):
        """Open file dialog to select a GPX file."""
        import webview

        def _worker():
            try:
                result = webview.windows[0].create_file_dialog(
                    webview.OPEN_DIALOG,
                    file_types=('GPX Files (*.gpx)',)
                )
                if result:
                    path = result[0] if isinstance(result, (list, tuple)) else str(result)
                    # Forward slashes read better in the UI and are accepted by
                    # every OS path API the playback path goes through.
                    display_path = path.replace("\\", "/")
                    self._js(_js_call("setGpxPath", display_path))
            except Exception as e:
                self._log(f"File dialog error: {e}", "error")

        threading.Thread(target=_worker, daemon=True).start()

    def play_gpx(self, path, speed_kmh=5.0):
        """Register cancellation before scanning, including for an immediate Stop."""
        import concurrent.futures
        from . import android
        from .core import play_gpx_file, run_async_cancellable

        cancel = threading.Event()

        def progress(index, total, lat, lon):
            if not cancel.is_set():
                self._js(f"gpxProgress({index}, {total}, {lat}, {lon})")

        def _worker():
            outcome = "stopped"
            try:
                session = self._is_android_session() or self._open_android_session()
                if cancel.is_set():
                    return
                self._log(f"Playing GPX: {path}")
                if session is not None:
                    self._active_sim = session
                    session.on_die = lambda message: self._android_died(session, message)
                    if not session.alive:
                        session.begin()
                    android.play_gpx(session, path, speed_kmh, cancel=cancel, progress=progress)
                else:
                    self._cleanup_active_sim()
                    if cancel.is_set():
                        return
                    future = run_async_cancellable(
                        play_gpx_file(path, speed_kmh=speed_kmh, progress=progress))
                    self._gpx_future = future
                    if cancel.is_set():
                        future.cancel()
                    self._active_sim = future.result()
                if not cancel.is_set():
                    outcome = "finished"
            except concurrent.futures.CancelledError:
                pass
            except Exception as exc:
                outcome = "failed"
                _dump_traceback("play_gpx")
                self._log(f"GPX error: {_describe_error(exc)}", "error")
            finally:
                self._gpx_future = None
                self._gpx_cancel = None
                self._js(f"gpxFinished({_js_literal(outcome)}, {json.dumps(self._active_sim is not None)})")

        with self._op_lock:
            if self._gpx_cancel is not None:
                return
            if self._active_op is None:
                self._gpx_cancel = cancel
                self._gpx_thread = threading.Thread(target=_worker, daemon=True)
                self._gpx_thread.start()
                return
        self._log("Device busy. Retry GPX after the current operation.", "warn")
        self._js("gpxFinished('failed')")

    def stop_gpx(self):
        cancel = self._gpx_cancel
        if cancel is not None:
            cancel.set()
        future = self._gpx_future
        if future is not None:
            future.cancel()

    def _stop_and_wait_for_gpx(self):
        self.stop_gpx()
        worker = self._gpx_thread
        if worker and worker.is_alive():
            worker.join(timeout=15)
            if worker.is_alive():
                raise TimeoutError("GPX is still stopping. Retry restore.")

    # ── AMap Key ──

    def get_amap_key(self):
        """Return the saved AMap key (called from JS on init)."""
        if _CONFIG_FILE.exists():
            try:
                config = json.loads(_CONFIG_FILE.read_text(encoding="utf-8"))
                return config.get("amap_key", "")
            except Exception:
                pass
        return ""

    def save_amap_key(self, key):
        """Save AMap API key to config file."""
        config = {}
        if _CONFIG_FILE.exists():
            try:
                config = json.loads(_CONFIG_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        config["amap_key"] = key
        _CONFIG_FILE.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    def clear_amap_key(self):
        """Remove AMap API key from config."""
        config = {}
        if _CONFIG_FILE.exists():
            try:
                config = json.loads(_CONFIG_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        config.pop("amap_key", None)
        _CONFIG_FILE.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    # ── Utilities ──

    def copy_text(self, text):
        """Copy text using the native OS clipboard (navigator.clipboard
        requires a HTTPS secure context which pywebview local HTML doesn't have).

        Returns the outcome, and verifies it by reading the clipboard back.
        A field report said "clicked Copy, nothing was copied" while the log
        showed no failure line: ``clip.exe`` and ``pbcopy`` exit 0 without
        guaranteeing the pasteboard holds our bytes, so an exit code could not
        answer the question.  The read-back makes the claim testable, and the
        log line names the backend and the character count.
        """
        import subprocess

        text = "" if text is None else str(text)
        backend = None
        copied = None

        if sys.platform == 'win32':
            try:
                write, read = _win_clipboard()
                write(text)
                backend = "CF_UNICODETEXT"
                copied = read()
            except Exception as exc:
                self._log(f"Native clipboard unavailable ({exc}); using clip.exe",
                          "warn")

        if backend is None:
            if sys.platform == 'darwin':
                write_cmd, read_cmd, encoding = ['pbcopy'], ['pbpaste'], 'utf-8'
            elif sys.platform == 'win32':
                write_cmd = ['clip.exe']
                # utf-16 emits the byte-order mark clip.exe needs for Chinese.
                read_cmd, encoding = None, 'utf-16'
            else:
                write_cmd = ['xclip', '-selection', 'clipboard']
                read_cmd = write_cmd + ['-o']
                encoding = 'utf-8'
            try:
                process = subprocess.run(write_cmd, input=text.encode(encoding),
                                         timeout=5)
                if process.returncode != 0:
                    self._log(f"Clipboard write failed: {write_cmd[0]} exited "
                              f"{process.returncode}", "error")
                    return False
                backend = write_cmd[0]
                if read_cmd is not None:
                    read_proc = subprocess.run(read_cmd, capture_output=True,
                                               timeout=5)
                    if read_proc.returncode == 0:
                        copied = read_proc.stdout.decode(encoding, "replace")
            except (OSError, subprocess.SubprocessError) as exc:
                self._log(f"Clipboard write failed ({write_cmd[0]}): {exc}",
                          "error")
                return False

        if copied is None:
            # Nothing to compare against -- report the write, not a verdict.
            self._log(f"Copied {len(text)} characters via {backend} "
                      "(read-back unavailable)", "warn")
            return True
        # Tolerate the trailing-newline and CR/LF differences clipboard
        # utilities introduce, but a read-back that does not hold our text at
        # all means the clipboard still contains whatever was there before.
        wanted = text.strip()
        if wanted in copied.strip() or (wanted and copied.strip() in wanted):
            self._log(f"Copied {len(text)} characters via {backend}.", "success")
            return True
        self._log(f"Clipboard read-back does not match what FakeGPS sent "
                  f"({len(text)} characters in, {len(copied)} back via "
                  f"{backend}). Nothing usable was copied.", "error")
        return False

    # ── Updates ──

    @staticmethod
    def _version_tuple(value):
        """Return a comparable version tuple without adding a runtime dependency."""
        parts = str(value or "").lstrip("vV").split(".")
        numbers = []
        for part in parts[:4]:
            digits = "".join(ch for ch in part if ch.isdigit())
            numbers.append(int(digits or 0))
        return tuple(numbers + [0] * (4 - len(numbers)))

    def check_for_update(self):
        """Return latest release metadata and download URLs when a newer version exists."""
        request = urllib.request.Request(
            _LATEST_RELEASE_URL,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "FakeGPS"},
        )
        try:
            with urllib.request.urlopen(request, timeout=6) as response:
                release = json.load(response)
            tag = str(release.get("tag_name", ""))
            version = tag.lstrip("vV")
            if not tag or self._version_tuple(version) <= self._version_tuple(__version__):
                return {"available": False, "version": __version__}
            wanted = "FakeGPS-macOS.dmg" if sys.platform == "darwin" else "FakeGPS-Windows-Setup.exe"
            asset = next((a for a in release.get("assets", []) if a.get("name") == wanted), None)
            if not asset:
                return {"available": False, "version": version, "error": "No compatible update package"}
            return {
                "available": True,
                "version": version,
                "tag": tag,
                "asset_name": wanted,
                "urls": [u for u in (f"{_MIRROR_BASE_URL}/{wanted}", asset.get("browser_download_url", "")) if u],
            }
        except (OSError, ValueError, urllib.error.URLError) as exc:
            return {"available": False, "version": __version__, "error": str(exc)}

    def update_app(self):
        """Download and install the selected platform update in the background."""
        def _worker():
            info = self.check_for_update()
            if not info.get("available"):
                self._js("showToast('No newer version is available', 'info')")
                return
            try:
                suffix = ".dmg" if sys.platform == "darwin" else ".exe"
                download_path = _download_first(info["urls"], suffix)
                if sys.platform == "win32":
                    subprocess.Popen([
                        download_path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                        "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS",
                    ], close_fds=True)
                    self._js("showToast('Update downloaded. FakeGPS will restart shortly.', 'success')")
                    threading.Timer(1.0, lambda: os._exit(0)).start()
                elif sys.platform == "darwin":
                    app_path = Path(sys.executable).resolve().parents[2]
                    mount_path = tempfile.mkdtemp(prefix="fakegps-update-mount-")
                    helper = "\n".join([
                        "#!/bin/sh", "set -eu",
                        f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 1; done",
                        f"hdiutil attach -nobrowse -readonly -mountpoint {shlex.quote(mount_path)} {shlex.quote(download_path)} >/dev/null",
                        f"ditto {shlex.quote(mount_path + '/FakeGPS.app')} {shlex.quote(str(app_path))}",
                        f"hdiutil detach {shlex.quote(mount_path)} >/dev/null || true",
                        f"rm -f {shlex.quote(download_path)}",
                        f"open {shlex.quote(str(app_path))}",
                        'rm -f "$0"', "",
                    ])
                    helper_fd, helper_name = tempfile.mkstemp(prefix="fakegps-update-", suffix=".sh")
                    os.close(helper_fd)
                    helper_path = Path(helper_name)
                    helper_path.write_text(helper, encoding="utf-8")
                    helper_path.chmod(0o700)
                    subprocess.Popen(["/bin/sh", str(helper_path)], start_new_session=True)
                    self._js("showToast('Update downloaded. FakeGPS will restart shortly.', 'success')")
                    threading.Timer(0.5, lambda: os._exit(0)).start()
                else:
                    subprocess.Popen(["xdg-open", download_path])
            except Exception as exc:
                _dump_traceback("update_app")
                message = _describe_error(exc)
                self._js(_js_call("showToast", f"Update failed: {message}", "error"))

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "started": True}


def main():
    import webview

    api = API()
    html_path = _resource_path("ui.html")
    html_content = html_path.read_text(encoding="utf-8").replace("__VERSION__", __version__)

    window = webview.create_window(
        title=f"FakeGPS v{__version__}",
        html=html_content,
        js_api=api,
        width=1280,
        height=800,
        min_size=(960, 600),
        background_color="#0a0e17",
    )
    api.set_window(window)
    # Let core narrate slow device steps (developer image download/mount) into
    # the on-screen log instead of leaving the user staring at a frozen UI.
    from .core import set_progress_sink
    set_progress_sink(api._log)

    def on_closed():
        # Cleanup active simulation and restore real GPS on close
        api.stop_gpx()
        api._cleanup_active_sim()
        try:
            from .core import clear_location, run_async
            run_async(clear_location())
        except Exception:
            pass

    window.events.closed += on_closed

    webview.start(debug=False)


if __name__ == "__main__":
    main()
