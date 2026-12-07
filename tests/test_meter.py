import unittest
from unittest import mock

from camelopard.meter import RequestMeter

# The monotonic clock counts seconds with their fractions, from an arbitrary point.
CLOCK = 0.5


def at(seconds):
    return mock.patch(
        "camelopard.meter.time.monotonic",
        return_value=CLOCK + seconds
    )


class RequestMeterTest(unittest.TestCase):

    def test_counts_by_window_and_origin(self):
        meter = RequestMeter()
        with mock.patch("camelopard.meter.time.monotonic", return_value=0):
            meter.record("sync")
        with mock.patch("camelopard.meter.time.monotonic", return_value=240):
            meter.record("page")
            meter.record("page")
        with mock.patch("camelopard.meter.time.monotonic", return_value=250):
            snapshot = meter.snapshot()
        self.assertEqual(
            snapshot["windows"]["1m"],
            {"total": 2, "byOrigin": {"page": 2}}
        )
        self.assertEqual(
            snapshot["windows"]["5m"]["byOrigin"],
            {"sync": 1, "page": 2}
        )
        self.assertEqual(snapshot["sinceStart"], 3)

    def test_requests_exactly_a_window_old_still_count(self):
        meter = RequestMeter()
        with at(0):
            meter.record("sync")
        with at(600):
            meter.record("page")
        with at(840):
            meter.record("page")
        with at(900):
            meter.record("page")
            snapshot = meter.snapshot()
        self.assertEqual(
            snapshot["windows"],
            {
                "1m": {"total": 2, "byOrigin": {"page": 2}},
                "5m": {"total": 3, "byOrigin": {"page": 3}},
                "15m": {"total": 4, "byOrigin": {"sync": 1, "page": 3}},
            }
        )

    def test_forgets_after_fifteen_minutes(self):
        meter = RequestMeter()
        with mock.patch("camelopard.meter.time.monotonic", return_value=0):
            meter.record("page")
        with mock.patch("camelopard.meter.time.monotonic", return_value=16 * 60):
            snapshot = meter.snapshot()
        self.assertEqual(snapshot["windows"]["15m"]["total"], 0)
        self.assertEqual(snapshot["sinceStart"], 1)

    def test_keeps_no_request_older_than_its_longest_window(self):
        # The server runs for days and records every request: what no window shows any more must not stay
        # in memory. The windows' totals cannot tell, since each filters its own requests.
        meter = RequestMeter()
        for seconds in (0, 60, 17 * 60):
            with at(seconds):
                meter.record("sync")
        self.assertEqual(
            [at_s - CLOCK for at_s, _ in meter._recent],
            [17 * 60]
        )
        with at(33 * 60):
            meter.snapshot()
        self.assertEqual(
            list(meter._recent),
            []
        )

    def test_nothing_sent_yet_counts_zero(self):
        with mock.patch(
                "camelopard.meter.time.time",
                return_value=1764000000.25
        ):
            meter = RequestMeter()
        with at(0):
            snapshot = meter.snapshot()
        empty = {"total": 0, "byOrigin": {}}
        # startedAt in milliseconds: what the page's Date takes.
        self.assertEqual(
            snapshot,
            {"windows": {"1m": empty, "5m": empty, "15m": empty}, "sinceStart": 0, "startedAt": 1764000000250}
        )

    def test_summary_keeps_only_the_totals(self):
        meter = RequestMeter()
        with mock.patch("camelopard.meter.time.monotonic", return_value=0):
            meter.record("page")
            snapshot = meter.snapshot(False)
        self.assertEqual(
            snapshot,
            {"windows": {"1m": {"total": 1}, "5m": {"total": 1}, "15m": {"total": 1}}}
        )
