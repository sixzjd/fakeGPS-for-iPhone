"""Offline release policy, file browser and device-routing tests."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fakegps import updates
from fakegps.gui import API


class ReleaseTests(TestCase):
    def test_numeric_versions_and_notes(self):
        result = updates.release_info({"tag_name": "v6.10.0", "body":
            "## Changes\r\n- **Maps** [link](https://example.org) ![img](https://example.org/a)"}, "6.9.9")
        self.assertTrue(result["available"])
        self.assertEqual(result["notes"], "Changes\n• Maps link")
        for tag in ("6.9.9", "v6.8.10"):
            self.assertFalse(updates.release_info({"tag_name": tag}, "6.9.9")["available"])

    def test_ignore_unpublished(self):
        for flag in ("draft", "prerelease"):
            self.assertFalse(updates.release_info({"tag_name": "v9.0.0", flag: True}, "6.2.5")["available"])

    def test_invalid_tags(self):
        for tag in ("v6.3.0-beta", "vv6.3.0", "v6.3", "v6.3.0/other", None):
            with self.assertRaises(ValueError):
                updates.release_info({"tag_name": tag}, "6.2.5")

    def test_packaged_updater_without_system_ca_files(self):
        import ssl
        empty = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(empty.cert_store_stats()["x509_ca"], 0)
        with patch.object(ssl, "create_default_context", return_value=empty), \
                patch("urllib.request.HTTPSHandler") as handler, \
                patch.object(updates.urllib.request, "build_opener") as build:
            build.return_value.open.side_effect = TimeoutError()
            updates.check()
            handler.assert_called_once_with(context=empty)
            self.assertIn(handler.return_value, build.call_args.args)
        self.assertGreater(empty.cert_store_stats()["x509_ca"], 0)
        self.assertTrue(empty.check_hostname)
        self.assertEqual(empty.verify_mode, ssl.CERT_REQUIRED)

    def test_failure_is_not_up_to_date(self):
        with patch.object(updates.urllib.request, "build_opener") as build:
            build.return_value.open.side_effect = TimeoutError()
            self.assertTrue(API().check_for_update()["failed"])
            request = build.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, "https://api.github.com/repos/sixzjd/fakeGPS-for-iPhone/releases/latest")

    def test_fixed_release_links(self):
        with patch.object(updates.webbrowser, "open") as launch:
            API().open_release("v6.3.0")
            launch.assert_called_once_with("https://github.com/sixzjd/fakeGPS-for-iPhone/releases/tag/v6.3.0", new=2)
            with self.assertRaises(ValueError):
                API().open_release("https://example.org")
            launch.assert_called_once()


class PickerTests(TestCase):
    def test_settings_keep_key_until_explicit_clear(self):
        from fakegps import settings
        with TemporaryDirectory() as tmp, patch.object(settings, "CONFIG", Path(tmp) / "config.json"), \
                patch.object(settings, "clear_browser_cache", return_value=True), \
                patch("fakegps.gui.app_log_path", return_value=str(Path(tmp) / "log")):
            api = API()
            api.save_amap_key("example")
            self.assertFalse(api.save_preference("language", "unknown"))
            self.assertFalse(api.save_preference("fallbackSpeed", -1))
            self.assertTrue(api.save_preference("language", "zh"))
            api.clear_local_data("reset")
            self.assertEqual(api.get_amap_key(), "example")
            self.assertEqual(api.get_preferences()["language"], "system")
            api.save_preference("language", "en")
            api.save_preference("viewport", [31,121,15])
            api.clear_local_data("all")
            self.assertFalse(api.get_amap_key())
            self.assertNotIn("viewport", api.get_preferences())
            self.assertEqual(api.get_preferences()["language"], "en")

    def test_tracks_and_folders(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "folder").mkdir()
            for name in ("a.GPX", "a.txt", ".hidden.gpx"):
                (root / name).touch()
            api = API()
            listing = api.browse_gpx(tmp)
            self.assertEqual(listing["folders"], ["folder"])
            self.assertEqual(listing["tracks"], ["a.GPX"])
            self.assertEqual(api.browse_gpx(str(root / "a.GPX"))["file"], str(root.resolve() / "a.GPX"))
            self.assertIn("error", api.browse_gpx(str(root / "a.txt")))
            self.assertIn("error", api.browse_gpx(str(root / "missing")))

    def test_phone_plugged_in_after_launch_is_bound_before_simulation(self):
        from fakegps.core import DeviceInfo
        import threading
        for mode in ("set", "gpx"):
            with self.subTest(mode=mode):
                api = API()
                api._js = Mock()
                api._scan_android = lambda: (None, [], "")
                phone = DeviceInfo(udid="one", name="Phone", os_version="27")
                other = DeviceInfo(udid="two", name="Other", os_version="27")
                with patch("fakegps.core.list_connected_devices", side_effect=[[], [phone], [phone], [other]]):
                    api._scan_and_publish()
                    self.assertIsNone(api._target)
                    if mode == "set":
                        self.assertTrue(api._claim("Set location"))
                    else:
                        api._gpx_cancel = threading.Event()
                    self.assertIsNone(api._open_android_session())
                    self.assertEqual(api._ios_serial(), "one")
                    api._active_sim = {"ios_major": 27}
                    api._release()
                    api._js.reset_mock()
                    api._scan_and_publish()
                    self.assertTrue(any('"selected": true' in c.args[0] for c in api._js.call_args_list))
                    self.assertEqual(api.select_device("ios", "one"), "")
                    api._scan_and_publish()
                    if mode == "gpx":
                        self.assertTrue(api.select_device("ios", "two"))
                        self.assertEqual(api._ios_serial(), "one")
                    else:
                        self.assertFalse(api.select_device("ios", "two"))
                        self.assertIn(("ios", "one"), api._background_sims)

    def test_selected_android_opens_session_with_serial(self):
        from fakegps import android
        api = API()
        api._target = ("android", "chosen")
        api._scan_android = lambda: (android.Adb("adb"), [Mock(serial="chosen", model="Pixel")], "")
        with patch.object(android, "os_version", return_value=("14", 34)) as version:
            session = api._open_android_session()
            self.assertEqual(version.call_args.args[0].serial, "chosen")
            self.assertEqual(session.api, 34)

    def test_device_selection_is_bound(self):
        api = API()
        api._devices = {("android", "second"), ("ios", "phone")}
        self.assertTrue(api.select_device("ios", "unknown"))
        self.assertFalse(api.select_device("ios", "phone"))
        self.assertEqual(api._ios_serial(), "phone")
        self.assertIsNone(api._open_android_session())
        api._active_sim = {"ios_major": 27}
        with patch.object(api, "_active_op", ("Set location", 1)):
            self.assertTrue(api.select_device("android", "second"))
        self.assertFalse(api.select_device("android", "second"))
        adb = Mock()
        api._scan_android = lambda: (adb, [Mock(serial="first"), Mock(serial="second")], "")
        api._android_teardown_target()
        adb.for_device.assert_called_once_with("second")
        api._scan_android = lambda: (adb, [Mock(serial="first")], "")
        with self.assertRaises(ConnectionError):
            api._open_android_session()

class DeviceSwitchTests(TestCase):
    def setUp(self):
        self.api = API()
        self.api._js = Mock()
        self.api._devices = {("ios", "A"), ("android", "B")}
        self.api.select_device("ios", "A")
        self.ios = {"ios_major": 17}
        self.api._active_sim = self.ios
        self.api._active_point = (10, 20)

    def test_independent_points_and_restore(self):
        from fakegps import android
        api = self.api
        state = api.select_device("android", "B", True)
        self.assertIsNone(state["point"])
        self.assertEqual(state["background"], [("ios", "A")])
        phone = Mock(spec=android.MockSession)
        phone.label = "B"
        api._active_sim = phone
        api._active_point = (30, 40)
        self.assertEqual(api.select_device("ios", "A", True)["point"], (10, 20))
        self.assertIs(api._active_sim, self.ios)
        phone.stop.assert_not_called()
        self.assertEqual(api.select_device("android", "B", True)["point"], (30, 40))
        with patch("threading.Thread.start", lambda t: t.run()):
            api.clear_location()
        phone.stop.assert_called_once()
        self.assertIsNone(api._active_sim)
        api.select_device("ios", "A")
        self.assertIs(api._active_sim, self.ios)

    def test_setting_second_android_keeps_first_session_alive(self):
        from fakegps import android
        api = API()
        api._devices = {("android", "one"), ("android", "two")}
        phones = {key: Mock(spec=android.MockSession, verified=True, providers=["gps"],
                            label=key) for key in ("one", "two")}
        with patch.object(api, "_open_android_session", side_effect=lambda: phones[api._target[1]]), \
                patch("threading.Thread.start", lambda thread: thread.run()):
            api.select_device("android", "one")
            api.set_location(10, 20)
            api.select_device("android", "two")
            api.set_location(30, 40)
            phones["one"].start.assert_called_once_with(10, 20)
            phones["two"].start.assert_called_once_with(30, 40)
            phones["one"].stop.assert_not_called()
            api.select_device("android", "one")
            api.clear_location()
            phones["one"].stop.assert_called_once()
            phones["two"].stop.assert_not_called()
            self.assertEqual(api.select_device("android", "two", True)["point"], (30, 40))

    def test_background_disconnect_does_not_stop_playback(self):
        import threading
        api = self.api
        api.select_device("android", "B")
        phone = api._active_sim = Mock()
        api.select_device("ios", "A")
        api._gpx_cancel = threading.Event()
        api._android_died(phone, "disconnected")
        self.assertFalse(api._gpx_cancel.is_set())
        self.assertIs(api._active_sim, self.ios)
        self.assertFalse(api._background_sims)
        self.assertIsNone(api._pending_fix)
        self.assertFalse(any("locationFailed" in c.args[0] for c in api._js.call_args_list))

    def test_exit_cleans_up_each_device(self):
        from fakegps import android
        api = self.api
        api.select_device("android", "B")
        phone = api._active_sim = Mock(spec=android.MockSession)
        api.get_preferences = lambda: {"restoreOnExit": True}
        with patch("fakegps.core.clear_location", new=Mock()) as clear, patch("fakegps.core.run_async"):
            api._close_all_sims()
        clear.assert_called_once_with(serial="A")
        phone.stop.assert_called_once()
        self.assertFalse(api._background_sims)
        self.assertIsNone(api._active_sim)
