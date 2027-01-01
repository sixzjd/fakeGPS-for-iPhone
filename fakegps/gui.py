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
from pathlib import Path

from . import __version__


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
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p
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
        self._devices = set()
        self._target = None
        self._pending_fix = None
        self._target_label = ""
        self._active_point = None
        # Keep each unselected device's transport alive, including Android's
        # injection thread and the iOS DVT connection.
        self._background_sims = {}
        self._active_sim = None
        self._gpx_future = None
        self._gpx_cancel = None
        self._gpx_thread = None
        self._scan_lock = threading.Lock()
        self._last_usb = None
        self._android_names = {}
        self._banner_logged = False
        self._op_lock = threading.Lock()
        self._active_op = None
        # A device operation that has produced nothing for this long is treated
        # as lost; see _claim.
        self._OP_STALE_AFTER = 600
        self._ready = threading.Event()

    def set_window(self, window):
        self._window = window

    def _claim(self, operation, pending=None):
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
            if pending is not None and (pending is not self._pending_fix or
                                        pending[0] != self._target or self._active_sim or
                                        self._gpx_cancel or now >= pending[2]):
                return False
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
            self._pending_fix = None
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
        blocked = [d for d in devices if not d.usable]
        notes = []
        for d in blocked:
            hint = ("Unlock and allow USB debugging" if d.state == "unauthorized"
                    else "Reconnect USB and check debugging")
            notes.append(f"{d.model or d.serial[:8]} ({d.state}) — {hint}")
        if not devices and android.xiaomi_usb_present():
            notes.append("Enable USB debugging in Developer mode.")
        note = "\n".join(notes)
        return adb, usable, note

    def select_device(self, platform, serial, include_state=False):
        target = (platform, serial)
        with self._op_lock:
            if target not in self._devices:
                return "Refresh devices and try again."
            if target != self._target:
                if self._gpx_cancel:
                    return "Stop GPX playback before switching devices."
                if self._active_op:
                    return "Wait for the current operation to finish."
                if self._active_sim is not None:
                    self._background_sims[self._target] = (self._active_sim, self._active_point)
                self._active_sim, self._active_point = self._background_sims.pop(target, (None, None))
                self._pending_fix = None
                self._target = target
                self._target_label = self._android_names.get(serial, "") if platform == "android" else "iPhone"
            if include_state:
                return {"point": self._active_point if self._active_sim is not None else None,
                        "background": list(self._background_sims)}
        return ""

    def _ios_serial(self):
        return self._target[1] if self._target and self._target[0] == "ios" else None

    def _selected_android(self):
        adb, usable, _ = self._scan_android()
        device = next((d for d in usable if d.serial == self._target[1]), None)
        if not device:
            raise ConnectionError("所选安卓设备已断开，请重新连接。 / Selected Android device disconnected.")
        return adb.for_device(device.serial), self._android_names.get(
            device.serial, device.model or device.serial[:8])

    def _open_android_session(self):
        from . import android

        # A phone can be connected after the startup scan. Bind its identity
        # before opening either transport, including for the first GPX point.
        if self._target is None:
            with self._scan_lock:
                if self._target is None:
                    self._scan_and_publish()
        if self._target is None:
            if self._devices:
                raise android.AndroidError("请先选择设备。 / Choose a device first.")
            raise ConnectionError("No device connected. Connect a phone and refresh devices.")
        if self._ios_serial():
            return None
        adb, name = self._selected_android()
        return android.open_session(adb, self._target[1], name=name)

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

        if self._target:
            return None if self._ios_serial() else self._selected_android()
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
        with self._op_lock:
            background = self._active_sim is not session
            if background:
                # A background phone going offline must not stop foreground GPX.
                key = next((target for target, (sim, _) in self._background_sims.items()
                            if sim is session), None)
                if key is None:
                    return
                del self._background_sims[key]
            else:
                self._active_sim = self._active_point = None
                resume = ("disconnected" in message.lower() and session.stream is not None
                          and session._target is not None and not self._gpx_cancel
                          and self._target == ("android", session.adb.serial))
                if resume:
                    self._pending_fix = (self._target, session._target, time.monotonic() + 45)
        if background:
            self._log(f"Background Android mock stopped: {message}", "error")
            self._js(_js_call("backgroundStopped", *key))
            return
        self.stop_gpx()
        self._log(f"Android mock stopped: {message}", "error")
        if resume:
            self._js(_js_call("waitingForAndroid", session.name or "Android"))
        else:
            self._js(_js_call("showToast", "Mock stopped — see the log", "error"))
            self._js("locationFailed()")

    def _resume_android(self, serials):
        with self._op_lock:
            pending = self._pending_fix
            if not pending or self._active_op:
                return
            expired = time.monotonic() >= pending[2]
            if expired:
                self._pending_fix = None
        if expired:
            self._js("locationFailed()")
        elif pending[0][1] in serials:
            self._start_location(*pending[1], pending=pending)

    def _cleanup_active_sim(self, *, report_errors=False):
        """Close previous location simulation to free the DVT session."""
        if self._active_sim:
            sim = self._active_sim
            self._active_sim = None
            self._active_point = None
            self._close_sim(sim, report_errors=report_errors)

    @staticmethod
    def _close_sim(sim, *, report_errors=False):
        from . import android
        if isinstance(sim, android.MockSession):
            try:
                sim.stop()
            except android.AndroidError:
                if report_errors:
                    raise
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

    def _close_all_sims(self):
        from .core import clear_location, run_async
        self._stop_and_wait_for_gpx()
        with self._op_lock:
            sessions = self._background_sims
            self._background_sims = {}
            if self._active_sim is not None:
                sessions[self._target] = (self._active_sim, self._active_point)
            self._active_sim = self._active_point = self._pending_fix = None
        restore = self.get_preferences()["restoreOnExit"]
        for target, (sim, _) in sessions.items():
            self._close_sim(sim)
            if restore and target and target[0] == "ios":
                try:
                    run_async(clear_location(serial=target[1]))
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

    def poll_devices(self):
        """Refresh only on transport changes, without interrupting the picker."""
        if not self._scan_lock.acquire(blocking=False):
            return
        try:
            try:
                from pymobiledevice3.usbmux import list_devices
                from .core import run_async
                ios = sorted(d.serial for d in run_async(list_devices()))
            except Exception:
                ios = []
            _, ready, note = self._scan_android()
            state = (ios, sorted(d.serial for d in ready), note)
            if state != self._last_usb:
                self._scan_and_publish()
                self._last_usb = state
            self._resume_android(state[1])
        finally:
            self._scan_lock.release()

    def refresh_devices(self):
        """Scan for connected phones over both transports and update the UI."""
        if not self._scan_lock.acquire(blocking=False):
            return

        def _worker():
            try:
                self._scan_and_publish()
            except Exception as e:
                err = _describe_error(e)
                self._js(_js_call("setDeviceError", err))
                self._log(f"Device scan error: {err}", "error")
            finally:
                self._scan_lock.release()

        threading.Thread(target=_worker, daemon=True).start()

    def _scan_and_publish(self):
        from . import android
        from .core import DeviceInfo, list_connected_devices, run_async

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
        self._last_usb = (sorted(d.udid for d in devices),
                          sorted(d.serial for d in android_devices), note)
        infos = list(devices)
        names = {}
        for d in android_devices:
            names[d.serial] = android.device_name(adb.for_device(d.serial), d.model or d.serial[:8])
            try:
                release, _api = android.os_version(adb.for_device(d.serial))
            except android.AndroidError:
                release = "Unknown"
            infos.append(DeviceInfo(udid=d.serial,
                                    name=names[d.serial],
                                    os_version=release,
                                    platform="android"))
        with self._op_lock:
            self._android_names = names
            self._devices = {(d.platform, d.udid) for d in infos}
            # An unplugged phone keeps its identity until explicit selection.
            # Never direct an operation to the first remaining USB device.
            if self._target is None and infos:
                self._target = (infos[0].platform, infos[0].udid)
            background = set(self._background_sims)
            selected = self._target
            current = next((d for d in infos if (d.platform, d.udid) == selected), None)
            if current:
                self._target_label = current.name
            elif selected:
                note = (self._target_label or selected[0]) + " disconnected. Reconnect or choose a device."
        self._js(_js_call("showDeviceHint", note))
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
            "selected": (d.platform, d.udid) == selected,
            "background": (d.platform, d.udid) in background,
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

    # ── Location ──

    def set_location(self, lat, lng):
        """Set simulated GPS location on the connected phone."""
        self._start_location(lat, lng)

    def _start_location(self, lat, lng, pending=None):
        from . import android
        from .core import set_location, check_tunneld_running, run_async

        if not self._claim("Set location", pending):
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
                    try:
                        session.start(lat, lng)
                    except Exception:
                        self._active_sim = None
                        raise
                    self._active_point = (lat, lng)
                    message = ("Android confirmed mock coordinates" if session.verified
                               else "Coordinates sent. Android readback unavailable")
                    level = "success" if session.verified else "warn"
                    self._log(f"{message} on {session.label} "
                              f"({', '.join(session.providers)})", level)
                    self._js(_js_call("showToast", message, "success" if session.verified else "info"))
                    self._js(f"showLocationActive({lat}, {lng}, true, {json.dumps(message)})")
                    return
                result = run_async(set_location(lat, lng, serial=self._ios_serial()))
                # Keep references alive so the simulation persists
                self._active_sim = result
                self._active_point = (lat, lng)
                ios_major = result.get("ios_major", "?")
                self._log(f"Location set to ({lat}, {lng}) [iOS {ios_major}]", "success")
                self._js("showToast('Location set!', 'success')")
                self._js(f"showLocationActive({lat}, {lng})")
            except Exception as e:
                # A flapping USB port can vanish again during provider setup.
                # Retry only a previous fixed point, without extending its deadline.
                msg = str(e).lower()
                if pending is not None and (isinstance(e, ConnectionError) or
                        (isinstance(e, android.AndroidError) and (
                            ("device" in msg and "not found" in msg) or
                            any(t in msg for t in ("offline", "disconnected", "no devices",
                                                  "transport error", "connection reset"))))):
                    with self._op_lock:
                        retry = (self._target == pending[0] and time.monotonic() < pending[2]
                                 and self._active_sim is None and self._pending_fix is None)
                        if retry:
                            self._pending_fix = pending
                    if retry:
                        self._log("USB disconnected again during restore. Waiting for the same Android device.", "warn")
                        return
                _dump_traceback("set_location")
                err = _describe_error(e)
                self._log(f"Set location error: {err}", "error")
                self._js(_js_call("showToast", f"Failed: {err}", "error"))
                self._js("locationFailed()")
                self._log(f"Full traceback saved to {app_log_path()}", "warn")
                # An AndroidError already names its own remedy; the tunneld
                # hint below is iOS-only and would misdirect.
                if not isinstance(e, android.AndroidError) and self._ios_serial():
                    self._log(_device_failure_hint(e, check_tunneld_running), "warn")
            finally:
                self._release()

        threading.Thread(target=_worker, daemon=True).start()

    def clear_location(self):
        """Clear simulated location (restore real GPS)."""
        from .core import clear_location, run_async

        with self._op_lock:
            cancelled = self._pending_fix is not None
            self._pending_fix = None
            unselected = self._target is None and bool(self._devices)
        if cancelled and not self._active_sim:
            self._js("resumeCancelled()")
            return
        if unselected and not self._active_sim:
            self._js("requireDevice()")
            return
        if not self._claim("Restore location"):
            self._js("showToast('Device busy. Retry restore when the operation finishes.', 'info')")
            return

        def _worker():
            from . import android
            try:
                self._js("document.getElementById('coordsHint').textContent = translate('Stopping simulation...')")
                self._stop_and_wait_for_gpx()
                session = self._is_android_session()
                # Clean up active simulation first; a running MockSession
                # tears its own providers down there, so only the no-session
                # case needs a device.
                self._cleanup_active_sim(report_errors=True)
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
                             ".textContent = translate('Mock removed')")
                else:
                    run_async(clear_location(serial=self._ios_serial()))
                    message = "Stop command sent. Wait for a fresh location in Maps."
                    self._log(message, "success")
                    self._js(_js_call("showToast", message, "success"))
                    self._js("document.getElementById('coordsHint').textContent = "
                             "translate('Simulation stopped. Check Maps for a fresh location.')")
                self._js("hideLocationActive()")
            except Exception as e:
                _dump_traceback("clear_location")
                err = _describe_error(e)
                self._log(f"Error: {err}", "error")
                self._js("document.getElementById('coordsHint').textContent = "
                         "translate('Restore failed. Check the connection and retry.')")
                self._js(_js_call("showToast", f"Restore failed: {err}", "error"))
            finally:
                self._release()

        threading.Thread(target=_worker, daemon=True).start()

    # ── GPX ──

    def browse_gpx(self, path=""):
        """List only folders and GPX tracks for the embedded file chooser."""
        try:
            folder = Path(path).expanduser().resolve() if path else Path.home()
            if folder.is_file():
                if folder.suffix.lower() != ".gpx":
                    return {"error": "Choose a .gpx file."}
                return {"file": str(folder)}
            folders, tracks = [], []
            with os.scandir(folder) as entries:
                for item in entries:
                    if item.name.startswith("."):
                        continue
                    try:
                        if item.is_dir():
                            folders.append(item.name)
                        elif item.name.lower().endswith(".gpx") and item.is_file():
                            tracks.append(item.name)
                    except OSError:
                        continue
            return {"path": str(folder), "parent": str(folder.parent),
                    "separator": os.sep, "folders": sorted(folders, key=str.casefold),
                    "tracks": sorted(tracks, key=str.casefold)}
        except (OSError, RuntimeError, ValueError):
            return {"error": "Cannot open this path. Check the path and access permissions."}

    def play_gpx(self, path, speed_kmh=5.0):
        """Register cancellation before scanning, including for an immediate Stop."""
        import concurrent.futures
        from . import android
        from .core import play_gpx_file, run_async_cancellable

        cancel = threading.Event()

        def progress(index, total, lat, lon):
            if not cancel.is_set():
                self._active_point = (lat, lon)
                self._js(f"gpxProgress({index}, {total}, {lat}, {lon})")

        def _worker():
            outcome = "stopped"
            try:
                session = self._is_android_session() or self._open_android_session()
                if cancel.is_set():
                    return
                self._log(f"Playing GPX: {path}")
                if session is not None:
                    session.on_die = lambda message: self._android_died(session, message)
                    if not session.alive:
                        session.begin()
                    self._active_sim = session
                    android.play_gpx(session, path, speed_kmh, cancel=cancel, progress=progress)
                else:
                    self._cleanup_active_sim()
                    if cancel.is_set():
                        return
                    future = run_async_cancellable(
                        play_gpx_file(path, serial=self._ios_serial(), speed_kmh=speed_kmh, progress=progress))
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
                self._pending_fix = None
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

    # ── Settings ──
    def get_preferences(self):
        from . import settings
        return settings.preferences()

    def save_preference(self, key, value):
        from . import settings
        if not settings.valid(key, value):
            return False
        settings.change({key: value}, remove=("viewport",) if key == "city" else ())
        return True

    def set_menu_language(self, chinese):
        if sys.platform == "darwin" and self._window:
            from . import mac_menu
            mac_menu.install(self._window, chinese)

    def get_amap_key(self):
        from . import settings
        return settings.read().get("amap_key", "")

    def save_amap_key(self, key):
        from . import settings
        settings.change({"amap_key": key.strip()})

    def clear_local_data(self, scope):
        from . import settings
        if scope == "reset":
            settings.change(remove=(*settings.DEFAULTS, "viewport"))
            return settings.preferences()
        if scope not in ("all", "map", "logs", "key", "search"):
            raise ValueError("Unknown cleanup request")
        if scope in ("all", "map"):
            if not settings.clear_browser_cache(self._window):
                raise RuntimeError("Browser cache could not be cleared")
            settings.change(remove=("viewport",))
        if scope in ("all", "logs"):
            Path(app_log_path()).unlink(missing_ok=True)
        if scope in ("all", "key"):
            settings.change(remove=("amap_key",))
        return True

    def export_diagnostics(self):
        import platform
        import tempfile
        from .core import check_tunneld_running
        # Use only allowlisted fields. Never include device IDs, keys, paths or fixes.
        report = {"FakeGPS": __version__, "system": platform.system(),
                  "release": platform.release(), "architecture": platform.machine(),
                  "tunnel": check_tunneld_running(), "playing": bool(self._gpx_cancel),
                  "simulation": bool(self._active_sim or self._background_sims),
                  "devices": [kind for kind, _ in self._devices]}
        folder = Path.home() / "Downloads"
        with tempfile.NamedTemporaryFile("w", prefix="FakeGPS-diagnostics-", suffix=".json",
                                         dir=folder if folder.is_dir() else Path.home(),
                                         encoding="utf-8", delete=False) as out:
            json.dump(report, out, indent=2)
        return out.name

    def open_link(self, target):
        import webbrowser
        repo = "https://github.com/sixzjd/fakeGPS-for-iPhone"
        links = {"site": "https://fakegps.sixzjd.sbs", "repo": repo, "guide": repo + "#readme",
                 "issues": repo + "/issues", "notes": repo + "/releases",
                 "license": repo + "/blob/main/LICENSE"}
        return webbrowser.open(links[target], new=2)

    def restart_connection(self):
        """Restart only FakeGPS's own installed launchd service."""
        if sys.platform != "darwin" or not self._claim("Restart connection"):
            return False
        try:
            if self._active_sim or self._background_sims or self._gpx_cancel:
                return False
            import subprocess
            from .core import check_tunneld_running, ensure_tunneld
            if not check_tunneld_running():
                return ensure_tunneld()
            command = ('do shell script "/bin/launchctl kickstart -k system/com.fakegps.tunneld" '
                       'with administrator privileges')
            result = subprocess.run(["/usr/bin/osascript", "-e", command], capture_output=True)
            if result.returncode:
                return False
            for _ in range(30):
                time.sleep(0.4)
                if check_tunneld_running():
                    return True
            return False
        finally:
            self._release()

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

    def check_for_update(self):
        from . import updates
        return updates.check()

    def open_release(self, tag=None):
        from . import updates
        return updates.open_release(tag)


def main():
    import webview

    api = API()
    html_path = _resource_path("ui.html")
    html_content = html_path.read_text(encoding="utf-8").replace("__VERSION__", __version__)

    html_content = html_content.replace("__PLATFORM__", sys.platform)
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
        api._close_all_sims()

    window.events.closed += on_closed

    webview.start(debug=False)


if __name__ == "__main__":
    main()
