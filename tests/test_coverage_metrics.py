"""Synthetic tests only; no municipal or competitor dataset."""
import unittest
from datetime import date, datetime
from tools.coverage_metrics import Availability as A, MeetingCoverage, summarize_coverage

DAY = date(2026, 12, 7)
START = date(2026, 12, 1)


def row(mid="a", day=DAY, cancelled=False, agenda=A.INDEXED,
        minutes=A.PENDING, transcript=A.UNKNOWN):
    return MeetingCoverage(mid, day, cancelled, agenda, minutes, transcript)


def summary(*rows):
    return summarize_coverage(rows, start=START, as_of=DAY)


class CoverageTests(unittest.TestCase):
    def test_pending_and_unknown_are_not_indexed(self):
        r = summary(row())["records"]
        self.assertEqual(r["agenda"]["coverage_percent"], 100)
        self.assertEqual(r["minutes"]["coverage_percent"], 0)
        self.assertEqual(r["transcript"]["states"]["unknown"], 1)

    def test_distinct_denominators(self):
        r = summary(row(), row("b", transcript=A.OUT_OF_SCOPE))["records"]
        self.assertEqual(r["agenda"]["eligible"], 2)
        self.assertEqual(r["transcript"]["eligible"], 1)

    def test_cancelled_and_future_excluded(self):
        r = summary(row(), row("b", cancelled=True),
                    row("c", day=date(2026, 12, 8)))
        self.assertEqual(r["calendar_meetings_due_or_held"], 1)
        self.assertEqual(r["excluded"], {"cancelled": 1, "outside_window": 1})

    def test_inclusive_start(self):
        self.assertEqual(summary(row(day=START))["calendar_meetings_due_or_held"], 1)

    def test_empty_is_not_complete(self):
        self.assertIsNone(summary()["records"]["agenda"]["coverage_percent"])

    def test_all_out_of_scope(self):
        self.assertIsNone(summary(row(transcript=A.OUT_OF_SCOPE))["records"]["transcript"]["coverage_percent"])

    def test_source_absent_different_from_available(self):
        r = summary(row(minutes=A.SOURCE_ABSENT), row("b", minutes=A.SOURCE_AVAILABLE))["records"]["minutes"]
        self.assertEqual(r["states"]["source_absent_confirmed"], 1)
        self.assertEqual(r["states"]["source_available_not_indexed"], 1)
        self.assertEqual(r["eligible"], 2)

    def test_duplicates_fail_closed_even_if_excluded(self):
        with self.assertRaises(ValueError):
            summary(row(), row(cancelled=True))

    def test_invalid_availability_rejected(self):
        with self.assertRaises(ValueError):
            summary(row(minutes="indexed"))

    def test_bad_date_or_flag_rejected(self):
        for bad in (row(day=datetime(2026, 12, 7)), row(cancelled=1)):
            with self.assertRaises(ValueError):
                summary(bad)

    def test_bad_window_rejected(self):
        with self.assertRaises(ValueError):
            summarize_coverage([], start=DAY, as_of=START)

    def test_fraction(self):
        r = summary(row(), row("b", agenda=A.UNKNOWN), row("c", agenda=A.PENDING))
        self.assertEqual(r["records"]["agenda"]["coverage_percent"], 33.33)

    def test_invalid_identity_rejected(self):
        for identity in ("", " a", None):
            with self.assertRaises(ValueError):
                summary(row(identity))


if __name__ == "__main__":
    unittest.main()
