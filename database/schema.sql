BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('news', 'cve', 'ctf')),
    initialized INTEGER NOT NULL DEFAULT 0 CHECK (initialized IN (0, 1)),
    last_success_at TEXT,
    last_attempt_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    cursor TEXT,
    etag TEXT,
    last_modified TEXT
);

CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    link TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL REFERENCES sources(id),
    summary TEXT,
    published_at TEXT,
    collected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS news_source_published ON news(source, published_at);

CREATE TABLE IF NOT EXISTS cves (
    id INTEGER PRIMARY KEY,
    cve_id TEXT NOT NULL UNIQUE,
    title TEXT,
    description TEXT,
    affected_products TEXT,
    cvss_score REAL CHECK (cvss_score BETWEEN 0 AND 10),
    severity TEXT,
    link TEXT NOT NULL,
    published_at TEXT,
    updated_at TEXT,
    collected_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('PUBLISHED', 'REJECTED'))
);

CREATE TABLE IF NOT EXISTS ctfs (
    id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL UNIQUE CHECK (event_id > 0),
    title TEXT NOT NULL,
    event_format TEXT,
    location TEXT,
    start_at TEXT,
    finish_at TEXT,
    link TEXT,
    ctftime_link TEXT NOT NULL,
    collected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY,
    data_type TEXT NOT NULL CHECK (data_type IN ('news', 'cve', 'ctf')),
    data_id INTEGER NOT NULL,
    channel_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'sent', 'failed', 'skipped')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_attempt_at TEXT,
    next_attempt_at TEXT,
    sent_at TEXT,
    message_id TEXT,
    error TEXT,
    admin_alert_attempted_at TEXT,
    -- 하나의 data_id가 data_type에 맞는 테이블을 참조하도록 보장한다.
    news_id INTEGER GENERATED ALWAYS AS (
        CASE WHEN data_type = 'news' THEN data_id END
    ) VIRTUAL REFERENCES news(id),
    cve_row_id INTEGER GENERATED ALWAYS AS (
        CASE WHEN data_type = 'cve' THEN data_id END
    ) VIRTUAL REFERENCES cves(id),
    ctf_row_id INTEGER GENERATED ALWAYS AS (
        CASE WHEN data_type = 'ctf' THEN data_id END
    ) VIRTUAL REFERENCES ctfs(id),
    UNIQUE (data_type, data_id, channel_id),
    CHECK (status <> 'sent' OR (sent_at IS NOT NULL AND message_id IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS deliveries_due ON deliveries(next_attempt_at, id)
WHERE next_attempt_at IS NOT NULL AND status IN ('pending', 'failed');

CREATE INDEX IF NOT EXISTS deliveries_unreported ON deliveries(id)
WHERE status = 'failed' AND next_attempt_at IS NULL AND admin_alert_attempted_at IS NULL;

CREATE INDEX IF NOT EXISTS deliveries_last_alert ON deliveries(admin_alert_attempted_at)
WHERE admin_alert_attempted_at IS NOT NULL;

PRAGMA user_version = 1;
COMMIT;
