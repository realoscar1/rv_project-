from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from live_rail import LiveRail, WallClock


class PanelClockTests(TestCase):
    def test_schedule_and_capture_across_midnight(self):
        rail = LiveRail(speed=3)
        clock = rail.clock
        clock.origin = datetime.fromisoformat('2026-12-14T23:57:00+00:00')
        data = dict(kind='arrival_board_consensus', station_id='OEIRAS', view='arrivals',
                    confirmed=True, state_votes=2, train_label='SUBU 19300', origin='CASCAIS',
                    scheduled_hhmm='23:59', eta_hhmm='00:03', status='revised_time',
                    observed_at=(clock.origin + timedelta(seconds=90)).isoformat())
        with patch('live_rail.time.monotonic', return_value=clock.start + 100):
            self.assertEqual(clock.now(), '2026-12-15T00:02:00+00:00')
            row = rail.observe(data)
            self.assertEqual(row['observed_at'], '2026-12-15T00:01:30+00:00')
            self.assertEqual(row['expected_arrival'], '2026-12-15T00:03:00+00:00')
            self.assertEqual(row['delay_minutes'], 4)
        for seconds, stale in [(180, False), (181, True)]:
            with patch('live_rail.time.monotonic', return_value=clock.start + seconds):
                self.assertEqual(rail.dataset()['trains'][0]['stale'], stale)
                if stale:
                    with self.assertRaisesRegex(ValueError, 'stale'):
                        rail.observe(data)

    def test_default_and_invalid_speed(self):
        self.assertEqual(WallClock().speed, 1)
        with self.assertRaises(ValueError):
            WallClock(0)
