"""Optional offline UI checks, using the same browser setup as test_map.py."""
import unittest
from test_map import BrowserCase


class Controls(BrowserCase):
    def test_prompt_punctuation(self):
        self.js("""() => {
          prefs.language='zh';
          showDeviceHint('Phone disconnected. Reconnect or choose a device.');
          showToast('Refresh devices and try again.', 'info');
          waitingForAndroid('Phone');
        }""")
        self.assertEqual(self.page.inner_text('#toast'), '请刷新设备后重试')
        self.assertIn('已断开', self.page.inner_text('#deviceHint'))
        for selector in ['#deviceHint', '#coordsHint']:
            self.assertNotIn('。', self.page.inner_text(selector))
        self.assertEqual(self.page.evaluate("promptText('39.9073, 116.391215 file.gpx v6.2.5.')"),
                         '39.9073, 116.391215 file.gpx v6.2.5')
        self.assertEqual(self.page.evaluate("promptText('Scanning...')"), 'Scanning...')
        self.assertEqual(self.page.evaluate("promptText('Retry.')"), 'Retry')

    def test_active_phone_visible(self):
        self.js("""() => {
          updateDeviceList([{name:'Xiaomi 15',label:'Xiaomi 15 (Android 17)',selected:true}]);
          showLocationActive(39.9,116.4,false);
        }""")
        self.assertIn("Xiaomi 15", self.page.inner_text("#coordsHint"))

    def test_mac_window_layout(self):
        self.js("document.documentElement.dataset.platform='darwin'")
        for width, height in [(960, 600), (1280, 800)]:
            self.page.set_viewport_size(dict(width=width, height=height))
            box = lambda selector: self.page.locator(selector).bounding_box()
            sidebar, canvas = box(".sidebar"), box(".map-container")
            self.assertEqual(sidebar["x"], canvas["width"])
            self.assertEqual(canvas["x"], 0)
            self.assertEqual(canvas["y"], 0)
            self.assertEqual(canvas["height"], height)
            for selector in ("#settingsBtn", ".search-overlay", ".leaflet-control-zoom"):
                self.assertGreaterEqual(box(selector)["y"], 0)
            self.assertGreater(box(".search-overlay")["x"], canvas["x"] + 44)
            self.page.wait_for_function("document.querySelector('.map-info').getAnimations().every(a => a.playState === 'finished')")
            info = box(".map-info")
            self.assertEqual(info["x"], canvas["x"] + 20)
            self.assertLess(info["y"] + info["height"], box(".leaflet-control-attribution")["y"])

    def test_default_coordinates(self):
        self.js("window.pywebview={api:{save_preference:async()=>true}};selectPoint(40.5, -73.999999)")
        self.assertEqual(self.page.inner_text("#coordsDisplay"), """40°30'0.0"N 74°00'0.0"W""")
        self.assertEqual(self.page.locator("#coordsFormat").count(), 0)
        self.js("prefs.language='zh';openSettings('maps')")
        self.page.get_by_text("十进制度", exact=True).click()
        self.assertEqual(self.page.inner_text("#coordsDisplay"), "40.5, -73.999999")
        self.assertIn("默认打开地图显示", self.page.inner_text("#mapOptions"))
        self.js("openSettings('gpx')")
        self.assertIn("km/h", self.page.inner_text(".speed-control"))
        for panel in ["general", "maps", "gpx", "data", "about"]:
            self.js("p=>openSettings(p)", panel)
            for note in self.page.locator(".setting small").all_text_contents():
                self.assertFalse(note.endswith(("。", ".")))

    def test_coordinate_parser(self):
        for text, expected in [
            ("39.91，116.39", [39.91, 116.39]),
            ("-90 +180", [-90, 180]),
            ("40°30′00″S 73°15′00″W", [-40.5, -73.25]),
            ("东经116度30分0秒 北纬39度15分0秒", [39.25, 116.5]),
            ("N39.5 E116.5", [39.5, 116.5]),
            ("0,0", [0, 0]),
        ]:
            self.assertEqual(self.js("t=>parseCoordinates(t)", text), {"values": expected}, text)
        for text in ["", "1", "1,,2", "1,2,3", "91,0", "0,-181", "1,2x", "1N,2S",
                     "-1S,2E", "1°60′0″N 2°0′0″E", "90°0′1″N 180°0′0″E", "1°1′60″N,0"]:
            self.assertIn("error", self.js("t=>parseCoordinates(t)", text), text)

    def test_double_click_coordinates(self):
        self.js("prefs.language='zh';selectPoint(40, -70);window.writes=0;window.pywebview={api:{set_location(){writes++}}}")
        self.page.dblclick("#coordsDisplay")
        self.page.fill("#coordinateInput", "95.9073, 116.391215")
        self.page.keyboard.press("Enter")
        self.assertIn("纬度", self.page.inner_text("#coordinateError"))
        self.assertEqual(self.js("[selectedLat, selectedLng]"), [40, -70])
        self.page.fill("#coordinateInput", "39.9073, 116.391215")
        self.page.click("#coordinateConfirm")
        self.assertEqual(self.js("[selectedLat, selectedLng, writes]"), [39.9073, 116.391215, 0])
        self.page.dblclick("#coordsDisplay")
        self.page.keyboard.press("Enter")
        self.assertEqual(self.js("[selectedLat, selectedLng]"), [39.9073, 116.391215])
        self.page.dblclick("#coordsDisplay")
        self.page.fill("#coordinateInput", "12°30′00″S 23°30′00″E")
        self.page.keyboard.press("Enter")
        self.assertEqual(self.js("[selectedLat, selectedLng, writes]"), [-12.5, 23.5, 0])

    def test_settings_initial_focus(self):
        self.page.click("#settingsBtn")
        self.assertEqual(self.js("document.activeElement.id"), "settingsTitle")
        self.page.keyboard.press("Tab")
        self.assertEqual(self.js("document.activeElement.id"), "closeSettings")
        self.assertEqual(self.js("getComputedStyle(document.activeElement).outlineStyle"), "solid")
        self.page.keyboard.press("Escape")
        self.page.keyboard.press("Meta+,")
        self.assertEqual(self.js("document.activeElement.id"), "settingsTitle")

    def test_manual_shares_startup_request_and_dismisses(self):
        self.js("""window.calls=0; window.pywebview={api:{
          check_for_update(){calls++;return new Promise(r=>window.finish=r)}
        }};checkUpdates(false);void 0""")
        self.page.click("#settingsBtn")
        self.page.click("#updateBtn")
        self.assertEqual(self.js("calls"), 1)
        self.page.click("#dismissUpdate")
        self.js("finish({available:true,version:'7.1.0',current:'6.2.5',tag:'v7.1.0'})")
        self.assertFalse(self.js("byId('updateDialog').open"))
        self.assertIn("7.1.0", self.page.inner_text("#updateBtn"))

    def test_auto_and_manual_states(self):
        self.js("""window.pywebview={api:{
          check_for_update:async()=>({failed:true}), open_release:async tag=>{window.target=tag;return true}
        }};checkUpdates(false)""")
        self.assertFalse(self.js("byId('updateDialog').open"))
        self.page.click("#settingsBtn")
        self.page.click("#updateBtn")
        self.page.wait_for_selector("#retryUpdate")
        self.assertEqual(self.js("document.activeElement.id"), "updateTitle")
        self.assertEqual(self.js("getComputedStyle(document.activeElement).outlineStyle"), "none")
        self.js("byId('dismissUpdate').focus()")
        self.assertNotEqual(self.js("getComputedStyle(document.activeElement).outlineStyle"), "auto")
        self.js("window.pywebview.api.check_for_update=async()=>({available:false,current:'6.2.5'});void 0")
        self.page.click("#retryUpdate")
        self.assertIn(self.page.inner_text("#updateTitle"), ("No updates available", "暂无可用更新"))
        self.page.keyboard.press("Escape")
        self.assertEqual(self.js("getComputedStyle(byId('settingsDialog')).outlineStyle"), "none")
        self.js("""window.pywebview.api.check_for_update=async()=>({
          current:'6.2.5',available:true,tag:'v7.0.0',version:'7.0.0',notes:'<img src=x>Notes'
        });checkUpdates(false)""")
        self.page.wait_for_selector("#releaseNotes")
        self.assertEqual(self.page.locator("#releaseNotes img").count(), 0)
        self.page.click("#releasePage")
        self.assertEqual(self.js("window.target"), "v7.0.0")
        self.assertFalse(self.js("byId('updateDialog').open"))

    def test_settings_shortcut_language_and_cleanup(self):
        self.js("""window.pywebview={api:{
            save_preference:async(k,v)=>true,clear_local_data:async scope=>{window.cleared=scope;return true}
        }};setAmapKey('sample12345')""")
        self.page.keyboard.press("Meta+,")
        self.page.get_by_text("简体中文",exact=True).click()
        self.assertEqual(self.page.inner_text("#settingsTitle"), "设置")
        self.page.get_by_text("地图与搜索",exact=True).click()
        self.page.get_by_text("全球",exact=True).click()
        self.page.wait_for_function("activeLayer === globalLayer")
        self.page.get_by_text("数据与维护",exact=True).click()
        self.page.get_by_text("清除所有缓存…",exact=True).click()
        self.page.keyboard.press("Escape")
        self.assertTrue(self.js("!!AMAP_KEY && !window.cleared"))
        self.page.get_by_text("清除所有缓存…",exact=True).click()
        self.page.click("#confirmAction")
        self.page.wait_for_function("!AMAP_KEY && window.cleared==='all'")
        self.page.get_by_text("通用",exact=True).click()
        self.page.get_by_text("English",exact=True).click()
        self.assertEqual(self.page.inner_text("#settingsTitle"), "Settings")

    def test_gpx_choices(self):
        self.js("""window.pywebview={api:{play_gpx:async(p,v)=>{window.pace=v},
            clear_location:()=>{window.cleared=true}}};prefs.fallbackSpeed=8;prefs.follow=false;
            prefs.endpoint='restore';setGpxPath('sample.gpx');playGpx();gpxProgress(1,2,31,121);""")
        self.assertEqual(self.js("window.pace"),8)
        self.assertEqual(self.js("map.getZoom()"),13)
        self.js("gpxFinished('stopped',false)")
        self.assertFalse(self.js("!!window.cleared"))
        self.js("gpxFinished('finished',true)")
        self.assertTrue(self.js("window.cleared"))

    def test_selected_device_and_coordinate_focus(self):
        self.js("""prefs.language='zh'; updateDeviceList([{platform:'ios',udid:'one',
                    label:'测试 iPhone',selected:true}]);selectPoint(40,-70)""")
        self.page.click("#deviceSelect")
        self.page.click("#deviceList .choice")
        self.assertEqual(self.page.inner_text("#deviceSelect"), "测试 iPhone")
        self.page.dblclick("#coordsDisplay")
        self.page.keyboard.press("Escape")
        self.page.focus("#coordsDisplay")
        self.assertEqual(self.js("getComputedStyle(byId('coordsDisplay')).outlineStyle"), "none")

    def test_switch_preserves_each_devices_badge(self):
        self.js("""prefs.language='zh'; window.pywebview={api:{
          select_device:async (p,s)=>s==='B'?{point:null,background:[['ios','A']]}:
              {point:[12,34],background:[]}
        }};
        updateDeviceList([{platform:'ios',udid:'A',label:'Phone',selected:true},
                          {platform:'android',udid:'B',label:'Android'}]);
        showLocationActive(12,34,false)""")
        self.page.click("#deviceSelect")
        self.page.click("#deviceList .choice >> nth=1")
        self.assertFalse(self.js("_locationActive"))
        self.page.click("#deviceSelect")
        self.assertIn("定位中", self.page.locator("#deviceList .choice").first.inner_text())
        self.page.click("#deviceList .choice >> nth=0")
        self.assertTrue(self.js("_locationActive"))
        self.assertEqual(self.page.inner_text("#badgeCoords"), "12, 34")
        self.assertEqual(self.js("[selectedLat,selectedLng]"), [12,34])

    def test_embedded_pickers(self):
        self.assertEqual(self.page.locator("select,input[type=file]").count(), 0)
        self.js("""window.pywebview={api:{
          select_device:async (p,s)=>{window.serial=s;return ''},
          browse_gpx:async path=>path?{file:path}:{path:'/tmp',parent:'/',separator:'/',tracks:['sample.gpx'],folders:[]}
        }};
        updateDeviceList([{platform:'ios',udid:'one',label:'Phone',selected:true},
                          {platform:'android',udid:'two',label:'Android'}])""")
        self.page.click("#deviceSelect")
        self.page.keyboard.press("ArrowDown")
        self.page.keyboard.press("Enter")
        self.assertEqual(self.js("window.serial"), "two")
        self.assertEqual(self.page.inner_text("#deviceSelect"), "Android")
        self.page.click("#gpxPath")
        self.page.click("#fileEntries .track")
        self.assertEqual(self.page.input_value("#gpxPath"), "/tmp/sample.gpx")
        self.assertFalse(self.js("byId('trackPicker').open"))


if __name__ == "__main__":
    unittest.main()
