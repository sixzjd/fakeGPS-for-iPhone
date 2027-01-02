"""Check published GitHub releases. Installation is always user initiated."""
import json
import re
import ssl
import urllib.request
import webbrowser

import certifi

from . import __version__

_REPO = "sixzjd/fakeGPS-for-iPhone"
_API = f"https://api.github.com/repos/{_REPO}/releases/latest"
_RELEASES = f"https://github.com/{_REPO}/releases"
_VERSION = re.compile(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}")


def _version(raw):
    if not isinstance(raw, str) or not _VERSION.fullmatch(raw):
        raise ValueError("Invalid release version")
    return tuple(map(int, raw.split(".")))


def _notes(text):
    if not isinstance(text, str):
        return ""
    text = text[:8000].replace("\r", "")
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.M)
    text = re.sub(r"!\[[^]]*\]\([^)]+\)", "", text)
    text = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", text)
    return re.sub(r"^[-*] ", "• ", text, flags=re.M).replace("**", "").replace("`", "").strip()


def release_info(data, current):
    if not isinstance(data, dict):
        raise ValueError("Invalid release")
    result = {"current": current, "available": False}
    if data.get("draft") or data.get("prerelease"):
        return result
    tag = data.get("tag_name")
    if not isinstance(tag, str):
        raise ValueError("Missing release tag")
    version = tag.removeprefix("v")
    if _version(version) > _version(current):
        result.update(available=True, version=version, tag=tag, notes=_notes(data.get("body")))
    return result


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _update_context():
    # Frozen macOS builds may point to the build machine's Python CA path.
    # Keep system trust and add the CA roots shipped with the application.
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    return context


def check():
    request = urllib.request.Request(_API, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "FakeGPS",
        "Cache-Control": "no-cache",
    })
    try:
        https = urllib.request.HTTPSHandler(context=_update_context())
        with urllib.request.build_opener(_NoRedirect, https).open(request, timeout=10) as response:
            return release_info(json.load(response), __version__)
    except (OSError, ValueError):
        return {"current": __version__, "available": False, "failed": True}


def open_release(tag=None):
    url = _RELEASES
    if tag:
        _version(tag.removeprefix("v"))
        url += "/tag/" + tag
    return webbrowser.open(url, new=2)
