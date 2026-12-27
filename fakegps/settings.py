"""Local preferences and explicit, scoped cleanup actions."""
import json
import math
import os
import tempfile
import threading
from pathlib import Path

CONFIG = Path.home() / ".fakegps_config.json"
LOCK = threading.RLock()
DEFAULTS = dict(language="system", autoUpdate=True, restoreOnExit=True,
                rememberMap=True, source="auto", format="dms", city="beijing",
                fallbackSpeed=5, follow=True, endpoint="hold")
CHOICES = dict(language=("system", "zh", "en"), source=("auto", "amap", "global"),
               format=("decimal", "dms"), city=("beijing", "shanghai", "guangzhou"),
               endpoint=("hold", "restore"))


def valid(key, value):
    if key in CHOICES:
        return value in CHOICES[key]
    if key == "fallbackSpeed":
        return type(value) in (int, float) and 0 < value <= 1000
    if key == "viewport":
        return (isinstance(value, list) and len(value) == 3 and
                all(type(n) in (float, int) and math.isfinite(n) for n in value)
                and abs(value[0]) <= 85.06 and abs(value[1]) <= 180 and 2 <= value[2] <= 18)
    return key in DEFAULTS and type(value) is bool


def read():
    with LOCK:
        if not CONFIG.exists():
            return {}
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise ValueError("Invalid FakeGPS configuration")
        return config


def preferences():
    config = read()
    return {**DEFAULTS, **{k: v for k, v in config.items() if valid(k, v)}}


def change(values=None, remove=()):
    with LOCK:
        data = read()
        for key in remove:
            data.pop(key, None)
        data.update(values or {})
        if not data.get("rememberMap", True):
            data.pop("viewport", None)
        with tempfile.NamedTemporaryFile("w", dir=CONFIG.parent, encoding="utf-8",
                                         prefix=".fakegps-", delete=False) as f:
            try:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.close()
                os.replace(f.name, CONFIG)
            finally:
                f.close()
                Path(f.name).unlink(missing_ok=True)


def clear_browser_cache(window):
    """Only remove the app webview's HTTP cache. Leave cookies and pairing alone."""
    import sys
    if sys.platform == "darwin":
        import WebKit
        from Foundation import NSDate
        from PyObjCTools import AppHelper
        done = threading.Event()

        def clear():
            store = WebKit.WKWebsiteDataStore.defaultDataStore()
            kinds = {WebKit.WKWebsiteDataTypeDiskCache, WebKit.WKWebsiteDataTypeMemoryCache}
            store.removeDataOfTypes_modifiedSince_completionHandler_(
                kinds, NSDate.distantPast(), lambda: done.set())

        AppHelper.callAfter(clear)
        return done.wait(10)
    if sys.platform == "win32":
        from System import Func, Object
        native = window.native
        task = native.Invoke(Func[Object](lambda: native.webview.CoreWebView2.CallDevToolsProtocolMethodAsync(
            "Network.clearBrowserCache", "{}")))
        return task.Wait(10000)
    return False
