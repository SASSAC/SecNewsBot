"""테스트에 필요한 임시 DB와 네트워크 응답을 만든다."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from collectors.models import Batch, NewsItem
from config import Source
from database.db import Database
from utils.http import HttpResponse
from utils.validators import utc_stamp

FIXTURES = Path(__file__).with_name("fixtures")
NEWS = Source(
    "test_news", "Test News", "news", 4101, 1800, "https://news.example/feed/"
)
CVE = Source("cve", "CVE", "cve", 4102, 300)
CTF = Source("ctf", "CTFtime", "ctf", 4103, 3600)


def response(
    url: str, body: bytes, status: int = 200, **headers
) -> HttpResponse:
    return HttpResponse(status, url, headers, body)


def json_response(url: str, value: object, **headers) -> HttpResponse:
    return response(url, json.dumps(value).encode(), **headers)


def article(path: str, *, title: str = "Sample news") -> NewsItem:
    stamp = utc_stamp()
    return NewsItem(
        title, f"https://news.example/{path}", "요약", stamp, stamp
    )


def setup_database(test: unittest.TestCase) -> Database:
    directory = tempfile.TemporaryDirectory(prefix="secnews-test-")
    test.addCleanup(directory.cleanup)
    db = Database(Path(directory.name) / "test.db")
    db.initialize()
    return db


def store(db: Database, source: Source, *items, cursor: str | None = None):
    return db.store_batch(
        source, db.start_attempt(source), Batch(list(items), cursor)
    )


def rows(db: Database, sql: str, params=()) -> list[tuple]:
    with closing(sqlite3.connect(db.path)) as conn, conn:
        return conn.execute(sql, params).fetchall()
