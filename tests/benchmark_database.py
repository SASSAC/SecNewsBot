"""임시 SQLite에 기사를 생성하고 고유 URL 충돌 처리 시간을 잰다."""

import random
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from time import perf_counter

from database.db import Database
from tests.support import NEWS
from utils.validators import utc_stamp

INSERT = """INSERT INTO news(title, link, source, collected_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(link) DO NOTHING"""
LOOKUPS = 10_000
SIZES = (10_000, 100_000, 1_000_000)


def main() -> None:
    """단계별 데이터 크기에서 중복 삽입과 인덱스 실행 계획을 확인한다."""
    stamp = utc_stamp()

    def values(index):
        return (
            "Synthetic article",
            f"https://news.example/benchmark/{index}",
            NEWS.key,
            stamp,
        )

    with tempfile.TemporaryDirectory(prefix="secnews-benchmark-") as directory:
        db = Database(Path(directory) / "benchmark.db")
        db.initialize()
        db.start_attempt(NEWS)
        with closing(sqlite3.connect(db.path)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            initial = 0
            randomizer = random.Random(0)
            print(
                f"SQLite {sqlite3.sqlite_version} · {LOOKUPS:,} "
                "duplicate insert attempts per stage"
            )
            for size in SIZES:
                start = perf_counter()
                with conn:
                    loaded = conn.executemany(
                        INSERT, (values(i) for i in range(initial, size))
                    ).rowcount
                load_seconds = perf_counter() - start
                assert loaded == size - initial
                initial = size
                candidates = [
                    values(randomizer.randrange(size)) for _ in range(LOOKUPS)
                ]
                start = perf_counter()
                with conn:
                    inserts = conn.executemany(INSERT, candidates).rowcount
                duration = perf_counter() - start
                assert inserts == 0
                plan = conn.execute(
                    "EXPLAIN QUERY PLAN SELECT id FROM news WHERE link = ?",
                    (candidates[0][1],),
                ).fetchone()[-1]
                assert "USING COVERING INDEX" in plan, plan
                print(
                    f"{size:>9,} rows | load {load_seconds:.3f} s"
                    f" | duplicates {duration:.3f} s"
                    f" | {duration / LOOKUPS * 1_000_000:.2f} us/attempt"
                    f" | {plan}"
                )
            assert (
                conn.execute("SELECT COUNT(*) FROM news").fetchone()[0]
                == SIZES[-1]
            )


if __name__ == "__main__":
    main()
