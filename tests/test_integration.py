"""설정 로드부터 수집, DB, Discord 전송까지 연결되는 경로를 검증한다."""

import asyncio
import io
import os
import signal
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bot.client import SecNewsClient
from collectors.models import Batch
from config import DeliverySettings, HttpSettings, Settings, load_settings
from main import main, run_bot
from tests.support import NEWS, article, rows, setup_database, store
from utils.http import HttpError


class ConfigTests(unittest.TestCase):
    def test_missing_environment_names_at_entry_point(self):
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("config.load_dotenv"),
            redirect_stderr(stderr),
        ):
            self.assertEqual(main(), 2)
        output = stderr.getvalue()
        self.assertIn("필수 환경 변수 누락", output)
        for name in (
            "DISCORD_BOT_TOKEN",
            "DISCORD_DAILYSECU_CHANNEL_ID",
            "DISCORD_CVE_CHANNEL_ID",
            "DISCORD_CTF_CHANNEL_ID",
        ):
            self.assertIn(name, output)

    def test_defaults_and_unique_channel_mapping(self):
        env = {
            "DISCORD_BOT_TOKEN": "test-discord-token",
            "GITHUB_TOKEN": "test-github-token",
        }
        suffixes = (
            "SECURITYWEEK",
            "BLEEPINGCOMPUTER",
            "THN",
            "DAILYSECU",
            "BOANNEWS",
            "CVE",
            "CTF",
        )
        for index, name in enumerate(suffixes, 4101):
            env[f"DISCORD_{name}_CHANNEL_ID"] = str(index)
        with (
            patch.dict(os.environ, env, clear=True),
            patch("config.load_dotenv"),
        ):
            settings = load_settings()
        intervals = {
            source.key: source.interval_seconds for source in settings.sources
        }
        self.assertEqual(
            intervals,
            {
                "securityweek": 300,
                "bleepingcomputer": 300,
                "thehackernews": 600,
                "dailysecu": 600,
                "boannews": 600,
                "cve": 300,
                "ctf": 3600,
            },
        )
        configured_timezones = {
            source.key: source.publication_timezone.utcoffset(None)
            for source in settings.sources
            if source.publication_timezone is not None
        }
        korean_offset = timedelta(hours=9)
        self.assertEqual(
            configured_timezones,
            {"boannews": korean_offset, "dailysecu": korean_offset},
        )
        self.assertEqual(len(settings.sources), 7)
        self.assertNotIn("test-discord-token", repr(settings))
        self.assertNotIn("test-github-token", repr(settings))


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_failing_source_does_not_block_another_or_duplicate_workers(
        self,
    ):
        db = setup_database(self)
        failing = replace(
            NEWS, key="failing", name="Failing feed", channel_id=4190
        )
        store(db, NEWS, article("baseline"))
        opts = Settings(
            "mock-token",
            None,
            None,
            (failing, NEWS),
            db.path,
            db.path.parent,
            "INFO",
            7,
            HttpSettings(),
            DeliverySettings(),
            32,
        )
        client = SecNewsClient(opts, db)
        bad = Mock()
        bad.collect.side_effect = HttpError("HTTP 503")
        good = Mock()
        good.collect.return_value = Batch(
            [article("baseline"), article("new")]
        )
        sent = asyncio.Event()

        async def send(**_kwargs):
            sent.set()
            return SimpleNamespace(id=502)

        channel = SimpleNamespace(send=AsyncMock(side_effect=send))
        with (
            patch.object(client, "_collector", side_effect=[bad, good]),
            patch.object(
                client, "get_partial_messageable", return_value=channel
            ) as route,
        ):
            try:
                await client.on_ready()
                workers = tuple(client._workers)
                await asyncio.wait_for(sent.wait(), 5)
                await client.on_disconnect()
                await client.on_resumed()
                await client.on_ready()
                self.assertEqual(tuple(client._workers), workers)
                route.assert_called_once_with(NEWS.channel_id)
            finally:
                await client.stop_workers()
                await client.close()
        bad.collect.assert_called_once()
        good.collect.assert_called_once()
        self.assertEqual(
            rows(
                db,
                "SELECT initialized, consecutive_failures FROM sources "
                "WHERE id = ?",
                (failing.key,),
            ),
            [(0, 1)],
        )
        self.assertEqual(
            rows(db, "SELECT status, message_id FROM deliveries ORDER BY id"),
            [("skipped", None), ("sent", "502")],
        )

    async def test_sigterm_path_drains_workers_and_closes_discord(self):
        db = setup_database(self)
        opts = Settings(
            "mock-token",
            None,
            None,
            (NEWS,),
            db.path,
            db.path.parent,
            "INFO",
            7,
            HttpSettings(),
            DeliverySettings(),
            32,
        )
        started = asyncio.Event()

        async def start(_token):
            started.set()
            await asyncio.Future()

        client = SimpleNamespace(
            start=AsyncMock(side_effect=start),
            stop_workers=AsyncMock(),
            close=AsyncMock(),
        )
        with (
            patch("main.SecNewsClient", return_value=client),
            patch(
                "main.signal.signal", return_value=signal.SIG_DFL
            ) as register,
        ):
            task = asyncio.create_task(run_bot(opts, db))
            try:
                await asyncio.wait_for(started.wait(), 5)
                handler = next(
                    call.args[1]
                    for call in register.call_args_list
                    if call.args[0] == signal.SIGTERM
                )
                handler(signal.SIGTERM, None)
                await asyncio.wait_for(task, 5)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            register.assert_any_call(signal.SIGTERM, signal.SIG_DFL)
        client.stop_workers.assert_awaited_once()
        client.close.assert_awaited_once()
