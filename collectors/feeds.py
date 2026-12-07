"""공식 피드에 조건부 요청을 보내고 robots.txt 지시를 적용한다."""

import time
from urllib.parse import urlsplit

from loguru import logger
from protego import Protego

from collectors.models import Batch, CollectionError, SourceState
from utils.http import BOT_NAME, HttpClient, HttpResponse
from utils.validators import web_url

REDIRECTS = (301, 302, 303, 307, 308)


class FeedEndpoint:
    """공개 RSS/Atom 주소와 호스트별 robots.txt 캐시."""

    def __init__(self, url: str, name: str):
        self.url = url
        self.name = name
        self._robots: dict[str, tuple[float, Protego, float]] = {}

    def fetch(self, http: HttpClient, state: SourceState) -> HttpResponse:
        """게시자가 명시한 리디렉션의 대상에도 robots.txt를 적용한다."""
        url = self.url
        for _ in range(6):
            delay = self._crawl_delay(http, url)
            headers = {}
            if state.initialized and state.cursor == url:
                if state.etag:
                    headers["If-None-Match"] = state.etag
                if state.last_modified:
                    headers["If-Modified-Since"] = state.last_modified
            response = http.get(
                url,
                label=self.name,
                headers=headers,
                minimum_gap=delay,
                accept=(304, *REDIRECTS),
                redirects=False,
            )
            if response.status not in REDIRECTS:
                return response
            redirect = response.headers.get("Location")
            new_url = web_url(redirect, base=url)
            if new_url is None:
                raise CollectionError(
                    f"{self.name} 피드 리디렉션 주소가 잘못되었습니다."
                )
            url = new_url
        raise CollectionError(f"{self.name} 피드 리디렉션 횟수 초과")

    def _crawl_delay(self, http: HttpClient, url: str) -> float:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        expires, rules, gap = self._robots.get(origin, (0, None, 0))
        if rules is None or time.monotonic() >= expires:
            robots_url = origin + "/robots.txt"
            response = http.get(
                robots_url,
                label=f"{self.name} robots.txt",
                minimum_gap=gap,
                accept=(401, 403, 404, 410),
            )
            if response.status == 200:
                content = response.body.decode("utf-8-sig", errors="replace")
                if content.lstrip().startswith("<"):
                    logger.debug(
                        "{} robots.txt 응답에 로봇 지시가 없습니다.", self.name
                    )
                    content = ""
            else:
                logger.debug(
                    "{} robots.txt 미제공 (HTTP {})",
                    self.name,
                    response.status,
                )
                content = ""
            rules = Protego.parse(content)
            gap = rules.crawl_delay(BOT_NAME) or 0
            rate = rules.request_rate(BOT_NAME)
            if rate is not None and rate.requests > 0:
                gap = max(gap, rate.seconds / rate.requests)
            self._robots[origin] = (time.monotonic() + 86400, rules, gap)
        if not rules.can_fetch(url, BOT_NAME):
            raise CollectionError(
                f"{self.name} 피드를 robots.txt 지시에 따라 건너뜁니다."
            )
        return gap


def feed_batch(response: HttpResponse, state: SourceState, parse) -> Batch:
    """304 응답과 정상 피드의 HTTP 캐시 정보를 수집 결과로 담는다."""
    if response.status == 304:
        if not state.initialized or response.url != state.cursor:
            raise CollectionError(
                "기존 수집 결과가 없는 주소에서 HTTP 304가 반환되었습니다."
            )
        return Batch(
            [],
            state.cursor,
            response.headers.get("ETag") or state.etag,
            response.headers.get("Last-Modified") or state.last_modified,
        )
    return Batch(
        parse(response),
        response.url,
        response.headers.get("ETag"),
        response.headers.get("Last-Modified"),
    )
