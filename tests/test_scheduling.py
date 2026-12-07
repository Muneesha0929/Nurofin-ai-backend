import asyncio
import unittest
from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

from app.core.scheduling import (
    STANDARD_ONE_HOUR_SLOTS,
    find_next_free_date_and_slot,
    is_overlapping,
)


class TestScheduling(unittest.TestCase):
    def test_is_overlapping(self):
        # True intersections
        self.assertTrue(is_overlapping("10:00", "11:00", "10:30", "11:30"))
        self.assertTrue(is_overlapping("10:00", "11:00", "09:30", "10:30"))
        self.assertTrue(is_overlapping("10:00", "11:00", "10:15", "10:45"))
        self.assertTrue(is_overlapping("10:00", "11:00", "09:00", "12:00"))

        # Adjacent (exclusive)
        self.assertFalse(is_overlapping("10:00", "11:00", "11:00", "12:00"))
        self.assertFalse(is_overlapping("11:00", "12:00", "10:00", "11:00"))

        # Disjoint
        self.assertFalse(is_overlapping("10:00", "11:00", "12:00", "13:00"))
        self.assertFalse(is_overlapping("14:00", "15:00", "12:00", "13:00"))

    def test_find_next_free_date_and_slot_clamps_past_date_and_skips_busy_09(self):
        fake_today = date(2026, 12, 7)  # Monday
        busy_mock = AsyncMock(return_value=[("09:00", "10:00")])

        with patch("app.services.cos_access.cos_today", return_value=fake_today), patch(
            "app.core.scheduling._collect_occupied_slots", busy_mock
        ):
            sched_date, start_t, end_t = asyncio.run(
                find_next_free_date_and_slot(None, user_id=7, target_date="2026-12-01")
            )

        self.assertEqual(sched_date, "2026-12-07")
        self.assertEqual((start_t, end_t), ("10:00", "11:00"))
        busy_mock.assert_awaited_once_with(None, 7, "2026-12-07", exclude_task_id=None)

    def test_find_next_free_date_and_slot_advances_when_day_is_full(self):
        fake_today = date(2026, 12, 7)  # Monday

        async def mock_occupied(_db, _uid, day_str, exclude_task_id=None):
            if day_str == "2026-12-07":
                return list(STANDARD_ONE_HOUR_SLOTS)
            return [("09:00", "10:00"), ("10:00", "11:00")]

        with patch("app.services.cos_access.cos_today", return_value=fake_today), patch(
            "app.core.scheduling._collect_occupied_slots", side_effect=mock_occupied
        ):
            sched_date, start_t, end_t = asyncio.run(
                find_next_free_date_and_slot(None, user_id=8, target_date=None)
            )

        self.assertEqual(sched_date, "2026-12-08")
        self.assertEqual((start_t, end_t), ("11:00", "12:00"))

    def test_find_next_free_date_and_slot_skips_sunday(self):
        fake_sunday = date(2026, 12, 6)  # Sunday
        expected_monday = (fake_sunday + timedelta(days=1)).isoformat()
        busy_mock = AsyncMock(return_value=[])

        with patch("app.services.cos_access.cos_today", return_value=fake_sunday), patch(
            "app.core.scheduling._collect_occupied_slots", busy_mock
        ):
            sched_date, start_t, end_t = asyncio.run(
                find_next_free_date_and_slot(None, user_id=3, target_date="2026-12-06")
            )

        self.assertEqual(sched_date, expected_monday)
        self.assertEqual((start_t, end_t), ("09:00", "10:00"))


if __name__ == "__main__":
    unittest.main()
