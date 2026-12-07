"""CTFtime이 공개하는 개최 예정 대회 RSS를 읽는다."""

import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from loguru import logger

from collectors.feeds import FeedEndpoint, feed_batch
from collectors.models import Batch, CollectionError, CtfEvent, SourceState
from utils.http import HttpClient, HttpResponse
from utils.validators import normalized_time, text, utc_stamp, web_url

CTFTIME = "https://ctftime.org"
UPCOMING_RSS = CTFTIME + "/event/list/upcoming/rss/"


def _event_id(element: ElementTree.Element) -> int | None:
    # ctf_id는 대회 시리즈 ID다. 개별 회차 ID는 이벤트 링크에 들어 있다.
    for field in ("ctftime_url", "link", "guid"):
        if link := web_url(element.findtext(field), base=CTFTIME):
            parts = urlsplit(link)
            match = re.fullmatch(r"/event/([1-9][0-9]{0,18})/?", parts.path)
            if (
                parts.hostname == "ctftime.org"
                and match
                and int(match[1]) < 2**63
            ):
                return int(match[1])
    return None


def parse_events(response: HttpResponse) -> list[CtfEvent]:
    """CTFtime RSS 확장 필드를 읽고 예정 일정의 레코드를 만든다."""
    try:
        root = ElementTree.fromstring(response.body)
    except ElementTree.ParseError as exc:
        raise CollectionError(f"CTFtime RSS XML 파싱 실패 ({exc})") from exc
    channel = root.find("channel") if root.tag == "rss" else None
    if channel is None:
        raise CollectionError("CTFtime 응답에 RSS 채널이 없습니다.")

    collected_at = utc_stamp()
    events = []
    elements = channel.findall("item")
    for element in elements:
        event_id = _event_id(element)
        title = text(element.findtext("title"))
        if event_id is None or title is None:
            logger.warning("CTFtime 대회 건너뜀 (대회 ID 또는 이름 누락)")
            continue

        start = normalized_time(element.findtext("start_date"))
        finish = normalized_time(element.findtext("finish_date"))
        if start and finish and finish < start:
            logger.warning(
                "CTFtime 대회 {}의 종료 시각이 시작보다 이릅니다.", event_id
            )
            finish = None
        location = text(element.findtext("location"))
        onsite = (element.findtext("onsite") or "").strip().lower()
        if onsite == "false":
            location = "온라인"
        elif onsite == "true":
            location = f"오프라인 · {location}" if location else "오프라인"
        events.append(
            CtfEvent(
                event_id,
                title,
                text(element.findtext("format_text")),
                location,
                start,
                finish,
                web_url(element.findtext("url")),
                f"{CTFTIME}/event/{event_id}/",
                collected_at,
            )
        )
    if elements and not events:
        raise CollectionError("CTFtime 피드에 유효한 대회가 없습니다.")
    return sorted(events, key=lambda item: item.start_at or item.collected_at)


class CtfCollector:
    """CTFtime이 배포하는 예정 대회 데이터를 수집한다."""

    def __init__(self):
        self.feed = FeedEndpoint(UPCOMING_RSS, "CTFtime")

    def collect(self, http: HttpClient, state: SourceState) -> Batch:
        """대회 정보와 피드 캐시 검증자를 함께 반환한다."""
        return feed_batch(self.feed.fetch(http, state), state, parse_events)
