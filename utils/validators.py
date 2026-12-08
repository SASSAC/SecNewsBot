"""외부 URL과 시간을 검증하고 공통 형식으로 변환한다."""

from datetime import UTC, datetime, tzinfo
from urllib.parse import urljoin, urlsplit


def text(value: object) -> str | None:
    """공백만 있는 값이나 문자열이 아닌 값을 비워 둔다."""
    return (value.strip() or None) if isinstance(value, str) else None


def web_url(value: object, *, base: str | None = None) -> str | None:
    """HTTPS 또는 HTTP 링크를 확인하고 원래 경로와 쿼리를 보존한다."""
    url = text(value)
    if not url or any(c.isspace() or c in '<>\\"' or ord(c) < 32 for c in url):
        return None
    try:
        if base is not None:
            url = urljoin(base, url)
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and parts.hostname:
            if parts.username is None and parts.password is None:
                # 잘못된 포트 표기는 urlsplit 시점에 검증되지 않는다.
                _ = parts.port
                return url
    except ValueError:
        return None
    return None


def parse_time(
    value: object, *, default_timezone: tzinfo = UTC
) -> datetime | None:
    """ISO 8601 시각을 UTC로 변환하고 잘못된 값은 비워 둔다."""
    stamp = text(value)
    if not stamp:
        return None
    try:
        moment = datetime.fromisoformat(stamp)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=default_timezone)
        return moment.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def utc_stamp(moment: datetime | None = None) -> str:
    """정렬할 수 있도록 UTC 시각을 고정 길이 ISO 8601로 직렬화한다."""
    return (
        (moment or datetime.now(UTC))
        .astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def normalized_time(value: object) -> str | None:
    """외부 ISO 시각을 SQLite에 저장하는 UTC 형식으로 변환한다."""
    moment = parse_time(value)
    return utc_stamp(moment) if moment is not None else None
