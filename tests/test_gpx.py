"""Device-free regressions for pacing, retry and cancellation."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fakegps import core
from fakegps.gpx import playback_points


class PlaybackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "route.gpx"

    def write(self, content):
        self.path.write_text(f'<gpx xmlns="http://www.topografix.com/GPX/1/1">{content}</gpx>')

    def test_mixed_times_and_segment_break(self):
        self.write("""
          <trk><trkseg>
          <trkpt lat="1" lon="2"><time>2026-01-01T00:00:00Z</time></trkpt>
          <trkpt lat="1.001" lon="2"><time>2026-01-01T08:00:02.5+08:00</time></trkpt>
          <trkpt lat="1.002" lon="2"/>
          </trkseg><trkseg><trkpt lat="51" lon="1"/></trkseg></trk>""")
        points = playback_points(self.path, 3.6)
        self.assertEqual(points[1][2], 2.5)
        self.assertAlmostEqual(points[2][2], 111.195, places=2)
        self.assertEqual(points[3][2], 0)

    def test_speed_metadata_and_timestamp_priority(self):
        self.write("""<trk><trkseg>
            <trkpt lat="0" lon="0"><time>2026-01-01T00:00:00Z</time></trkpt>
            <trkpt lat="0" lon="0.001"><time>2026-01-01T00:00:03Z</time><speed>1</speed></trkpt>
            <trkpt lat="0" lon="0.002"><extensions><TrackPointExtension>
            <speed>5</speed></TrackPointExtension></extensions></trkpt>
            <trkpt lat="0" lon="0.003"><speed>10</speed></trkpt>
            </trkseg></trk>""")
        plan = playback_points(self.path, 3.6)
        self.assertEqual(plan[1][2], 3)
        self.assertAlmostEqual(plan[2][2], 22.239, places=2)
        self.assertAlmostEqual(plan[3][2], 11.1195, places=2)

    def test_invalid_point_fails_before_playback(self):
        self.write('<wpt lat="1" lon="2"/><wpt lat="nan" lon="3"/>')
        with self.assertRaises(ValueError):
            playback_points(self.path, 5)

    def test_route_and_waypoint_support(self):
        self.write('<rte><rtept lat="0" lon="0"/><rtept lat="0" lon="1"/></rte>')
        self.assertEqual(len(playback_points(self.path, 5)), 2)
        self.write('<wpt lat="1" lon="2"/>')
        self.assertEqual(playback_points(self.path, 5), [(1, 2, 0)])

    async def test_reconnect_resumes_at_failed_point(self):
        self.write('<wpt lat="1" lon="2"/><wpt lat="1" lon="2.000001"/>')
        first, second = AsyncMock(), AsyncMock()
        first.set.side_effect = [None, ConnectionError("channel closed")]
        progress = []
        with patch.object(core, "_get_device_session_context", return_value=(27, "device")), \
             patch.object(core, "ensure_tunneld", return_value=True), \
             patch.object(core, "_open_dvt_session", side_effect=[(AsyncMock(), first), (AsyncMock(), second)]):
            session = await core.play_gpx_file(self.path, progress=lambda *args: progress.append(args))
        second.set.assert_awaited_once_with(1, 2.000001)
        self.assertEqual(progress, [(1, 2, 1, 2), (2, 2, 1, 2.000001)])
        self.assertIs(session["sim"], second)
        first.__aexit__.assert_awaited_once()
        second.__aexit__.assert_not_awaited()

    async def test_single_point_stays_active_until_restored(self):
        self.write('<wpt lat="1" lon="2"/>')
        provider, sim = AsyncMock(), AsyncMock()
        with patch.object(core, "_get_device_session_context", return_value=(27, "device")), \
             patch.object(core, "ensure_tunneld", return_value=True), \
             patch.object(core, "_open_dvt_session", return_value=(provider, sim)):
            result = await core.play_gpx_file(self.path)
        sim.set.assert_awaited_once_with(1, 2)
        self.assertEqual(result, {"provider": provider, "sim": sim, "ios_major": 27})
        provider.__aexit__.assert_not_awaited()
        sim.__aexit__.assert_not_awaited()

    async def test_cancel_closes_legacy_session(self):
        self.write('<wpt lat="1" lon="2"/><wpt lat="2" lon="3"/>')
        started = asyncio.Event()
        lockdown = AsyncMock()
        with patch.object(core, "_get_device_session_context", return_value=(16, "device")), \
             patch.object(core, "_get_lockdown", return_value=lockdown), \
             patch.object(core, "ensure_developer_image"), \
             patch("pymobiledevice3.services.simulate_location.DtSimulateLocation", return_value=AsyncMock()):
            task = asyncio.create_task(core.play_gpx_file(self.path, progress=lambda *args: started.set()))
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        lockdown.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
