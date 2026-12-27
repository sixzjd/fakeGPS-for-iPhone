"""Offline Leaflet regressions. Install playwright and its WebKit or Chromium browser."""
import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "optional map tests require playwright")
class BrowserCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = getattr(pw, os.getenv("MAP_BROWSER", "webkit")).launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1050, "height": 670})
        self.addCleanup(self.page.close)
        self.broken = None
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.set_default_timeout(5000)
        self.page.route("https://**/*", self.tile)
        self.page.goto((Path(__file__).resolve().parents[1] / "fakegps/ui.html").as_uri())
        self.js = self.page.evaluate

    def tile(self, route):
        url = route.request.url
        if self.broken and self.broken in url:
            return route.abort()
        route.fulfill(content_type="image/svg+xml",
                      body='<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"/>')

    def tearDown(self):
        self.assertEqual(self.errors, [])


class MapTests(BrowserCase):
    def test_zoom_and_wrap(self):
        for zoom, lng, local in [(3, 116.4, False), (3, -243.6, False),
                                 (15, -243.6, True), (18, 476.4, True),
                                 (16, 2.29, False), (13, 116.4, True)]:
            self.js("p => {map.setView([39.9,p[0]],p[1],{animate:false})}", [lng, zoom])
            self.assertEqual(self.js("usingGcj02"), local)
            self.assertLessEqual(abs(self.js("map.getCenter().lng")), 180)
            self.assertEqual(self.js("[amapLayer,globalLayer,overviewLayer].filter(l=>map.hasLayer(l)).length"), 1)
        self.js("map.fire('click',{latlng:L.latLng(39.9,-243.6)}) && null")
        self.assertEqual(self.js("[selectedLat,selectedLng]"), self.js("gcj02ToWgs84(39.9,116.4)"))

    def test_destination_decides_projection(self):
        self.js("document.getElementById('searchInput').value='48.86,2.29';doSearch()")
        self.assertEqual(self.js("marker.getLatLng().lng"), 2.29)
        self.js("""showDropdown([{name:'test',address:'',lat:31.24,lng:121.49,gcj02:false}]);
                   document.querySelector('.search-item').click()""")
        self.assertEqual(self.js("marker.getLatLng().lng"), self.js("wgs84ToGcj02(31.24,121.49)[1]"))
        self.assertEqual(self.js("[selectedLat,selectedLng]"), [31.24,121.49])

    def test_global_detail_failure(self):
        self.broken = "/tile/15/"
        self.js("map.setView([48.86,2.29],15,{animate:false});void 0")
        self.page.wait_for_function("activeLayer===overviewLayer && !overviewLayer.isLoading()")
        self.assertFalse(self.js("usingGcj02"))
        self.assertEqual(self.js("overviewLayer._tileZoom"), 13)
        self.js("map.setView([39.9,116.4],16,{animate:false});void 0")
        self.js("globalLayer.fire('tileerror',{coords:{x:0,y:0,z:15}});void 0")
        self.assertTrue(self.js("activeLayer===amapLayer"))

    def test_failure_and_recovery(self):
        self.broken = "autonavi.com"
        self.js("document.getElementById('searchInput').value='31.24,121.49';doSearch()")
        self.page.wait_for_function("activeLayer===overviewLayer")
        self.assertEqual(self.js("marker.getLatLng().lng"), 121.49)
        self.assertIn("blankTile=false", self.js("overviewLayer.getTileUrl({x:1,y:1,z:13})"))
        self.broken = None
        self.js("map.setZoom(16,{animate:false});void 0")
        self.page.wait_for_function("activeLayer===amapLayer && !amapLayer.isLoading()")
        self.assertEqual(self.js("marker.getLatLng().lng"), self.js("wgs84ToGcj02(31.24,121.49)[1]"))
        self.assertEqual(self.js("[selectedLat,selectedLng]"), [31.24,121.49])


if __name__ == "__main__":
    unittest.main()
