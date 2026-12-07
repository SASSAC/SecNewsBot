"""콘솔과 날짜별 파일에 토큰을 가린 로그를 기록한다."""

import sys
from pathlib import Path

from loguru import logger


def configure_logging(
    directory: Path,
    level: str,
    retention_days: int,
    secrets: tuple[str | None, ...],
) -> None:
    """프로세스 로그의 출력 위치, 회전 시각과 보관 기간을 설정한다."""
    directory.mkdir(parents=True, exist_ok=True)
    tokens = tuple(
        sorted({secret for secret in secrets if secret}, key=len, reverse=True)
    )

    def redact(record: dict) -> bool:
        for token in tokens:
            record["message"] = record["message"].replace(token, "[REDACTED]")
        return True

    logger.remove()
    options = {
        "level": level,
        "filter": redact,
        "backtrace": False,
        "diagnose": False,
        "format": "{time:YYYY-MM-DD HH:mm:ss Z} | {level:<8} | {message}",
    }
    logger.add(sys.stderr, **options)
    logger.add(
        directory / "secnews_{time:YYYY-MM-DD}.log",
        encoding="utf-8",
        rotation="00:00",
        retention=f"{retention_days} days",
        **options,
    )
