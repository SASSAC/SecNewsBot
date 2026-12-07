"""CTFtime 이벤트별 식별자, 일정과 누락 필드를 검증한다."""

import unittest

from collectors.ctf import UPCOMING_RSS, parse_events
from collectors.models import CollectionError, ctf_in_future
from tests.support import FIXTURES, response


class CtfTests(unittest.TestCase):
    def test_event_metadata_and_missing_end(self):
        raw = (FIXTURES / "ctftime.rss").read_bytes()
        event, sparse = parse_events(response(UPCOMING_RSS, raw))
        self.assertEqual(event.event_id, 1234)
        self.assertEqual(event.title, "온라인 테스트 대회")
        self.assertEqual(event.event_format, "Jeopardy")
        self.assertEqual(event.location, "온라인")
        self.assertEqual(event.link, "https://event.example/")
        self.assertEqual(event.ctftime_link, "https://ctftime.org/event/1234/")
        self.assertEqual(event.start_at, "2099-12-11T12:00:00.000000Z")
        self.assertEqual(event.finish_at, "2099-12-13T12:00:00.000000Z")
        self.assertEqual(sparse.event_id, 5678)
        self.assertEqual(sparse.start_at, "2099-12-21T03:00:00.000000Z")
        self.assertIsNone(sparse.finish_at)
        self.assertIsNone(sparse.location)
        self.assertIsNone(sparse.link)

    def test_past_event_and_unknown_schedule(self):
        past = "2026-12-01T00:00:00.000000Z"
        now = "2026-12-02T00:00:00.000000Z"
        future = "2026-12-03T00:00:00.000000Z"
        self.assertFalse(ctf_in_future(past, now, now))
        self.assertFalse(ctf_in_future(None, None, now))
        self.assertFalse(ctf_in_future(past, None, now))
        self.assertTrue(ctf_in_future(future, None, now))
        self.assertTrue(ctf_in_future(past, future, now))

    def test_malformed_feed(self):
        with self.assertRaisesRegex(CollectionError, "XML"):
            parse_events(response(UPCOMING_RSS, b"<rss><channel>"))
