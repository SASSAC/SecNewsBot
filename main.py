"""SecNews Bot 진입점."""

import asyncio
import signal
import sqlite3
import sys

import discord
from loguru import logger

from bot.client import SecNewsClient
from config import ConfigError, Settings, load_settings
from database.db import Database
from utils.logger import configure_logging


async def run_bot(settings: Settings, db: Database) -> None:
    """Discord 클라이언트를 시작하고 SIGINT/SIGTERM에서 자원을 정리한다."""
    client = SecNewsClient(settings, db)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    def request_stop(_signum, _frame):
        loop.call_soon_threadsafe(stop.set)

    handlers = {
        sig: signal.signal(sig, request_stop)
        for sig in (signal.SIGINT, signal.SIGTERM)
    }
    connection = asyncio.create_task(client.start(settings.discord_token))
    shutdown = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait(
            (connection, shutdown), return_when=asyncio.FIRST_COMPLETED
        )
        if connection in done:
            await connection
    finally:
        try:
            await client.stop_workers()
        finally:
            connection.cancel()
            shutdown.cancel()
            await asyncio.gather(connection, shutdown, return_exceptions=True)
            try:
                await client.close()
            finally:
                for sig, handler in handlers.items():
                    signal.signal(sig, handler)


def main() -> int:
    """설정과 SQLite를 준비하고 실행 결과를 종료 코드로 반환한다."""
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"설정 오류 ({exc})", file=sys.stderr)
        return 2

    try:
        configure_logging(
            settings.log_directory,
            settings.log_level,
            settings.log_retention_days,
            (settings.discord_token, settings.github_token),
        )
    except (OSError, ValueError) as exc:
        print(f"로그 초기화 오류 ({exc})", file=sys.stderr)
        return 1

    db = Database(settings.db_path)
    logger.info("SecNews Bot 시작")
    try:
        db.initialize()
        logger.info("SQLite 초기화 완료 · {}", settings.db_path)
        asyncio.run(run_bot(settings, db))
        return 0
    except (sqlite3.Error, OSError) as exc:
        logger.critical("시작 또는 실행 오류 ({})", exc)
        return 1
    except discord.LoginFailure:
        logger.critical("Discord 인증 실패. DISCORD_BOT_TOKEN을 확인하세요.")
        return 1
    except Exception as exc:
        logger.critical("프로그램 실행 오류 ({})", type(exc).__name__)
        return 1
    finally:
        logger.info("SecNews Bot 종료")
        logger.complete()


if __name__ == "__main__":
    sys.exit(main())
