"""HTTP 타임아웃, 백오프, 요청 제한과 실패 로그를 검증한다."""

import unittest
from threading import Event
from unittest.mock import MagicMock, Mock, patch

import requests
from loguru import logger
from requests.structures import CaseInsensitiveDict

from config import HttpSettings
from utils.http import CollectionStopped, HttpClient, HttpError


def _response(status, headers=None, data=b""):
    result = MagicMock(spec=requests.Response)
    result.status_code = status
    result.url = "https://example.test/feed"
    result.headers = CaseInsensitiveDict(headers or {})
    result.iter_content.return_value = iter([data])
    result.__enter__.return_value = result
    return result


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.stop = Mock(spec=Event)
        self.stop.wait.return_value = False
        self.stop.is_set.return_value = False
        self.http = HttpClient(HttpSettings(), self.stop)
        self.http.session.close()
        self.http.session = Mock()

    def test_timeout_has_three_retries_and_backoff_logs(self):
        self.http.session.get.side_effect = requests.ConnectTimeout(
            "sensitive URL"
        )
        messages = []
        sink = logger.add(
            lambda record: messages.append(record.record["message"])
        )
        try:
            with self.assertRaisesRegex(HttpError, "시도 4회") as caught:
                self.http.get("https://example.test/feed", label="테스트 피드")
        finally:
            logger.remove(sink)
        self.assertNotIn("sensitive URL", str(caught.exception))
        self.assertEqual(self.http.session.get.call_count, 4)
        self.assertEqual(
            self.http.session.get.call_args.kwargs["timeout"], (5, 15)
        )
        delays = [
            call.args[0]
            for call in self.stop.wait.call_args_list
            if call.args[0] > 0
        ]
        self.assertEqual(delays, [2, 4, 8])
        self.assertEqual(sum("재시도" in line for line in messages), 3)

    def test_retry_after_and_recovery(self):
        self.http.session.get.side_effect = [
            _response(429, {"Retry-After": "10"}),
            _response(200, data=b"ok"),
        ]
        result = self.http.get(
            "https://example.test/feed", label="테스트 피드"
        )
        self.assertEqual(result.body, b"ok")
        self.stop.wait.assert_any_call(10)

    def test_github_primary_limit_defers_to_reset(self):
        for status in (403, 429):
            self.http.session.get.reset_mock()
            self.http.session.get.return_value = _response(
                status,
                {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "700"},
            )
            with (
                self.subTest(status=status),
                patch("utils.http.time.time", return_value=100),
            ):
                with self.assertRaises(HttpError) as caught:
                    self.http.get(
                        "https://api.github.com/example", label="GitHub"
                    )
                self.assertEqual(self.http.session.get.call_count, 1)
                self.assertEqual(caught.exception.retry_after, 601)

    def test_github_secondary_limit_without_retry_after_defers_one_minute(
        self,
    ):
        self.http.session.get.return_value = _response(
            403, data=b"secondary rate limit"
        )
        with self.assertRaises(HttpError) as caught:
            self.http.get("https://api.github.com/example", label="GitHub")
        self.assertEqual(caught.exception.retry_after, 60)

    def test_permanent_http_error_and_stop(self):
        self.http.session.get.return_value = _response(404)
        with self.assertRaisesRegex(HttpError, "HTTP 404"):
            self.http.get("https://example.test/feed", label="테스트 피드")
        self.assertEqual(self.http.session.get.call_count, 1)
        self.stop.wait.return_value = True
        with self.assertRaises(CollectionStopped):
            self.http.get("https://example.test/feed", label="테스트 피드")
        self.assertEqual(self.http.session.get.call_count, 1)
