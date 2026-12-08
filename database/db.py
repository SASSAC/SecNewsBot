"""수집 결과와 Discord 전송 상태를 트랜잭션으로 관리한다."""

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger

from collectors.models import (
    Batch,
    CtfEvent,
    CveRecord,
    NewsItem,
    SourceState,
    ctf_in_future,
)
from config import Source
from utils.validators import utc_stamp

SCHEMA = Path(__file__).with_name("schema.sql")
INITIAL_COLLECTION_SKIP = "최초 수집"
PAYLOAD_SQL = {
    "news": """SELECT n.*, s.name AS source_name FROM news AS n
               JOIN sources AS s ON s.id = n.source WHERE n.id = ?""",
    "cve": "SELECT * FROM cves WHERE id = ?",
    "ctf": "SELECT * FROM ctfs WHERE id = ?",
}


@dataclass(frozen=True, slots=True)
class StoreResult:
    """수집 주기의 DB 저장 결과."""

    total: int
    new: int
    queued: int
    skipped: int

    @property
    def duplicates(self) -> int:
        """이미 존재하던 항목 수이며 갱신한 CVE/CTF를 포함한다."""
        return self.total - self.new


@dataclass(frozen=True, slots=True)
class Delivery:
    """Discord로 보낼 레코드와 현재 전송 시도 번호."""

    id: int
    kind: str
    channel_id: int
    attempt: int
    payload: dict


@dataclass(frozen=True, slots=True)
class AdminAlert:
    """한 번에 보고할 최종 실패 건수와 예시 기록 ID."""

    count: int
    examples: tuple[int, ...]


class Database:
    """공유 SQLite 파일에 작업별 연결을 열고 사용 후 닫는다."""

    def __init__(self, path: Path):
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    @contextmanager
    def _transaction(self):
        # 쓰기 잠금을 먼저 획득해 같은 기록을 동시에 선점하지 않게 한다.
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def initialize(self) -> None:
        """WAL과 스키마를 준비하고 기존 DB를 보존한다."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in {0, 1}:
                raise sqlite3.DatabaseError(
                    f"지원하지 않는 DB 스키마 버전 {version}"
                )
            if (
                conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
                != "wal"
            ):
                raise sqlite3.DatabaseError(
                    "SQLite WAL 모드를 설정하지 못했습니다."
                )
            if version == 0:
                conn.executescript(SCHEMA.read_text(encoding="utf-8"))

    def start_attempt(self, source: Source) -> SourceState:
        """수집 시각을 기록하고 해당 출처의 이전 체크포인트를 돌려준다."""
        with self._transaction() as conn:
            attempted_at = utc_stamp()
            result = conn.execute(
                """INSERT INTO sources(id, name, type, last_attempt_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET name = excluded.name,
                       last_attempt_at = excluded.last_attempt_at
                   WHERE sources.type = excluded.type""",
                (source.key, source.name, source.kind, attempted_at),
            )
            if not result.rowcount:
                raise sqlite3.IntegrityError(
                    f"수집 대상 ID 유형 충돌 ({source.key})"
                )
            row = conn.execute(
                "SELECT initialized, cursor, etag, last_modified "
                "FROM sources WHERE id = ?",
                (source.key,),
            ).fetchone()
            return SourceState(
                bool(row["initialized"]),
                attempted_at,
                row["cursor"],
                row["etag"],
                row["last_modified"],
            )

    def fail_attempt(self, source: Source, state: SourceState) -> None:
        """현재 수집 시도의 실패 횟수를 증가시킨다."""
        with self._transaction() as conn:
            conn.execute(
                """UPDATE sources
                   SET consecutive_failures = consecutive_failures + 1
                   WHERE id = ? AND last_attempt_at = ?""",
                (source.key, state.attempted_at),
            )

    def store_batch(
        self, source: Source, state: SourceState, batch: Batch
    ) -> StoreResult | None:
        """레코드, 전송 상태, 초기화 상태와 체크포인트를 한 번에 저장한다."""
        new = queued = skipped = 0
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT last_attempt_at FROM sources WHERE id = ?",
                (source.key,),
            ).fetchone()
            if row is None or row["last_attempt_at"] != state.attempted_at:
                return None

            now = utc_stamp()
            for item in batch.items:
                data_id, reason = self._store_item(conn, source, item, now)
                if data_id is None:
                    if isinstance(item, CtfEvent) and reason is None:
                        queued += self._queue_initial_ctf(
                            conn, item.event_id, source.channel_id, now
                        )
                    continue
                if not state.initialized and source.kind != "ctf":
                    reason = INITIAL_COLLECTION_SKIP
                new += 1
                skipped += int(reason is not None)
                queued += int(reason is None)
                conn.execute(
                    """INSERT INTO deliveries(
                           data_type, data_id, channel_id, status,
                           next_attempt_at, error
                       ) VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(data_type, data_id, channel_id)
                       DO NOTHING""",
                    (
                        source.kind,
                        data_id,
                        str(source.channel_id),
                        "skipped" if reason else "pending",
                        None if reason else now,
                        reason,
                    ),
                )
            conn.execute(
                """UPDATE sources SET initialized = 1, last_success_at = ?,
                       consecutive_failures = 0,
                       cursor = ?, etag = ?, last_modified = ?
                   WHERE id = ?""",
                (
                    now,
                    batch.cursor,
                    batch.etag,
                    batch.last_modified,
                    source.key,
                ),
            )
        return StoreResult(len(batch.items), new, queued, skipped)

    @staticmethod
    def _queue_initial_ctf(
        conn: sqlite3.Connection, event_id: int, channel_id: int, now: str
    ) -> int:
        """첫 수집 때 생략했던 대회를 다시 확인하면 전송 대기열로 옮긴다."""
        return conn.execute(
            """UPDATE deliveries SET status = 'pending', next_attempt_at = ?,
                   error = NULL
               WHERE data_type = 'ctf' AND channel_id = ?
                 AND status = 'skipped' AND error = ?
                 AND data_id = (SELECT id FROM ctfs WHERE event_id = ?)""",
            (now, str(channel_id), INITIAL_COLLECTION_SKIP, event_id),
        ).rowcount

    @staticmethod
    def _store_item(conn, source, item, now) -> tuple[int | None, str | None]:
        if source.kind == "news" and isinstance(item, NewsItem):
            result = conn.execute(
                """INSERT INTO news(
                       title, link, source, summary, published_at, collected_at
                   )
                   VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(link) DO NOTHING""",
                (
                    item.title,
                    item.link,
                    source.key,
                    item.summary,
                    item.published_at,
                    item.collected_at,
                ),
            )
            if result.rowcount:
                return result.lastrowid, None
            if source.publication_timezone is not None and item.published_at:
                # 피드에 다시 나온 기사의 발행 시각을 현재 설정으로 갱신한다.
                conn.execute(
                    """UPDATE news SET published_at = ?
                       WHERE link = ? AND source = ?
                         AND published_at IS NOT ?""",
                    (
                        item.published_at,
                        item.link,
                        source.key,
                        item.published_at,
                    ),
                )
            return None, None
        if source.kind == "cve" and isinstance(item, CveRecord):
            return Database._store_cve(conn, item)
        if source.kind == "ctf" and isinstance(item, CtfEvent):
            data_id = Database._store_ctf(conn, item)
            reason = (
                None
                if ctf_in_future(item.start_at, item.finish_at, now)
                else "종료 또는 일정 미정"
            )
            return data_id, reason
        raise sqlite3.IntegrityError(
            "레코드 유형이 수집 대상과 일치하지 않습니다."
        )

    @staticmethod
    def _store_cve(
        conn: sqlite3.Connection, item: CveRecord
    ) -> tuple[int | None, str | None]:
        values = (
            item.title,
            item.description,
            item.affected_products,
            item.cvss_score,
            item.severity,
            item.link,
            item.published_at,
            item.updated_at,
            item.state,
        )
        result = conn.execute(
            """INSERT INTO cves(
                   title, description, affected_products, cvss_score, severity,
                   link, published_at, updated_at, state, cve_id, collected_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(cve_id) DO NOTHING""",
            (*values, item.cve_id, item.collected_at),
        )
        if not result.rowcount:
            conn.execute(
                """UPDATE cves SET title = ?, description = ?,
                       affected_products = ?, cvss_score = ?, severity = ?,
                       link = ?, published_at = ?, updated_at = ?, state = ?
                   WHERE cve_id = ?""",
                (*values, item.cve_id),
            )
            return None, None
        if item.state == "REJECTED":
            return result.lastrowid, "반려된 CVE"
        return result.lastrowid, (None if item.is_new else "기존 CVE 갱신")

    @staticmethod
    def _store_ctf(conn: sqlite3.Connection, item: CtfEvent) -> int | None:
        values = (
            item.title,
            item.event_format,
            item.location,
            item.start_at,
            item.finish_at,
            item.link,
            item.ctftime_link,
        )
        result = conn.execute(
            """INSERT INTO ctfs(
                   title, event_format, location, start_at, finish_at, link,
                   ctftime_link, event_id, collected_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(event_id) DO NOTHING""",
            (*values, item.event_id, item.collected_at),
        )
        if result.rowcount:
            return result.lastrowid
        conn.execute(
            """UPDATE ctfs SET title = ?, event_format = ?, location = ?,
                   start_at = ?, finish_at = ?, link = ?, ctftime_link = ?
               WHERE event_id = ?""",
            (*values, item.event_id),
        )
        return None

    def claim_delivery(
        self, now: datetime, attempts: int, lease_seconds: int
    ) -> Delivery | None:
        """한 전송 작업을 일정 시간 예약하고 시도 번호를 증가시킨다."""
        stamp = utc_stamp(now)
        with self._transaction() as conn:
            exhausted = conn.execute(
                """UPDATE deliveries
                   SET status = 'failed', next_attempt_at = NULL,
                       error = COALESCE(error, '마지막 전송 시도 결과 미확인')
                   WHERE status IN ('pending', 'failed')
                     AND next_attempt_at <= ? AND attempts >= ?""",
                (stamp, attempts),
            ).rowcount
            if exhausted:
                logger.error(
                    "전송 대기열에서 최대 시도에 도달한 {}건을 종료", exhausted
                )
            row = conn.execute(
                """SELECT id, data_type, data_id, channel_id, attempts
                   FROM deliveries
                   WHERE status IN ('pending', 'failed')
                     AND next_attempt_at <= ?
                   ORDER BY next_attempt_at, id LIMIT 1""",
                (stamp,),
            ).fetchone()
            if row is None:
                return None
            lease_end = utc_stamp(now + timedelta(seconds=lease_seconds))
            conn.execute(
                """UPDATE deliveries SET status = 'pending',
                       attempts = attempts + 1, last_attempt_at = ?,
                       next_attempt_at = ? WHERE id = ?""",
                (stamp, lease_end, row["id"]),
            )
            data = conn.execute(
                PAYLOAD_SQL[row["data_type"]], (row["data_id"],)
            ).fetchone()
            if data is None:
                raise sqlite3.IntegrityError(
                    f"전송 기록 {row['id']}의 원본 데이터 누락"
                )
            return Delivery(
                row["id"],
                row["data_type"],
                int(row["channel_id"]),
                row["attempts"] + 1,
                dict(data),
            )

    def finish_delivery(
        self,
        delivery: Delivery,
        status: str,
        *,
        error: str | None = None,
        message_id: str | None = None,
        retry_at: datetime | None = None,
    ) -> bool:
        """예약한 시도 번호와 일치할 때 전송 결과를 기록한다."""
        with self._transaction() as conn:
            result = conn.execute(
                """UPDATE deliveries SET status = ?, error = ?, message_id = ?,
                       sent_at = ?, next_attempt_at = ?
                   WHERE id = ? AND attempts = ? AND status = 'pending'""",
                (
                    status,
                    error,
                    message_id,
                    utc_stamp() if status == "sent" else None,
                    utc_stamp(retry_at) if retry_at is not None else None,
                    delivery.id,
                    delivery.attempt,
                ),
            )
        return result.rowcount == 1

    def claim_admin_alert(
        self, now: datetime, cooldown: int
    ) -> AdminAlert | None:
        """재시작 후에도 유지되는 간격으로 최종 실패 알림을 묶어 예약한다."""
        cutoff = utc_stamp(now - timedelta(seconds=cooldown))
        with self._transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM deliveries WHERE admin_alert_attempted_at > ? "
                "LIMIT 1",
                (cutoff,),
            ).fetchone():
                return None
            examples = conn.execute(
                """SELECT id FROM deliveries
                   WHERE status = 'failed' AND next_attempt_at IS NULL
                     AND admin_alert_attempted_at IS NULL
                   ORDER BY id LIMIT 5"""
            ).fetchall()
            if not examples:
                return None
            count = conn.execute(
                """UPDATE deliveries SET admin_alert_attempted_at = ?
                   WHERE status = 'failed' AND next_attempt_at IS NULL
                     AND admin_alert_attempted_at IS NULL""",
                (utc_stamp(now),),
            ).rowcount
            return AdminAlert(count, tuple(row["id"] for row in examples))
