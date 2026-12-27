"""GPX file parsing for trajectory playback."""

from datetime import datetime, timezone
import math
import xml.etree.ElementTree as ET
from pathlib import Path


def haversine_m(lat1, lon1, lat2, lon2):
    """Great-circle distance between two WGS-84 points, in metres."""
    R = 6371000.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(dlon / 2) ** 2)
    return R * 2 * math.asin(min(1.0, math.sqrt(a)))


def _segments(filepath):
    root = ET.parse(Path(filepath).expanduser()).getroot()
    for container, tag in [("./{*}trk/{*}trkseg", "trkpt"), ("./{*}rte", "rtept"), (".", "wpt")]:
        found = False
        for group in root.findall(container):
            points = []
            for pt in group.findall("{*}" + tag):
                lat = float(pt.get("lat", "nan"))
                lon = float(pt.get("lon", "nan"))
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("Missing or invalid GPX coordinates")
                elevation = float(pt.findtext("{*}ele") or 0)
                timestamp = (pt.findtext("{*}time") or "").strip()
                points.append((lat, lon, elevation, timestamp))
            if points:
                found = True
                yield points
        if found:
            return


def parse_gpx(filepath):
    """Return (latitude, longitude, elevation, time string) tuples."""
    return [point for segment in _segments(filepath) for point in segment]


def playback_points(filepath, speed_kmh):
    """Validate before injection. Disconnected segments have no travel between them."""
    speed = float(speed_kmh) / 3.6
    plan = []
    for segment in _segments(filepath):
        previous = previous_time = None
        for lat, lon, _, stamp in segment:
            when = datetime.fromisoformat(stamp) if stamp else None
            if when and when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            delay = 0
            if previous is not None:
                if when and previous_time and when >= previous_time:
                    delay = (when - previous_time).total_seconds()
                else:
                    if not math.isfinite(speed) or speed <= 0:
                        raise ValueError("GPX playback speed must be positive")
                    delay = haversine_m(*previous, lat, lon) / speed
            plan.append((lat, lon, delay))
            previous, previous_time = (lat, lon), when
    if not plan:
        raise ValueError("GPX file contains no track, route or waypoint coordinates")
    return plan
