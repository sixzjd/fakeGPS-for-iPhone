# -*- mode: python ; coding: utf-8 -*-
import sys
import glob
from pathlib import Path
from PyInstaller.utils.hooks import (
    collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata)

block_cipher = None
packaging_dir = Path(SPECPATH).resolve()
src_root = packaging_dir.parent

sys.path.insert(0, str(src_root))
from fakegps import __version__ as APP_VERSION

# Keep Windows builds compatible with enterprise code-integrity policies.
# UPX-compressed binaries and stripped PE files are more likely to be treated
# as untrusted, and can prevent Python's runtime DLL from loading.
is_windows = sys.platform == 'win32'
windows_version_file = str(packaging_dir / 'windows_version_info.txt') if is_windows else None

# pywebview's Windows backend uses pythonnet.  Collect the package as a whole
# so PyInstaller cannot silently mix a loader from one release with a runtime
# DLL from another release.
PYTHONNET_HIDDENIMPORTS = collect_submodules('pythonnet') + collect_submodules('clr_loader')
PYTHONNET_DATAS = collect_data_files('pythonnet') + collect_data_files('clr_loader')
PYTHONNET_BINARIES = collect_dynamic_libs('pythonnet') + collect_dynamic_libs('clr_loader')
for runtime_dll in glob.glob(str(Path(sys.prefix) / 'Lib' / 'site-packages' / 'pythonnet' / 'runtime' / '*.dll')):
    PYTHONNET_BINARIES.append((runtime_dll, 'pythonnet/runtime'))

# pytun_pmd3 ships wintun DLLs that ctypes loads at runtime.
# PyInstaller cannot detect this because the path is built dynamically.
PYTUN_DATAS = []
try:
    import pytun_pmd3
    _pytun_root = Path(pytun_pmd3.__file__).parent
    for dll in (_pytun_root / 'wintun').rglob('*.dll'):
        rel = dll.relative_to(_pytun_root)
        PYTUN_DATAS.append((str(dll), str(Path('pytun_pmd3') / rel.parent)))
except ImportError:
    pass

# pyimg4 and apple_compress look up their own version at import time through
# importlib.metadata, which raises PackageNotFoundError in a frozen bundle
# unless the dist-info directory is shipped alongside.  Both arrive via
# mobile_image_mounter -- the developer-image mount iOS 16 and below needs for
# com.apple.dt.simulatelocation.
DDI_DATAS = []
for _dist in ('pyimg4', 'apple_compress', 'developer_disk_image'):
    try:
        DDI_DATAS += copy_metadata(_dist)
    except Exception:
        pass

# Android support is driven entirely through adb, and no end user has adb:
# platform-tools ships only with an SDK, so a FakeGPS that depends on a
# system-wide adb fails at step one for almost everybody.  CI downloads the
# matching platform-tools into vendor/ before building; the directory is
# optional so source runs and local builds behave exactly as before.
# Only what adb itself needs is shipped -- the rest of platform-tools
# (fastboot, mke2fs, etc1tool...) is ~40 MB of unrelated tools.
ADB_DATAS = []
_vendor_adb = src_root / 'vendor' / 'platform-tools'
_adb_files = (['adb.exe', 'AdbWinApi.dll', 'AdbWinUsbApi.dll', 'NOTICE.txt']
              if is_windows else ['adb', 'NOTICE.txt'])
if (_vendor_adb / _adb_files[0]).is_file():
    ADB_DATAS = [(str(_vendor_adb / name), 'platform-tools')
                 for name in _adb_files if (_vendor_adb / name).is_file()]

# prompt_toolkit and questionary are hard requirements of pymobiledevice3 >= 11:
# utils.py imports questionary at module level, and questionary subclasses
# prompt_toolkit classes at import time.  A module stub cannot serve as a base
# class, so both must ship for real.  They are pure Python, and both import
# submodules dynamically, so collect the whole package rather than guessing.
PROMPT_TOOLKIT_HIDDENIMPORTS = (
    collect_submodules('prompt_toolkit') + collect_submodules('questionary')
)

# ── Modules to exclude (saves space by removing transitive deps) ──
EXCLUDED_MODULES = [
    # IPython & friends
    'IPython', 'ipython', 'ipykernel', 'ipywidgets',
    'jedi', 'parso', 'pygments',
    'traitlets', 'nbformat', 'nbclient', 'notebook',
    # Image processing (not used)
    'PIL', 'Pillow', 'pillow',
    # Packaging (not needed at runtime)
    'setuptools', 'pkg_resources',
    # Testing
    'pytest', 'unittest2',
    # Unused async frameworks
    'trio', 'twisted', 'gevent',
    # Heavy scientific packages
    'matplotlib', 'numpy', 'pandas', 'scipy',
    'tkinter', '_tkinter', 'turtle',
    # Cross-platform webview backends we don't need
    # (macOS uses cocoa, Windows uses edgechromium — exclude qt/gtk backends)
    'webview.platforms.qt',
    'webview.platforms.gtk',
    # PyQt6 is no longer used (switched to pywebview)
    'PyQt6', 'PyQt5', 'PySide6', 'PySide2',
]

# tunneld loads its status page and shared web assets at import time.
# Some Python distributions load a companion PEM when creating any TLS context.
import ssl
_ssl_pem = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
SSL_DATAS = [(str(_ssl_pem), ".")] if _ssl_pem.is_file() else []

TUNNEL_DATAS = collect_data_files('pymobiledevice3', includes=['resources/**/*'])

a = Analysis(
    [str(src_root / 'run_gui.py')],
    pathex=[str(src_root)],
    datas=[
        (str(src_root / 'fakegps' / 'ui.html'), 'fakegps'),
        (str(src_root / 'fakegps' / 'location-stream.jar'), 'fakegps'),
    ] + PYTHONNET_DATAS + PYTUN_DATAS + DDI_DATAS + ADB_DATAS + TUNNEL_DATAS + SSL_DATAS,
    hiddenimports=[
        'pymobiledevice3',
        'pymobiledevice3.usbmux',
        'pymobiledevice3.lockdown',
        'pymobiledevice3.services.simulate_location',
        'pymobiledevice3.services.dvt.instruments.dvt_provider',
        'pymobiledevice3.services.dvt.instruments.location_simulation',
        'pymobiledevice3.tunneld.api',
        'pymobiledevice3.tunneld.server',
        'pymobiledevice3.remote.remote_service_discovery',
        'webview',
        'webview.platforms',
        'webview.platforms.cocoa',
        'webview.platforms.edgechromium',
        'webview.platforms.winforms',
        'webview.util',
    ] + PYTHONNET_HIDDENIMPORTS + PROMPT_TOOLKIT_HIDDENIMPORTS,
    binaries=PYTHONNET_BINARIES,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(packaging_dir / 'hook_stub_modules.py')],
    excludes=EXCLUDED_MODULES,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# Platform-specific icon
if sys.platform == 'darwin':
    app_icon = str(src_root / 'assets' / 'icon.icns')
else:
    app_icon = str(src_root / 'assets' / 'icon.ico')

# GUI executable
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='FakeGPS',
    icon=app_icon,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    version=windows_version_file,
    # core.ensure_tunneld elevates only the iOS helper on demand.
    uac_admin=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='FakeGPS',
)

# macOS .app bundle
if sys.platform == 'darwin':
    app = BUNDLE(
        coll,
        name='FakeGPS.app',
        icon=str(src_root / 'assets' / 'icon.icns'),
        bundle_identifier='com.sixzjd.fakegps',
        info_plist={
            'CFBundleShortVersionString': APP_VERSION,
            'CFBundleName': 'FakeGPS',
            'NSHighResolutionCapable': True,
        },
    )
