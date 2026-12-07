"""공식 cvelistV5의 증분 커밋에서 공개 CVE 메타데이터를 수집한다."""

import re
from collections import deque

from loguru import logger

from collectors.models import Batch, CollectionError, CveRecord, SourceState
from utils.http import HttpClient
from utils.validators import normalized_time, text, utc_stamp

REPO = "CVEProject/cvelistV5"
COMMITS_URL = f"https://api.github.com/repos/{REPO}/commits"
RAW_URL = f"https://raw.githubusercontent.com/{REPO}"
DELTA_PATH = "cves/delta.json"
CVE_ID = re.compile(r"CVE-([0-9]{4})-([0-9]{4,})")
SHA = re.compile(r"[0-9a-f]{40}")
CVSS_VERSIONS = ("cvssV4_0", "cvssV3_1", "cvssV3_0", "cvssV2_0")
SEVERITIES = {"NONE", "LOW", "MEDIUM", "HIGH", "CRITICAL"}


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _objects(value: object) -> list[dict]:
    return (
        [item for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )


def _description(entries: object) -> str | None:
    preferred = None
    for entry in _objects(entries):
        if description := text(entry.get("value")):
            lang = text(entry.get("lang")) or ""
            if lang.lower().split("-")[0] == "en":
                return description
            preferred = preferred or description
    return preferred


def _products(containers: list[dict]) -> str | None:
    products = {}
    for container in containers:
        for item in _objects(container.get("affected")):
            product = text(item.get("product")) or text(
                item.get("packageName")
            )
            if product and product.lower() != "n/a":
                vendor = text(item.get("vendor"))
                name = (
                    f"{vendor} {product}"
                    if vendor and vendor.lower() != "n/a"
                    else product
                )
                products[name] = None
    return "\n".join(products) or None


def _cvss(containers: list[dict]) -> tuple[float | None, str | None]:
    # CNA가 게시한 점수를 우선 사용하고, 없으면 ADP에서 찾는다.
    for container in containers:
        metrics = _objects(container.get("metrics"))
        for version in CVSS_VERSIONS:
            for metric in metrics:
                values = _mapping(metric.get(version))
                score = values.get("baseScore")
                if type(score) in {int, float} and 0 <= score <= 10:
                    severity = (text(values.get("baseSeverity")) or "").upper()
                    return float(score), (
                        severity if severity in SEVERITIES else None
                    )
    return None, None


def parse_cve(
    payload: object, collected_at: str, *, is_new: bool
) -> CveRecord | None:
    """CVE JSON 5 레코드를 정규화하고 선택 필드의 누락을 허용한다."""
    root = _mapping(payload)
    metadata = _mapping(root.get("cveMetadata"))
    cve_id = text(metadata.get("cveId"))
    state = text(metadata.get("state"))
    if (
        not cve_id
        or not CVE_ID.fullmatch(cve_id)
        or state not in {"PUBLISHED", "REJECTED"}
    ):
        return None

    containers = _mapping(root.get("containers"))
    cna = _mapping(containers.get("cna"))
    relevant = [cna, *_objects(containers.get("adp"))]
    descriptions = "rejectedReasons" if state == "REJECTED" else "descriptions"
    description = next(
        (
            value
            for item in relevant
            if (value := _description(item.get(descriptions)))
        ),
        None,
    )
    score, severity = _cvss(relevant)
    return CveRecord(
        cve_id=cve_id,
        title=text(cna.get("title")),
        description=description,
        affected_products=_products(relevant),
        cvss_score=score,
        severity=severity,
        link=f"https://www.cve.org/CVERecord?id={cve_id}",
        published_at=normalized_time(metadata.get("datePublished")),
        updated_at=normalized_time(metadata.get("dateUpdated")),
        collected_at=collected_at,
        state=state,
        is_new=is_new,
    )


class CveCollector:
    """delta.json 커밋을 추적하고 변경된 레코드만 스냅샷에서 가져온다."""

    def __init__(self, token: str | None, max_deltas: int):
        self.max_deltas = max_deltas
        self._headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            self._headers["Authorization"] = f"Bearer {token}"

    @staticmethod
    def _shas(payload: object) -> list[str]:
        if not isinstance(payload, list):
            raise CollectionError("GitHub 커밋 목록 형식이 올바르지 않습니다.")
        shas = []
        for item in payload:
            sha = text(_mapping(item).get("sha"))
            if not sha or not SHA.fullmatch(sha):
                raise CollectionError(
                    "GitHub 커밋 목록에 유효한 SHA가 없습니다."
                )
            shas.append(sha)
        return shas

    def _revisions(
        self, http: HttpClient, head: str, cursor: str
    ) -> list[str]:
        # 최신 SHA를 고정해 수집 중 새 커밋이 들어와도 페이지 순서를 유지한다.
        recent = deque(maxlen=self.max_deltas)
        page = 1
        while True:
            response = http.get(
                COMMITS_URL,
                label="CVE 증분 커밋 목록",
                headers=self._headers,
                params={
                    "path": DELTA_PATH,
                    "sha": head,
                    "per_page": 100,
                    "page": page,
                },
                redirects=False,
            )
            shas = self._shas(response.json())
            for sha in shas:
                if sha == cursor:
                    return list(reversed(recent))
                recent.append(sha)
            if len(shas) < 100:
                raise CollectionError(
                    "GitHub 이력에서 CVE 체크포인트를 찾지 못했습니다."
                )
            page += 1

    @staticmethod
    def _delta(
        http: HttpClient, revision: str, changes: dict[str, bool]
    ) -> None:
        response = http.get(
            f"{RAW_URL}/{revision}/{DELTA_PATH}", label="CVE 증분 데이터"
        )
        data = _mapping(response.json())
        for field in ("new", "updated"):
            entries = data.get(field)
            if not isinstance(entries, list):
                raise CollectionError(
                    f"CVE delta.json에 {field} 목록이 없습니다."
                )
            for entry in entries:
                cve_id = text(_mapping(entry).get("cveId"))
                if cve_id and CVE_ID.fullmatch(cve_id):
                    changes[cve_id] = field == "new" or changes.get(
                        cve_id, False
                    )
                else:
                    logger.warning("CVE 증분 항목 건너뜀 (유효한 CVE ID 누락)")
        if errors := data.get("error"):
            if isinstance(errors, list):
                logger.warning(
                    "CVE 공식 증분에 원본 오류 {}건이 보고되었습니다.",
                    len(errors),
                )

    def collect(self, http: HttpClient, state: SourceState) -> Batch:
        """최신 증분으로 초기화하고 이후 변경을 순서대로 수집한다."""
        if state.initialized and not state.cursor:
            raise CollectionError(
                "초기화된 CVE 출처에 저장된 체크포인트가 없습니다."
            )
        headers = dict(self._headers)
        if state.cursor and state.etag:
            headers["If-None-Match"] = state.etag
        response = http.get(
            COMMITS_URL,
            label="CVE 최신 커밋",
            headers=headers,
            params={"path": DELTA_PATH, "sha": "main", "per_page": 1},
            accept=(304,),
            redirects=False,
        )
        etag = response.headers.get("ETag")
        if response.status == 304:
            if not state.cursor:
                raise CollectionError(
                    "체크포인트가 없는 CVE 요청에 HTTP 304가 반환되었습니다."
                )
            return Batch([], cursor=state.cursor, etag=etag or state.etag)
        shas = self._shas(response.json())
        if len(shas) != 1:
            raise CollectionError(
                "GitHub에서 CVE 최신 커밋을 확인할 수 없습니다."
            )
        head = shas[0]
        if head == state.cursor:
            return Batch([], cursor=head, etag=etag)
        revisions = (
            self._revisions(http, head, state.cursor)
            if state.cursor
            else [head]
        )
        if not revisions:
            raise CollectionError("처리할 CVE 증분 커밋을 찾을 수 없습니다.")

        changes: dict[str, bool] = {}
        for revision in revisions:
            self._delta(http, revision, changes)

        # 묶음 내 중복 변경은 마지막 스냅샷에서 한 번만 읽는다.
        snapshot = revisions[-1]
        collected_at = utc_stamp()
        items = []
        for cve_id, is_new in changes.items():
            year, number = cve_id.split("-")[1:]
            path = f"cves/{year}/{number[:-3]}xxx/{cve_id}.json"
            url = f"{RAW_URL}/{snapshot}/{path}"
            record = parse_cve(
                http.get(url, label=cve_id).json(), collected_at, is_new=is_new
            )
            if record is None or record.cve_id != cve_id:
                logger.warning(
                    "{} 레코드 건너뜀 (CVE ID 또는 상태 불일치)", cve_id
                )
                continue
            items.append(record)
        if not state.initialized and changes and not items:
            raise CollectionError("최초 CVE 증분에 유효한 레코드가 없습니다.")
        return Batch(
            items, cursor=snapshot, etag=etag if snapshot == head else None
        )
