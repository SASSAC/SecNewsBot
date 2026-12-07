"""SQLite 전송 대기열에서 Discord 메시지를 보내고 시도 결과를 기록한다."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta

import discord
from loguru import logger

from bot.embeds import MENTIONS, make_embed
from collectors.models import ctf_in_future
from config import DeliverySettings
from database.db import Database, Delivery
from utils.validators import utc_stamp


def _nonce(delivery: Delivery) -> str:
    """같은 채널의 같은 정보에 Discord가 확인할 수 있는 nonce를 사용한다."""
    key = {"news": "link", "cve": "cve_id", "ctf": "event_id"}[delivery.kind]
    identity = f"{delivery.kind}:{delivery.channel_id}:{delivery.payload[key]}"
    return hashlib.blake2s(identity.encode(), digest_size=12).hexdigest()


def _error_name(exc: Exception) -> str:
    if isinstance(exc, discord.HTTPException):
        return f"{type(exc).__name__} (HTTP {exc.status}, Discord {exc.code})"
    return type(exc).__name__


class DiscordSender:
    """할당된 Discord 채널로 전송하고 실패 재시도와 관리자 알림을 처리한다."""

    def __init__(
        self,
        client: discord.Client,
        db: Database,
        settings: DeliverySettings,
        admin_channel: int | None,
    ):
        self.client = client
        self.db = db
        self.settings = settings
        self.admin_channel = admin_channel

    async def send_next(self) -> bool:
        """전송 가능한 작업을 하나 처리하고 처리할 작업이 있었는지 반환한다."""
        now = datetime.now(UTC)
        delivery = await asyncio.to_thread(
            self.db.claim_delivery,
            now,
            self.settings.max_attempts,
            self.settings.timeout + 15,
        )
        if delivery is None:
            return False
        data = delivery.payload
        reason = None
        if delivery.kind == "cve" and data["state"] == "REJECTED":
            reason = "반려된 CVE"
        elif delivery.kind == "ctf" and not ctf_in_future(
            data["start_at"], data["finish_at"], utc_stamp()
        ):
            reason = "종료 또는 일정 미정"
        if reason:
            await self._finish(delivery, "skipped", error=reason)
            logger.info("전송 기록 {} 건너뜀 ({})", delivery.id, reason)
            return True

        try:
            channel = self.client.get_partial_messageable(delivery.channel_id)
            message = await asyncio.wait_for(
                channel.send(
                    embed=make_embed(delivery),
                    allowed_mentions=MENTIONS,
                    nonce=_nonce(delivery),
                ),
                timeout=self.settings.timeout,
            )
        except Exception as exc:
            await self._record_failure(delivery, exc)
        else:
            await self._finish(delivery, "sent", message_id=str(message.id))
            logger.info(
                "Discord 전송 완료 · 기록 {} · 채널 {} · 시도 {} · 메시지 {}",
                delivery.id,
                delivery.channel_id,
                delivery.attempt,
                message.id,
            )
        return True

    async def _finish(
        self, delivery: Delivery, status: str, **details
    ) -> None:
        if not await asyncio.to_thread(
            self.db.finish_delivery, delivery, status, **details
        ):
            logger.warning(
                "전송 기록 {}의 시도 {} 결과가 이미 바뀌었습니다.",
                delivery.id,
                delivery.attempt,
            )

    async def _record_failure(
        self, delivery: Delivery, exc: Exception
    ) -> None:
        error = _error_name(exc)
        if delivery.attempt >= self.settings.max_attempts:
            await self._finish(delivery, "failed", error=error)
            logger.error(
                "Discord 전송 최종 실패 · 기록 {} · 채널 {} · {}",
                delivery.id,
                delivery.channel_id,
                error,
            )
            return
        delay = min(self.settings.backoff * 2 ** (delivery.attempt - 1), 3600)
        if isinstance(exc, discord.RateLimited):
            delay = max(delay, exc.retry_after)
        retry_at = datetime.now(UTC) + timedelta(seconds=delay)
        await self._finish(delivery, "failed", error=error, retry_at=retry_at)
        logger.warning(
            "Discord 전송 실패 · 기록 {} · 시도 {}/{} · {} · {}에 재시도",
            delivery.id,
            delivery.attempt,
            self.settings.max_attempts,
            error,
            utc_stamp(retry_at),
        )

    async def notify_admin(self) -> None:
        """여러 최종 실패를 모아 별도의 채널에 간격을 두고 알린다."""
        if self.admin_channel is None:
            return
        alert = await asyncio.to_thread(
            self.db.claim_admin_alert,
            datetime.now(UTC),
            self.settings.admin_cooldown,
        )
        if alert is None:
            return
        examples = ", ".join(str(example) for example in alert.examples)
        content = (
            f"SecNews Bot Discord 전송 최종 실패 {alert.count}건. "
            f"로그와 `deliveries`를 확인하세요. 기록 예시 {examples}"
        )
        try:
            channel = self.client.get_partial_messageable(self.admin_channel)
            await asyncio.wait_for(
                channel.send(content, allowed_mentions=MENTIONS),
                timeout=self.settings.timeout,
            )
        except Exception as exc:
            logger.error(
                "Discord 관리자 알림 전송 실패 ({})", _error_name(exc)
            )
        else:
            logger.info(
                "Discord 관리자 알림 전송 완료 · 최종 실패 {}건", alert.count
            )
