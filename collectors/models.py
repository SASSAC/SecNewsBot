"""수집기에서 검증한 레코드와 수집 위치."""

from dataclasses import dataclass


class CollectionError(RuntimeError):
    """수집 주기를 실패로 기록하고 다음 주기에 재시도한다."""


@dataclass(frozen=True, slots=True)
class NewsItem:
    """RSS 또는 Atom의 기사 메타데이터."""

    title: str
    link: str
    summary: str | None
    published_at: str | None
    collected_at: str


@dataclass(frozen=True, slots=True)
class CveRecord:
    """CVE List V5의 공개 또는 반려 레코드."""

    cve_id: str
    title: str | None
    description: str | None
    affected_products: str | None
    cvss_score: float | None
    severity: str | None
    link: str
    published_at: str | None
    updated_at: str | None
    collected_at: str
    state: str
    is_new: bool


@dataclass(frozen=True, slots=True)
class CtfEvent:
    """CTFtime의 대회 일정과 링크."""

    event_id: int
    title: str
    event_format: str | None
    location: str | None
    start_at: str | None
    finish_at: str | None
    link: str | None
    ctftime_link: str
    collected_at: str


@dataclass(frozen=True, slots=True)
class SourceState:
    """수집 시점의 초기화 여부와 영속 체크포인트."""

    initialized: bool
    attempted_at: str
    cursor: str | None = None
    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True, slots=True)
class Batch:
    """성공적으로 수집한 항목과 함께 커밋할 체크포인트."""

    items: list[NewsItem | CveRecord | CtfEvent]
    cursor: str | None = None
    etag: str | None = None
    last_modified: str | None = None


def ctf_in_future(start: str | None, finish: str | None, now: str) -> bool:
    """종료 시각이 없으면 아직 시작 전인 대회만 알림 대상으로 삼는다."""
    known_time = finish or start
    return known_time is not None and known_time > now
