"""Check release metadata against the version used by the application."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fakegps import __version__


def check_version(expected=None):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", __version__):
        raise SystemExit(f"Invalid application version: {__version__}")
    if expected is not None and expected != __version__:
        raise SystemExit(f"Requested {expected!r}, but the app is {__version__}")

    version_tuple = tuple(map(int, __version__.split("."))) + (0,)
    checks = {
        "README.md": [f"# FakeGPS v{__version__} - "],
        "README_EN.md": [f"# FakeGPS v{__version__} - "],
        "packaging/FakeGPS.iss": [f'#define AppVersion "{__version__}"'],
        "packaging/windows_version_info.txt": [
            f"filevers={version_tuple},",
            f"prodvers={version_tuple},",
            f"StringStruct('FileVersion', '{__version__}.0'),",
            f"StringStruct('ProductVersion', '{__version__}.0')",
        ],
    }
    for name, markers in checks.items():
        lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
        for marker in markers:
            if name in ("README.md", "README_EN.md"):
                matches = sum(line.startswith(marker) for line in lines)
                valid = matches == 1
            else:
                valid = sum(line.strip() == marker for line in lines) == 1
            if not valid:
                raise SystemExit(f"{name}: check version field {marker!r}")
    print(f"Verified FakeGPS {__version__}")


if __name__ == "__main__":
    check_version(sys.argv[1] if len(sys.argv) > 1 else None)
