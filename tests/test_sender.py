"""Discord 채널 라우팅, 전송 제한, 재시도와 관리자 알림을 검증한다."""

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from discord.http import handle_message_parameters

from bot.embeds import MENTIONS, NEUTRAL, make_embed
from bot.sender import DiscordSender
from collectors.models import CtfEvent, CveRecord
from collectors.news import parse_news
from config import DeliverySettings
from database.db import Delivery
from tests.support import (
    CTF,
    CVE,
    FIXTURES,
    NEWS,
    article,
    response,
    rows,
    setup_database,
    store,
)
from utils.validators import utc_stamp


class SenderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = setup_database(self)
        self.client = Mock()
        self.channel = SimpleNamespace(
            send=AsyncMock(return_value=SimpleNamespace(id=501))
        )
        self.client.get_partial_messageable.return_value = self.channel

    def _expire_retry(self):
        rows(
            self.db,
            "UPDATE deliveries SET next_attempt_at = ? "
            "WHERE status = 'failed'",
            ("2000-01-01T00:00:00.000000Z",),
        )

    async def test_success_and_no_bootstrap_messages(self):
        store(self.db, NEWS, article("baseline"))
        sender = DiscordSender(self.client, self.db, DeliverySettings(), None)
        self.assertFalse(await sender.send_next())
        self.channel.send.assert_not_called()
        headline = "@everyone <@123456789012345678> *Test*"
        store(self.db, NEWS, article("new", title=headline))
        self.assertTrue(await sender.send_next())
        self.assertFalse(await sender.send_next())
        self.client.get_partial_messageable.assert_called_once_with(
            NEWS.channel_id
        )
        params = self.channel.send.await_args.kwargs
        self.assertEqual(params["allowed_mentions"].to_dict(), {"parse": []})
        self.assertNotIn("@everyone", params["embed"].title)
        self.assertEqual(params["embed"].url, "https://news.example/new")
        payload = handle_message_parameters(
            nonce=params["nonce"], allowed_mentions=MENTIONS
        ).payload
        self.assertTrue(payload["enforce_nonce"])
        self.assertEqual(
            rows(
                self.db,
                "SELECT status, attempts, message_id FROM deliveries "
                "ORDER BY id",
            ),
            [("skipped", 0, None), ("sent", 1, "501")],
        )

    async def test_news_embed_includes_correct_korean_publication_time(self):
        korea = timezone(timedelta(hours=9))
        source = replace(NEWS, publication_timezone=korea)
        raw = (FIXTURES / "news.rss").read_bytes().replace(
            b"Fri, 04 Dec 2026 14:00:00 +0900", b"2026-12-08 11:04:02"
        )
        (item,) = parse_news(response(source.url, raw), source)
        store(self.db, source)
        store(self.db, source, item)
        sender = DiscordSender(self.client, self.db, DeliverySettings(), None)

        self.assertTrue(await sender.send_next())
        embed = self.channel.send.await_args.kwargs["embed"]
        fields = {field.name: field.value for field in embed.fields}
        published = datetime(2026, 12, 8, 11, 4, 2, tzinfo=korea)
        timestamp = int(published.timestamp())
        self.assertEqual(fields["발행 시각"], f"<t:{timestamp}:f>")

    async def test_failed_attempt_is_retried_with_same_nonce(self):
        store(self.db, NEWS)
        store(self.db, NEWS, article("new"))
        self.channel.send.side_effect = [
            OSError("secret must not be written"),
            SimpleNamespace(id=502),
        ]
        sender = DiscordSender(
            self.client, self.db, DeliverySettings(retries=1, backoff=10), None
        )
        self.assertTrue(await sender.send_next())
        status, attempts, retry_at, error = rows(
            self.db,
            "SELECT status, attempts, next_attempt_at, error FROM deliveries",
        )[0]
        self.assertEqual((status, attempts, error), ("failed", 1, "OSError"))
        self.assertGreater(retry_at, utc_stamp())
        self.assertFalse(await sender.send_next())
        self._expire_retry()
        self.assertTrue(await sender.send_next())
        first, second = self.channel.send.await_args_list
        self.assertEqual(first.kwargs["nonce"], second.kwargs["nonce"])
        self.assertEqual(
            rows(
                self.db, "SELECT status, attempts, message_id FROM deliveries"
            ),
            [("sent", 2, "502")],
        )

    async def test_max_attempts_and_admin_alert_cooldown(self):
        store(self.db, NEWS)
        store(self.db, NEWS, article("one"), article("two"))
        self.channel.send.side_effect = TimeoutError
        admin = SimpleNamespace(send=AsyncMock(side_effect=OSError))
        self.client.get_partial_messageable.side_effect = lambda channel_id: (
            admin if channel_id == 4199 else self.channel
        )
        sender = DiscordSender(
            self.client, self.db, DeliverySettings(retries=1), 4199
        )
        self.assertTrue(await sender.send_next())
        self.assertTrue(await sender.send_next())
        self.assertFalse(await sender.send_next())
        self._expire_retry()
        self.assertTrue(await sender.send_next())
        self.assertTrue(await sender.send_next())
        self.assertFalse(await sender.send_next())
        await sender.notify_admin()
        await sender.notify_admin()
        admin.send.assert_awaited_once()
        self.assertIn("2건", admin.send.await_args.args[0])
        self.assertEqual(
            rows(self.db, "SELECT status, attempts FROM deliveries"),
            [("failed", 2), ("failed", 2)],
        )

    async def test_rejected_cve_and_expired_ctf_in_queue_are_skipped(self):
        store(self.db, CVE)
        store(self.db, CTF)
        now = datetime.now(UTC)
        event = CtfEvent(
            1,
            "Example Event",
            None,
            None,
            None,
            utc_stamp(now + timedelta(days=1)),
            None,
            "https://ctftime.org/event/1/",
            utc_stamp(now),
        )
        cve_id = "CVE-2099-0001"
        cve = CveRecord(
            cve_id,
            None,
            None,
            None,
            None,
            None,
            f"https://www.cve.org/CVERecord?id={cve_id}",
            None,
            None,
            utc_stamp(now),
            "PUBLISHED",
            True,
        )
        store(self.db, CTF, event)
        store(self.db, CVE, cve)
        store(
            self.db,
            CTF,
            replace(event, finish_at=utc_stamp(now - timedelta(days=1))),
        )
        store(self.db, CVE, replace(cve, state="REJECTED", is_new=False))
        sender = DiscordSender(self.client, self.db, DeliverySettings(), None)
        self.assertTrue(await sender.send_next())
        self.assertTrue(await sender.send_next())
        self.channel.send.assert_not_called()
        self.assertEqual(
            rows(self.db, "SELECT status FROM deliveries"),
            [("skipped",), ("skipped",)],
        )

    async def test_routes_new_cve_and_ctf_to_their_own_channels(self):
        store(self.db, CVE)
        store(self.db, CTF)
        now = datetime.now(UTC)
        event = CtfEvent(
            123,
            "Example Event",
            "Jeopardy",
            "온라인",
            utc_stamp(now + timedelta(days=1)),
            utc_stamp(now + timedelta(days=2)),
            "https://event.example/",
            "https://ctftime.org/event/123/",
            utc_stamp(now),
        )
        cve_id = "CVE-2099-0001"
        cve = CveRecord(
            cve_id,
            "Example",
            "설명",
            "Example Widget",
            7.2,
            "HIGH",
            f"https://www.cve.org/CVERecord?id={cve_id}",
            None,
            None,
            utc_stamp(now),
            "PUBLISHED",
            True,
        )
        store(self.db, CVE, cve)
        store(self.db, CTF, event)
        sender = DiscordSender(self.client, self.db, DeliverySettings(), None)
        self.assertTrue(await sender.send_next())
        self.assertTrue(await sender.send_next())
        channels = [
            call.args[0]
            for call in self.client.get_partial_messageable.call_args_list
        ]
        self.assertEqual(channels, [CVE.channel_id, CTF.channel_id])
        embeds = [
            call.kwargs["embed"] for call in self.channel.send.await_args_list
        ]
        self.assertEqual(
            [embed.title for embed in embeds], [cve_id, event.title]
        )
        self.assertEqual(embeds[0].url, cve.link)
        self.assertEqual(embeds[1].url, event.ctftime_link)
        self.assertIn(
            "<https://event.example/>",
            [field.value for field in embeds[1].fields],
        )

    def test_embed_limits_including_unicode_and_cve_neutral_color(self):
        heavy_text = "😀*" * 1500
        common = {
            "cve_id": "CVE-2099-0001",
            "link": "https://www.cve.org/",
            "title": heavy_text,
            "description": heavy_text,
            "affected_products": heavy_text,
            "cvss_score": None,
            "severity": None,
            "published_at": None,
        }
        embed = make_embed(Delivery(1, "cve", 4102, 1, common))

        def units(value):
            return len(value.encode("utf-16-le")) // 2

        field_units = [
            units(field.name) + units(field.value) for field in embed.fields
        ]
        self.assertLessEqual(
            units(embed.title) + units(embed.description) + sum(field_units),
            6000,
        )
        self.assertLessEqual(units(embed.description), 4096)
        self.assertTrue(
            all(units(field.value) <= 1024 for field in embed.fields)
        )
        self.assertEqual(embed.color.value, NEUTRAL)
        high = make_embed(
            Delivery(
                1,
                "cve",
                4102,
                1,
                {**common, "cvss_score": 7.4, "severity": "HIGH"},
            )
        )
        self.assertNotEqual(high.color.value, NEUTRAL)
