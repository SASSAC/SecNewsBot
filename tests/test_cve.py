"""정상 및 불완전 CVE와 체크포인트 기반 증분 수집을 검증한다."""

import json
import unittest
from unittest.mock import Mock

from collectors.cve import (
    COMMITS_URL,
    DELTA_PATH,
    RAW_URL,
    CveCollector,
    parse_cve,
)
from collectors.models import CollectionError, SourceState
from tests.support import FIXTURES, json_response, response
from utils.http import HttpError
from utils.validators import utc_stamp

OLD = "a" * 40
MID = "b" * 40
NEW = "c" * 40
SAMPLE = "CVE-2099-0001"
OTHER = "CVE-2099-0002"


class CveTests(unittest.TestCase):
    def test_record_and_adp_cvss(self):
        payload = json.loads((FIXTURES / "cve.json").read_bytes())
        record = parse_cve(payload, utc_stamp(), is_new=True)
        self.assertEqual(record.cve_id, SAMPLE)
        self.assertEqual(
            record.description, "Sample description for a test record."
        )
        self.assertEqual(record.affected_products, "Example Widget")
        self.assertEqual((record.cvss_score, record.severity), (7.2, "HIGH"))
        self.assertEqual(record.updated_at, "2026-12-03T13:30:00.000000Z")
        self.assertEqual(
            record.link, f"https://www.cve.org/CVERecord?id={SAMPLE}"
        )

    def test_partial_invalid_and_rejected(self):
        stamp = utc_stamp()
        partial = {
            "cveMetadata": {"cveId": SAMPLE, "state": "PUBLISHED"},
            "containers": {
                "adp": [None, {"metrics": [{"cvssV4_0": {"baseScore": None}}]}]
            },
        }
        record = parse_cve(partial, stamp, is_new=False)
        self.assertIsNone(record.cvss_score)
        self.assertIsNone(record.severity)
        self.assertIsNone(record.published_at)
        self.assertIsNone(record.affected_products)
        partial["cveMetadata"]["state"] = "REJECTED"
        self.assertEqual(
            parse_cve(partial, stamp, is_new=True).state, "REJECTED"
        )
        self.assertIsNone(parse_cve({"cveMetadata": []}, stamp, is_new=True))

    def test_first_poll_uses_latest_delta_only_and_conditional_304(self):
        http = Mock()
        http.get.side_effect = [
            json_response(COMMITS_URL, [{"sha": NEW}], ETag='"head"'),
            json_response("delta", {"new": [], "updated": []}),
            response(COMMITS_URL, b"", status=304),
        ]
        collector = CveCollector(None, 10)
        initial = collector.collect(http, SourceState(False, "attempt"))
        self.assertEqual(initial.cursor, NEW)
        self.assertEqual(
            http.get.call_args.args[0], f"{RAW_URL}/{NEW}/{DELTA_PATH}"
        )
        current = collector.collect(
            http, SourceState(True, "attempt", NEW, initial.etag)
        )
        self.assertEqual(current.items, [])
        self.assertEqual(
            http.get.call_args.kwargs["headers"]["If-None-Match"], '"head"'
        )

    def test_replay_updates_once_from_last_revision_and_scope_token(self):
        http = Mock()
        http.get.side_effect = [
            json_response(COMMITS_URL, [{"sha": NEW}], ETag='"head"'),
            json_response(
                COMMITS_URL, [{"sha": NEW}, {"sha": MID}, {"sha": OLD}]
            ),
            json_response("mid", {"new": [{"cveId": SAMPLE}], "updated": []}),
            json_response(
                "new",
                {"new": [], "updated": [{"cveId": SAMPLE}, {"cveId": OTHER}]},
            ),
            json_response(
                "record",
                {"cveMetadata": {"cveId": SAMPLE, "state": "PUBLISHED"}},
            ),
            json_response(
                "record",
                {"cveMetadata": {"cveId": OTHER, "state": "REJECTED"}},
            ),
        ]
        result = CveCollector("test-token", 10).collect(
            http, SourceState(True, "attempt", OLD)
        )
        self.assertEqual(result.cursor, NEW)
        self.assertEqual(
            [(r.cve_id, r.is_new) for r in result.items],
            [(SAMPLE, True), (OTHER, False)],
        )
        self.assertEqual(
            http.get.call_args_list[1].kwargs["params"]["sha"], NEW
        )
        self.assertEqual(
            http.get.call_args_list[0].kwargs["headers"]["Authorization"],
            "Bearer test-token",
        )
        for call in http.get.call_args_list[2:]:
            self.assertNotIn("headers", call.kwargs)
        self.assertIn(
            f"/{NEW}/cves/2099/0xxx/{SAMPLE}.json",
            http.get.call_args_list[4].args[0],
        )

    def test_backlog_processes_oldest_page_first_and_does_not_cache_newer_head(
        self,
    ):
        http = Mock()
        first_page = [
            {"sha": NEW},
            *[{"sha": f"{num:040x}"} for num in range(99)],
        ]
        http.get.side_effect = [
            json_response(COMMITS_URL, [{"sha": NEW}], ETag='"head"'),
            json_response(COMMITS_URL, first_page),
            json_response(COMMITS_URL, [{"sha": MID}, {"sha": OLD}]),
            json_response("delta", {"new": [], "updated": []}),
        ]
        batch = CveCollector(None, 1).collect(
            http, SourceState(True, "attempt", OLD)
        )
        self.assertEqual(batch.cursor, MID)
        self.assertIsNone(batch.etag)
        self.assertEqual(
            http.get.call_args_list[2].kwargs["params"]["page"], 2
        )

    def test_missing_cursor_and_unavailable_delta_fail(self):
        cursor = SourceState(True, "attempt", OLD)
        head = json_response(COMMITS_URL, [{"sha": NEW}])
        collector = CveCollector(None, 10)
        http = Mock()
        http.get.side_effect = [head, head]
        with self.assertRaisesRegex(CollectionError, "체크포인트"):
            collector.collect(http, cursor)
        http.get.side_effect = [
            head,
            json_response("list", [{"sha": NEW}, {"sha": OLD}]),
            HttpError("증분 읽기 실패"),
        ]
        with self.assertRaises(HttpError):
            collector.collect(http, cursor)
