"""타임아웃, 재시도, 요청 간격을 적용하는 동기 HTTP 클라이언트."""

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from threading import Event
from typing import Mapping
from urllib.parse import urlsplit

import requests
from loguru import logger

from collectors.models import CollectionError
from config import HttpSettings

BOT_NAME = "SecNewsBot"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class CollectionStopped(Exception):
    """정상 종료를 위해 진행 중인 수집을 중단한다."""


class HttpError(CollectionError):
    """요청 실패와 출처에 다시 접속할 수 있는 간격."""

    def __init__(self, message: str, *, retry_after: float = 0):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """연결을 반환한 뒤에도 읽을 수 있는 HTTP 응답."""

    status: int
    url: str
    headers: Mapping[str, str]
    body: bytes

    def json(self):
        """JSON을 해석하고 실패 원인을 안전하게 전달한다."""
        try:
            return json.loads(self.body)
        except (ValueError, RecursionError) as exc:
            raise CollectionError("JSON 응답을 해석할 수 없습니다.") from exc


def _server_delay(headers: Mapping[str, str]) -> float:
    retry_after = headers.get("Retry-After", "")
    if (
        retry_after.isascii()
        and retry_after.isdecimal()
        and len(retry_after) < 12
    ):
        return float(retry_after)
    if retry_after:
        try:
            date = parsedate_to_datetime(retry_after)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            return max(0.0, (date - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            logger.debug("서버의 Retry-After 헤더 형식을 해석하지 못했습니다.")
    return 0.0


class HttpClient:
    """수집 대상별 세션에 연결을 재사용하고 종료 요청에 응답한다."""

    def __init__(self, settings: HttpSettings, stop: Event):
        self.settings = settings
        self.stop = stop
        self.session = requests.Session()
        self.session.headers["User-Agent"] = f"{BOT_NAME}/1.0"
        self._last_request: dict[str, float] = {}

    def close(self) -> None:
        """세션의 네트워크 자원을 닫는다."""
        self.session.close()

    def _wait(self, seconds: float) -> None:
        if self.stop.wait(max(0, seconds)):
            raise CollectionStopped

    def get(
        self,
        url: str,
        *,
        label: str,
        headers: dict | None = None,
        params: dict | None = None,
        accept: tuple[int, ...] = (),
        minimum_gap: float = 0,
        redirects: bool = True,
    ) -> HttpResponse:
        """읽기 요청을 재시도하고 응답 크기를 제한한다."""
        origin = urlsplit(url).netloc
        for index in range(self.settings.retries + 1):
            since = time.monotonic() - self._last_request.get(
                origin, float("-inf")
            )
            self._wait(minimum_gap - since)
            self._last_request[origin] = time.monotonic()
            delay = 0.0
            try:
                with self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    stream=True,
                    allow_redirects=redirects,
                    timeout=(
                        self.settings.connect_timeout,
                        self.settings.read_timeout,
                    ),
                ) as response:
                    status = response.status_code
                    if status == 200 or status in accept:
                        body = self._read(response)
                        return HttpResponse(
                            status, response.url, response.headers, body
                        )
                    delay = _server_delay(response.headers)
                    rate_limited = status == 429
                    if status in {403, 429} and origin == "api.github.com":
                        github_limited, github_delay = self._github_limit(
                            response
                        )
                        rate_limited = rate_limited or github_limited
                        delay = max(delay, github_delay)
                    retryable = rate_limited or status in {
                        408,
                        500,
                        502,
                        503,
                        504,
                    }
                    reason = f"HTTP {status}"
            except requests.RequestException as exc:
                reason = type(exc).__name__
                retryable = isinstance(
                    exc,
                    (
                        requests.ConnectionError,
                        requests.Timeout,
                        requests.exceptions.ChunkedEncodingError,
                        requests.exceptions.ContentDecodingError,
                    ),
                )

            delay = max(delay, minimum_gap, self.settings.backoff * 2**index)
            if (
                not retryable
                or index == self.settings.retries
                or delay > self.settings.max_inline_wait
            ):
                raise HttpError(
                    f"{label} 요청 실패 ({reason}, 시도 {index + 1}회)",
                    retry_after=delay if retryable else 0,
                )
            logger.warning(
                "{} 요청 실패 ({}) · {:.1f}초 후 재시도 {}/{}",
                label,
                reason,
                delay,
                index + 1,
                self.settings.retries,
            )
            self._wait(delay)
        raise AssertionError("HTTP 시도 횟수는 1 이상이어야 합니다.")

    def _read(self, response: requests.Response) -> bytes:
        body = bytearray()
        for chunk in response.iter_content(65536):
            if self.stop.is_set():
                raise CollectionStopped
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES:
                raise CollectionError("HTTP 응답이 8 MiB 한도를 초과했습니다.")
        return bytes(body)

    @staticmethod
    def _github_limit(response: requests.Response) -> tuple[bool, float]:
        if response.headers.get("X-RateLimit-Remaining") == "0":
            try:
                reset = int(response.headers.get("X-RateLimit-Reset", ""))
                return True, max(1, reset - time.time() + 1)
            except ValueError:
                return True, 60
        if response.headers.get("Retry-After"):
            return True, _server_delay(response.headers) or 60
        if response.status_code == 429:
            return True, 60
        body = next(response.iter_content(4096), b"").lower()
        return (True, 60) if b"rate limit" in body else (False, 0)
