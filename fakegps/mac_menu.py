"""Add shortcuts to the standard macOS app menu, targeting embedded dialogs."""
import threading
from AppKit import NSApplication, NSMenu, NSMenuItem, NSObject
from PyObjCTools import AppHelper


class FakeGPSMenuTarget(NSObject):
    def invoke_(self, sender):
        code = self.actions[sender.tag()]
        threading.Thread(target=self.window.evaluate_js, args=(code,), daemon=True).start()


_target = None


def install(window, chinese):
    AppHelper.callAfter(_install, window, chinese)


def _install(window, chinese):
    global _target
    bar = NSApplication.sharedApplication().mainMenu()
    if not bar or not bar.numberOfItems():
        return
    app = bar.itemAtIndex_(0).submenu()
    if _target is None:
        _target = FakeGPSMenuTarget.alloc().init()
        _target.actions = []
        _target.items = []
        _target.window = window

        def add(menu, zh, en, code, key="", index=None):
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(en, "invoke:", key)
            item.setTarget_(_target)
            item.setTag_(len(_target.actions))
            _target.actions.append(code)
            _target.items.append((item, zh, en))
            menu.insertItem_atIndex_(item, menu.numberOfItems() if index is None else index)

        def group(zh, en, index):
            menu = NSMenu.alloc().initWithTitle_(en)
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(en, None, "")
            item.setSubmenu_(menu)
            bar.insertItem_atIndex_(item, index)
            _target.items.extend([(menu, zh, en), (item, zh, en)])
            return menu

        app.removeItemAtIndex_(0)
        add(app, "关于 FakeGPS", "About FakeGPS", "openSettings('about')", index=0)
        add(app, "设置…", "Settings…", "openSettings()", ",", 1)
        add(app, "检查更新…", "Check for Updates…", "checkUpdates(true)", index=2)
        files = group("文件", "File", 1)
        add(files, "导入 GPX…", "Open GPX…", "browseGpx()", "o")
        add(files, "导出诊断报告…", "Export Diagnostics…", "openSettings('data'); exportReport()")
        location = group("定位", "Location", 2)
        add(location, "刷新设备", "Refresh Devices", "refreshDevices()", "r")
        add(location, "恢复真实定位", "Restore Real GPS", "restoreLocation()", "R")
        add(location, "停止 GPX 播放", "Stop GPX Playback", "if(window._gpxPlaying)playGpx()")
        help_menu = group("帮助", "Help", bar.numberOfItems())
        for zh, en, link in (("使用说明", "User Guide", "guide"), ("官方网站", "Website", "site"),
                             ("GitHub 仓库", "GitHub", "repo"), ("反馈问题", "Report an Issue", "issues")):
            add(help_menu, zh, en, f"openLink('{link}')")
    for item, zh, en in _target.items:
        item.setTitle_(zh if chinese else en)
