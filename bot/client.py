"""Discord 연결과 각 수집 대상의 독립적인 실행 주기를 관리한다."""

import asyncio
import sqlite3
from threading import Event

import discord
from loguru import logger

from bot.embeds import MENTIONS
from bot.sender import DiscordSender
from collectors.ctf import CtfCollector
from collectors.cve import CveCollector
from collectors.models import CollectionError
from collectors.news import NewsCollector
from config import Settings, Source
from database.db import Database
from utils.http import CollectionStopped, HttpClient, HttpError


class SecNewsClient(discord.Client):
    """첫 READY 후 수집 작업을 시작하고 재연결에서 작업을 재사용한다."""

    def __init__(self, settings: Settings, db: Database):
        super().__init__(
            intents=discord.Intents.none(), allowed_mentions=MENTIONS
        )
        self.settings = settings
        self.db = db
        self.sender = DiscordSender(
            self, db, settings.delivery, settings.admin_channel_id
        )
        self._workers: list[asyncio.Task] = []
        self._stopping = asyncio.Event()
        self._http_stop = Event()
        self._delivery_wake = asyncio.Event()
        self._connected = False

    async def on_ready(self) -> None:
        """준비가 완료되면 출처별 작업과 전송 작업을 각각 하나씩 시작한다."""
        self._connected = True
        if self._workers:
            logger.info("Discord 재연결 완료")
        elif not self._stopping.is_set():
            logger.info(
                "Discord 연결 완료 · 수집 대상 {}개",
                len(self.settings.sources),
            )
            self._workers = [
                asyncio.create_task(
                    self._run_source(source), name=f"collect-{source.key}"
                )
                for source in self.settings.sources
            ]
            self._workers.append(
                asyncio.create_task(self._send_loop(), name="discord-send")
            )
        self._delivery_wake.set()

    async def on_resumed(self) -> None:
        """Discord 세션을 복구하면 대기 중인 알림의 전송을 재개한다."""
        self._connected = True
        logger.info("Discord 세션 재개")
        self._delivery_wake.set()

    async def on_disconnect(self) -> None:
        """연결이 끊긴 동안 새 Discord 전송을 잠시 멈춘다."""
        self._connected = False
        if not self._stopping.is_set():
            logger.warning("Discord 연결이 끊겼습니다. 재연결을 기다립니다.")

    def _collector(self, source: Source):
        if source.kind == "news":
            return NewsCollector(source)
        if source.kind == "cve":
            return CveCollector(
                self.settings.github_token, self.settings.cve_max_deltas
            )
        return CtfCollector()

    async def _run_source(self, source: Source) -> None:
        collector = self._collector(source)
        http = HttpClient(self.settings.http, self._http_stop)
        loop = asyncio.get_running_loop()
        try:
            while not self._stopping.is_set():
                started = loop.time()
                retry_after = await self._collect_once(source, collector, http)
                wait = max(
                    0,
                    source.interval_seconds - (loop.time() - started),
                    retry_after,
                )
                try:
                    await asyncio.wait_for(self._stopping.wait(), timeout=wait)
                except TimeoutError:
                    continue
        finally:
            await asyncio.to_thread(http.close)

    async def _collect_once(
        self, source: Source, collector, http: HttpClient
    ) -> float:
        state = None
        try:
            state = await asyncio.to_thread(self.db.start_attempt, source)
            logger.info(
                "{} {} 시작",
                source.name,
                "수집" if state.initialized else "최초 수집",
            )
            batch = await asyncio.to_thread(collector.collect, http, state)
            result = await asyncio.to_thread(
                self.db.store_batch, source, state, batch
            )
        except CollectionStopped:
            return 0
        except Exception as exc:
            # 수집 대상별 장애를 기록하고 해당 작업의 다음 주기까지 진행한다.
            detail = (
                str(exc)
                if isinstance(exc, (CollectionError, sqlite3.Error))
                else type(exc).__name__
            )
            logger.error("{} 수집 실패 ({})", source.name, detail)
            if state is not None:
                try:
                    await asyncio.to_thread(
                        self.db.fail_attempt, source, state
                    )
                except sqlite3.Error as db_error:
                    logger.error(
                        "{} 수집 실패 상태 DB 기록 오류 ({})",
                        source.name,
                        db_error,
                    )
            return exc.retry_after if isinstance(exc, HttpError) else 0

        if result is None:
            logger.debug(
                "{}에서 더 최근에 시작한 수집 작업이 있습니다.", source.name
            )
            return 0
        if result.queued:
            self._delivery_wake.set()
        logger.info(
            "{} {} 및 DB 저장 완료 · 수집 {} · 신규 {} · 중복 {}"
            " · 대기 {} · 생략 {}",
            source.name,
            "수집" if state.initialized else "최초 수집",
            result.total,
            result.new,
            result.duplicates,
            result.queued,
            result.skipped,
        )
        return 0

    async def _send_loop(self) -> None:
        while not self._stopping.is_set():
            self._delivery_wake.clear()
            if self._connected:
                try:
                    processed = await self.sender.send_next()
                    if not self._stopping.is_set() and self._connected:
                        await self.sender.notify_admin()
                    if processed:
                        continue
                except sqlite3.Error as exc:
                    logger.error("전송 대기열 DB 작업 실패 ({})", exc)
                except Exception as exc:
                    logger.error(
                        "Discord 전송 처리 오류 ({})", type(exc).__name__
                    )
            try:
                await asyncio.wait_for(self._delivery_wake.wait(), timeout=5)
            except TimeoutError:
                continue

    async def stop_workers(self) -> None:
        """새 작업을 멈추고 진행 중인 저장과 전송의 종료를 기다린다."""
        self._stopping.set()
        self._http_stop.set()
        self._delivery_wake.set()
        results = await asyncio.gather(*self._workers, return_exceptions=True)
        for worker, result in zip(self._workers, results):
            if isinstance(result, Exception):
                logger.error(
                    "{} 작업 종료 오류 ({})",
                    worker.get_name(),
                    type(result).__name__,
                )
