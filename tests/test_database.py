"""수집 상태, 데이터 무결성, 트랜잭션과 전송 선점을 검증한다."""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

from collectors.models import Batch, CtfEvent, CveRecord
from database.db import Database
from tests.support import CTF, CVE, NEWS, article, rows, setup_database, store
from utils.validators import utc_stamp


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.db = setup_database(self)

    def test_first_run_new_source_duplicates_and_restart(self):
        a, b, c = (article(path) for path in ("one", "two", "three"))
        initial = store(self.db, NEWS, a, cursor="feed-v1")
        self.assertEqual(
            (initial.new, initial.queued, initial.skipped), (1, 0, 1)
        )
        self.assertIsNone(self.db.claim_delivery(datetime.now(UTC), 2, 60))

        second_source = replace(NEWS, key="test_news_2", channel_id=4201)
        initial_two = store(self.db, second_source, b)
        self.assertEqual((initial_two.new, initial_two.skipped), (1, 1))
        restarted = Database(self.db.path)
        restarted.initialize()
        state = restarted.start_attempt(NEWS)
        self.assertTrue(state.initialized)
        self.assertEqual(state.cursor, "feed-v1")
        result = restarted.store_batch(
            NEWS, state, Batch([a, b, c], cursor="feed-v2")
        )
        self.assertEqual(
            (result.new, result.duplicates, result.queued), (1, 2, 1)
        )
        self.assertEqual(
            rows(restarted, "SELECT status FROM deliveries ORDER BY id"),
            [("skipped",), ("skipped",), ("pending",)],
        )
        self.assertEqual(rows(restarted, "SELECT COUNT(*) FROM news"), [(3,)])

    def test_corrected_publication_time_updates_existing_news_only(self):
        store(self.db, NEWS)
        old = replace(article("existing"), published_at="2026-12-08T11:04:02Z")
        store(self.db, NEWS, old)
        delivery = self.db.claim_delivery(datetime.now(UTC), 2, 60)
        self.assertTrue(
            self.db.finish_delivery(delivery, "sent", message_id="501")
        )

        source = replace(
            NEWS, publication_timezone=timezone(timedelta(hours=9))
        )
        corrected = replace(old, published_at="2026-12-08T02:04:02Z")
        result = store(self.db, source, corrected)
        self.assertEqual(
            (result.new, result.duplicates, result.queued), (0, 1, 0)
        )
        self.assertEqual(
            rows(
                self.db,
                "SELECT published_at FROM news WHERE link = ?",
                (old.link,),
            ),
            [(corrected.published_at,)],
        )
        self.assertEqual(
            rows(self.db, "SELECT status, message_id FROM deliveries"),
            [("sent", "501")],
        )

    def test_failed_baseline_and_atomic_rollback(self):
        state = self.db.start_attempt(NEWS)
        self.db.fail_attempt(NEWS, state)
        self.assertEqual(
            rows(
                self.db,
                "SELECT initialized, consecutive_failures FROM sources",
            ),
            [(0, 1)],
        )
        state = self.db.start_attempt(NEWS)
        bad_item = replace(article("invalid"), title=None)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.store_batch(
                NEWS, state, Batch([article("a"), bad_item], "cursor")
            )
        self.assertEqual(rows(self.db, "SELECT COUNT(*) FROM news"), [(0,)])
        self.assertEqual(
            rows(self.db, "SELECT COUNT(*) FROM deliveries"), [(0,)]
        )
        self.assertEqual(
            rows(self.db, "SELECT initialized, cursor FROM sources"),
            [(0, None)],
        )
        good = store(self.db, NEWS, article("a"), cursor="cursor")
        self.assertEqual(good.skipped, 1)
        self.assertEqual(
            rows(self.db, "SELECT consecutive_failures FROM sources"), [(0,)]
        )

    def test_stale_collection_cannot_roll_back_cursor(self):
        older = self.db.start_attempt(NEWS)
        current = self.db.start_attempt(NEWS)
        self.db.store_batch(
            NEWS, current, Batch([article("current")], "current")
        )
        self.assertIsNone(
            self.db.store_batch(
                NEWS, older, Batch([article("older")], "older")
            )
        )
        self.assertEqual(
            rows(self.db, "SELECT initialized, cursor FROM sources"),
            [(1, "current")],
        )

    def test_cve_insert_update_rejected_and_historical_update(self):
        store(self.db, CVE, cursor="baseline")
        record = CveRecord(
            "CVE-2099-0001",
            "Initial title",
            None,
            None,
            6.9,
            "MEDIUM",
            "https://www.cve.org/CVERecord?id=CVE-2099-0001",
            None,
            None,
            utc_stamp(),
            "PUBLISHED",
            True,
        )
        store(self.db, CVE, record, cursor="new")
        store(
            self.db,
            CVE,
            replace(
                record,
                title="Updated title",
                cvss_score=7.2,
                severity="HIGH",
                is_new=False,
            ),
            cursor="updated",
        )
        rejected = replace(record, cve_id="CVE-2099-0002", state="REJECTED")
        historical = replace(record, cve_id="CVE-2099-0003", is_new=False)
        store(self.db, CVE, rejected, historical, cursor="last")
        self.assertEqual(
            rows(
                self.db,
                "SELECT title, cvss_score, severity FROM cves WHERE id = 1",
            ),
            [("Updated title", 7.2, "HIGH")],
        )
        self.assertEqual(
            rows(self.db, "SELECT status FROM deliveries ORDER BY id"),
            [("pending",), ("skipped",), ("skipped",)],
        )

    def test_first_ctf_collection_queues_upcoming_event_once(self):
        now = datetime.now(UTC)
        event = CtfEvent(
            1234,
            "Fixture event",
            "Jeopardy",
            "온라인",
            utc_stamp(now + timedelta(days=1)),
            utc_stamp(now + timedelta(days=2)),
            None,
            "https://ctftime.org/event/1234/",
            utc_stamp(now),
        )
        expired = replace(
            event,
            event_id=5678,
            start_at=utc_stamp(now - timedelta(days=2)),
            finish_at=utc_stamp(now - timedelta(days=1)),
        )
        initial = store(self.db, CTF, event, expired)
        self.assertEqual(
            (initial.new, initial.queued, initial.skipped), (2, 1, 1)
        )
        result = store(
            self.db, CTF, replace(event, title="Edited fixture event")
        )
        self.assertEqual((result.duplicates, result.queued), (1, 0))
        self.assertEqual(
            rows(
                self.db, "SELECT title FROM ctfs WHERE event_id = ?", (1234,)
            ),
            [("Edited fixture event",)],
        )
        self.assertEqual(
            rows(self.db, "SELECT status FROM deliveries ORDER BY id"),
            [("pending",), ("skipped",)],
        )

    def test_initially_skipped_ctf_is_queued_once_if_still_in_feed(self):
        now = datetime.now(UTC)
        current = CtfEvent(
            1234,
            "Upcoming fixture",
            None,
            None,
            utc_stamp(now + timedelta(days=1)),
            utc_stamp(now + timedelta(days=2)),
            None,
            "https://ctftime.org/event/1234/",
            utc_stamp(now),
        )
        previously_upcoming = replace(current, event_id=5678)
        absent = replace(current, event_id=9100)
        store(self.db, CTF, current, previously_upcoming, absent)
        # 이전 버전이 최초 수집을 생략했을 때의 전송 기록을 재현한다.
        rows(
            self.db,
            """UPDATE deliveries
               SET status = 'skipped', next_attempt_at = NULL, error = ?""",
            ("최초 수집",),
        )
        ended = replace(
            previously_upcoming,
            start_at=utc_stamp(now - timedelta(days=2)),
            finish_at=utc_stamp(now - timedelta(days=1)),
        )
        self.assertEqual(store(self.db, CTF, current, ended).queued, 1)
        delivery = self.db.claim_delivery(datetime.now(UTC), 2, 60)
        self.assertEqual(delivery.payload["event_id"], current.event_id)
        self.assertTrue(
            self.db.finish_delivery(delivery, "sent", message_id="501")
        )
        self.assertEqual(store(self.db, CTF, current, ended).queued, 0)
        self.assertEqual(
            rows(self.db, "SELECT status FROM deliveries ORDER BY id"),
            [("sent",), ("skipped",), ("skipped",)],
        )

    def test_delivery_lease_and_stale_completion_across_connections(self):
        store(self.db, NEWS)
        store(self.db, NEWS, article("once"))
        now = datetime.now(UTC)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(
                    lambda _: self.db.claim_delivery(now, 2, 10), range(2)
                )
            )
        self.assertEqual(sum(job is not None for job in outcomes), 1)
        first = next(job for job in outcomes if job is not None)
        second = Database(self.db.path).claim_delivery(
            now + timedelta(seconds=11), 2, 10
        )
        self.assertEqual(
            (first.id, second.id, second.attempt), (second.id, second.id, 2)
        )
        self.assertFalse(
            self.db.finish_delivery(first, "sent", message_id="100")
        )
        self.assertTrue(
            self.db.finish_delivery(second, "sent", message_id="200")
        )
        self.assertEqual(
            rows(self.db, "SELECT status, message_id FROM deliveries"),
            [("sent", "200")],
        )

    def test_abandoned_last_attempt_is_terminal_and_alert_is_durable(self):
        store(self.db, NEWS)
        store(self.db, NEWS, article("one"), article("two"))
        now = datetime.now(UTC)
        self.assertIsNotNone(self.db.claim_delivery(now, 1, 10))
        self.assertIsNotNone(self.db.claim_delivery(now, 1, 10))
        self.assertIsNone(
            self.db.claim_delivery(now + timedelta(seconds=11), 1, 10)
        )
        alert = self.db.claim_admin_alert(now + timedelta(seconds=11), 60)
        self.assertEqual((alert.count, alert.examples), (2, (1, 2)))
        self.assertIsNone(
            Database(self.db.path).claim_admin_alert(
                now + timedelta(seconds=12), 60
            )
        )

    def test_foreign_key_and_unique_index_plans(self):
        with closing(self.db._connect()) as conn, conn:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    """INSERT INTO deliveries(
                           data_type, data_id, channel_id, status
                       ) VALUES (?, ?, ?, ?)""",
                    ("cve", 100, "12", "pending"),
                )
        for table, query, value in (
            (
                "news",
                "SELECT id FROM news WHERE link = ?",
                "https://news.example/new",
            ),
            ("cves", "SELECT id FROM cves WHERE cve_id = ?", "CVE-2099-0001"),
            ("ctfs", "SELECT id FROM ctfs WHERE event_id = ?", 1234),
        ):
            with self.subTest(table=table):
                detail = rows(
                    self.db, "EXPLAIN QUERY PLAN " + query, (value,)
                )[0][-1]
                self.assertIn(f"SEARCH {table} USING COVERING INDEX", detail)
