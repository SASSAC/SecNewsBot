"""TOML 설정과 환경 변수를 읽고 시작 전에 검증한다."""

import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

from utils.validators import text, web_url

ROOT = Path(__file__).resolve().parent
Kind = Literal["news", "cve", "ctf"]


class ConfigError(ValueError):
    """운영자가 수정할 설정 문제가 있다."""


@dataclass(frozen=True, slots=True)
class Source:
    """하나의 수집 작업과 대응하는 Discord 채널."""

    key: str
    name: str
    kind: Kind
    channel_id: int
    interval_seconds: int
    url: str | None = None
    summary_chars: int = 280
    publication_timezone: timezone | None = None


@dataclass(frozen=True, slots=True)
class HttpSettings:
    """수집 HTTP 요청에 공통으로 적용할 타임아웃과 재시도."""

    connect_timeout: int = 5
    read_timeout: int = 15
    retries: int = 3
    backoff: int = 2
    max_inline_wait: int = 30


@dataclass(frozen=True, slots=True)
class DeliverySettings:
    """Discord 전송 시도와 관리자 알림 간격."""

    retries: int = 4
    backoff: int = 15
    timeout: int = 45
    admin_cooldown: int = 3600

    @property
    def max_attempts(self) -> int:
        """재시도 횟수에 최초 시도를 포함한다."""
        return 1 + self.retries


@dataclass(frozen=True, slots=True)
class Settings:
    """실행에 필요한 검증된 설정."""

    discord_token: str = field(repr=False)
    github_token: str | None = field(repr=False)
    admin_channel_id: int | None
    sources: tuple[Source, ...]
    db_path: Path
    log_directory: Path
    log_level: str
    log_retention_days: int
    http: HttpSettings
    delivery: DeliverySettings
    cve_max_deltas: int


def _integer(
    table: dict, key: str, default: int, minimum: int = 1, maximum: int = 86400
) -> int:
    value = table.get(key, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ConfigError(
            f"{key} 값은 {minimum}~{maximum} 사이 정수여야 합니다."
        )
    return value


def _section(data: dict, name: str) -> dict:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] 설정 섹션을 확인하세요.")
    return value


def _required_text(table: dict, key: str) -> str:
    value = text(table.get(key))
    if value is None:
        raise ConfigError(f"설정에 {key} 값이 필요합니다.")
    return value


def _channel(
    name: str, missing: list[str], *, required: bool = True
) -> int | None:
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
        raise ConfigError(
            "channel_env에는 대문자 환경 변수 이름을 지정하세요."
        )
    value = text(os.environ.get(name))
    if value is None:
        if required:
            missing.append(name)
        return None
    if not re.fullmatch(r"[0-9]{1,20}", value) or not 0 < int(value) < 2**64:
        raise ConfigError(f"{name} 값에는 Discord 채널 ID를 입력하세요.")
    return int(value)


def _enabled(table: dict) -> bool:
    value = table.get("enabled", True)
    if type(value) is not bool:
        raise ConfigError("enabled에는 true 또는 false를 지정하세요.")
    return value


def _sources(data: dict, missing: list[str]) -> tuple[Source, ...]:
    news = _section(data, "news")
    feeds = news.get("feeds", [])
    if not isinstance(feeds, list) or any(
        not isinstance(feed, dict) for feed in feeds
    ):
        raise ConfigError("뉴스 피드는 [[news.feeds]] 항목으로 지정하세요.")
    interval = _integer(news, "interval_minutes", 10)
    sources = []
    used_keys = {"cve", "ctf"}
    for feed in feeds:
        if not _enabled(feed):
            continue
        key = _required_text(feed, "id")
        if key in used_keys or not re.fullmatch(r"[a-z0-9_][a-z0-9_-]*", key):
            raise ConfigError(
                f"뉴스 피드 ID {key!r}는 고유한 소문자 ID여야 합니다."
            )
        used_keys.add(key)
        name = _required_text(feed, "name")
        url = web_url(feed.get("url"))
        if url is None:
            raise ConfigError(f"{key}에 유효한 HTTP(S) 피드 URL을 지정하세요.")
        channel_id = _channel(_required_text(feed, "channel_env"), missing)
        minutes = _integer(feed, "interval_minutes", interval)
        summary_chars = _integer(feed, "summary_chars", 280, 0, 1024)
        publication_timezone = None
        if "publication_utc_offset_minutes" in feed:
            offset = _integer(
                feed, "publication_utc_offset_minutes", 0, -1439, 1439
            )
            publication_timezone = timezone(timedelta(minutes=offset))
        if channel_id is not None:
            sources.append(
                Source(
                    key,
                    name,
                    "news",
                    channel_id,
                    minutes * 60,
                    url,
                    summary_chars,
                    publication_timezone,
                )
            )

    for kind, name, default in (("cve", "CVE", 5), ("ctf", "CTFtime", 60)):
        section = _section(data, kind)
        if _enabled(section):
            channel_env = section.get(
                "channel_env", f"DISCORD_{kind.upper()}_CHANNEL_ID"
            )
            env_name = _required_text(
                {"channel_env": channel_env}, "channel_env"
            )
            channel_id = _channel(env_name, missing)
            interval = _integer(section, "interval_minutes", default)
            if channel_id is not None:
                sources.append(
                    Source(kind, name, kind, channel_id, interval * 60)
                )
    return tuple(sources)


def load_settings(
    path: Path | None = None, *, env_file: Path | None = None
) -> Settings:
    """환경 변수를 우선 적용하고 누락된 필수 항목의 이름을 모아 보고한다."""
    try:
        load_dotenv(
            env_file or ROOT / ".env", override=False, encoding="utf-8-sig"
        )
    except (OSError, UnicodeError) as exc:
        raise ConfigError(
            ".env 파일에 접근할 수 있는지와 UTF-8 인코딩을 확인하세요."
        ) from exc
    path = path or Path(
        os.environ.get("SECNEWS_CONFIG") or ROOT / "config.toml"
    )
    try:
        with path.open("rb") as config_file:
            data = tomllib.load(config_file)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path} 설정을 읽을 수 없습니다. {exc}") from exc

    token = text(os.environ.get("DISCORD_BOT_TOKEN"))
    missing = [] if token else ["DISCORD_BOT_TOKEN"]
    sources = _sources(data, missing)
    admin_channel = _channel(
        "DISCORD_ADMIN_CHANNEL_ID", missing, required=False
    )
    if missing:
        raise ConfigError(
            f"필수 환경 변수 누락 ({', '.join(dict.fromkeys(missing))})"
        )
    if not sources:
        raise ConfigError("활성화된 수집 대상이 없습니다.")
    channels = {source.channel_id for source in sources}
    if len(channels) != len(sources) or admin_channel in channels:
        raise ConfigError(
            "수집 대상과 관리자 알림에 서로 다른 채널 ID를 지정하세요."
        )

    storage = _section(data, "storage")
    http = _section(data, "http")
    delivery = _section(data, "delivery")
    log_level = text(storage.get("log_level", "INFO"))
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigError("storage.log_level 값을 확인하세요.")
    db = _required_text(
        {"database": storage.get("database", "data/secnews.db")}, "database"
    )
    directory = _required_text(
        {"log_directory": storage.get("log_directory", "logs")},
        "log_directory",
    )
    return Settings(
        discord_token=token,
        github_token=text(os.environ.get("GITHUB_TOKEN")),
        admin_channel_id=admin_channel,
        sources=sources,
        db_path=path.resolve().parent / db,
        log_directory=path.resolve().parent / directory,
        log_level=log_level,
        log_retention_days=_integer(storage, "log_retention_days", 7),
        http=HttpSettings(
            connect_timeout=_integer(
                http, "connect_timeout_seconds", 5, 1, 60
            ),
            read_timeout=_integer(http, "read_timeout_seconds", 15, 1, 120),
            retries=_integer(http, "retries", 3, 0, 3),
            backoff=_integer(http, "backoff_seconds", 2, 1, 300),
            max_inline_wait=_integer(
                http, "max_inline_wait_seconds", 30, 0, 120
            ),
        ),
        delivery=DeliverySettings(
            retries=_integer(delivery, "retries", 4, 0, 10),
            backoff=_integer(delivery, "backoff_seconds", 15, 1, 3600),
            timeout=_integer(delivery, "send_timeout_seconds", 45, 1, 300),
            admin_cooldown=_integer(delivery, "admin_cooldown_minutes", 60)
            * 60,
        ),
        cve_max_deltas=_integer(
            _section(data, "cve"), "max_deltas_per_poll", 32, 1, 100
        ),
    )
