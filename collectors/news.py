"""RSS와 Atom에서 기사 제목, URL, 발행 시각과 요약을 수집한다."""

from datetime import UTC, datetime
from html.parser import HTMLParser

import feedparser
from loguru import logger

from collectors.feeds import FeedEndpoint, feed_batch
from collectors.models import Batch, CollectionError, NewsItem, SourceState
from config import Source
from utils.http import HttpClient, HttpResponse
from utils.validators import parse_time, text, utc_stamp, web_url


class _ArticleText(HTMLParser):
    """피드의 HTML 조각을 Discord에 넣을 평문으로 바꾼다."""

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        elif tag in {"br", "div", "p", "li", "tr"} and not self.hidden:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1
        elif tag in {"div", "p", "li", "tr"} and not self.hidden:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _plain(value: object) -> str | None:
    content = text(value)
    if not content:
        return None
    parser = _ArticleText()
    parser.feed(content)
    parser.close()
    return " ".join("".join(parser.parts).split()) or None


def parse_news(response: HttpResponse, source: Source) -> list[NewsItem]:
    """제공된 RSS/Atom 항목을 모두 순회하고 필수 필드를 검증한다."""
    headers = {
        "content-location": response.url,
        "content-type": response.headers.get(
            "Content-Type", "application/xml"
        ),
    }
    feed = feedparser.parse(response.body, response_headers=headers)
    if feed.bozo:
        logger.warning(
            "{} 피드 파싱 경고 ({})",
            source.name,
            type(feed.get("bozo_exception")).__name__,
        )
    if not feed.version or (feed.bozo and not feed.entries):
        raise CollectionError(
            f"{source.name}에서 읽을 수 있는 RSS 또는 Atom이 없습니다."
        )

    collected_at = utc_stamp()
    items = []
    for entry in feed.entries:
        title = _plain(entry.get("title"))
        link = None
        for value in (entry.get("feedburner_origlink"), entry.get("link")):
            if link := web_url(value, base=response.url):
                break
        if not title or not link:
            logger.warning(
                "{} 피드 항목 건너뜀 (제목 또는 기사 URL 누락)", source.name
            )
            continue

        published = None
        if source.publication_timezone is not None:
            # 일부 피드는 현지 발행 시각에서 시간대 표기를 생략한다.
            moment = parse_time(
                entry.get("published"),
                default_timezone=source.publication_timezone,
            )
            if moment is not None:
                published = utc_stamp(moment)
        if published is None and (stamp := entry.get("published_parsed")):
            try:
                published = utc_stamp(datetime(*stamp[:6], tzinfo=UTC))
            except (ValueError, TypeError, OverflowError):
                logger.debug(
                    "{} 기사 발행 시각을 해석하지 못했습니다.", source.name
                )
        summary = (
            _plain(entry.get("summary")) if source.summary_chars else None
        )
        if summary and len(summary) > source.summary_chars:
            summary = summary[: source.summary_chars - 1].rstrip() + "…"
        items.append(NewsItem(title, link, summary, published, collected_at))

    if feed.entries and not items:
        raise CollectionError(f"{source.name} 피드에 유효한 기사가 없습니다.")
    return sorted(
        items, key=lambda item: item.published_at or item.collected_at
    )


class NewsCollector:
    """설정에 등록된 뉴스 피드 하나를 수집한다."""

    def __init__(self, source: Source):
        self.source = source
        if source.url is None:
            raise ValueError("뉴스 수집 대상에는 피드 주소가 필요합니다.")
        self.feed = FeedEndpoint(source.url, source.name)

    def collect(self, http: HttpClient, state: SourceState) -> Batch:
        """피드 내용과 캐시 검증자를 함께 반환한다."""
        response = self.feed.fetch(http, state)
        return feed_batch(
            response, state, lambda result: parse_news(result, self.source)
        )
