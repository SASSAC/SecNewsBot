"""뉴스 RSS/Atom 파싱과 조건부 요청을 검증한다."""

import unittest
from dataclasses import replace
from datetime import timedelta, timezone
from unittest.mock import Mock

from collectors.models import CollectionError, SourceState
from collectors.news import NewsCollector, parse_news
from tests.support import FIXTURES, NEWS, response


class NewsTests(unittest.TestCase):
    def test_rss_title_url_summary_and_utc(self):
        raw = (FIXTURES / "news.rss").read_bytes()
        items = parse_news(response(NEWS.url, raw), NEWS)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.title, "브라우저 업데이트")
        self.assertEqual(item.link, "https://news.example/article?edition=1")
        self.assertEqual(item.published_at, "2026-12-04T05:00:00.000000Z")
        self.assertEqual(item.summary, "새로운 업데이트 안내 두 번째 문장.")
        self.assertTrue(item.collected_at.endswith("Z"))
        self.assertIsNone(
            parse_news(
                response(NEWS.url, raw), replace(NEWS, summary_chars=0)
            )[0].summary
        )

    def test_atom_and_relative_url(self):
        raw = (FIXTURES / "news.atom").read_bytes()
        (item,) = parse_news(response(NEWS.url, raw), NEWS)
        self.assertEqual(item.link, "https://news.example/articles/atom")
        self.assertEqual(item.summary, "An Atom summary")
        self.assertEqual(item.published_at, "2026-12-04T07:00:00.000000Z")

    def test_feed_timezone_applies_to_dates_with_no_offset(self):
        source = replace(
            NEWS, publication_timezone=timezone(timedelta(hours=9))
        )
        raw = (FIXTURES / "news.rss").read_bytes()
        for pubdate, utc_time in (
            (b"2026-12-08 11:04:02", "2026-12-08T02:04:02.000000Z"),
            (b"2026-12-08T11:04:02+08:00", "2026-12-08T03:04:02.000000Z"),
            (
                b"Tue, 08 Dec 2026 11:04:02 +0800",
                "2026-12-08T03:04:02.000000Z",
            ),
        ):
            with self.subTest(pubdate=pubdate):
                body = raw.replace(b"Fri, 04 Dec 2026 14:00:00 +0900", pubdate)
                (item,) = parse_news(response(NEWS.url, body), source)
                self.assertEqual(item.published_at, utc_time)

    def test_full_feed_extent_and_empty_feed(self):
        def feed(size):
            items = "".join(
                f"<item><title>Title {idx}</title>"
                f"<link>https://news.example/{idx}</link></item>"
                for idx in range(size)
            )
            rss = f"<rss version='2.0'><channel>{items}</channel></rss>"
            return response(NEWS.url, rss.encode())

        self.assertEqual(len(parse_news(feed(55), NEWS)), 55)
        self.assertEqual(parse_news(feed(0), NEWS), [])

    def test_html_and_invalid_entries_fail(self):
        for body in (
            b"<html><body>Unavailable</body></html>",
            b"<rss version='2.0'><channel><item><title>bad</title>"
            b"<link>javascript:alert(1)</link></item></channel></rss>",
        ):
            with self.subTest(body=body), self.assertRaises(CollectionError):
                parse_news(response(NEWS.url, body), NEWS)

    def test_conditional_fetch_and_robots_cache(self):
        http = Mock()
        http.get.side_effect = [
            response(
                "https://news.example/robots.txt",
                b"User-agent: *\nCrawl-delay: 2\n",
            ),
            response(
                NEWS.url, (FIXTURES / "news.rss").read_bytes(), ETag='"fresh"'
            ),
            response(NEWS.url, b"", status=304),
        ]
        collector = NewsCollector(NEWS)
        initial = collector.collect(http, SourceState(False, "attempt"))
        self.assertEqual(initial.cursor, NEWS.url)
        self.assertEqual(len(initial.items), 1)
        current = collector.collect(
            http, SourceState(True, "attempt", initial.cursor, initial.etag)
        )
        self.assertEqual(current.items, [])
        self.assertEqual(current.etag, '"fresh"')
        self.assertEqual(http.get.call_count, 3)
        self.assertEqual(http.get.call_args.kwargs["minimum_gap"], 2)
        self.assertEqual(
            http.get.call_args.kwargs["headers"], {"If-None-Match": '"fresh"'}
        )

    def test_wildcard_robots_checks_redirect_target(self):
        http = Mock()
        http.get.side_effect = [
            response("https://news.example/robots.txt", b""),
            response(
                NEWS.url,
                b"",
                status=302,
                Location="https://other.example/private/feed",
            ),
            response(
                "https://other.example/robots.txt",
                b"User-agent: *\nDisallow: /*/feed$\n",
            ),
        ]
        with self.assertRaisesRegex(CollectionError, "robots.txt"):
            NewsCollector(NEWS).collect(http, SourceState(False, "attempt"))
        self.assertEqual(http.get.call_count, 3)
