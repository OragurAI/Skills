"""Versioned additive storage for YouTube connections, uploads and quota debits."""

from instagram.store import Store as InstagramStore


class Store(InstagramStore):
    def __init__(self, path):
        super().__init__(path)
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS yt_accounts (
                    owner TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
                    credential BLOB, expires REAL NOT NULL, active INTEGER NOT NULL,
                    PRIMARY KEY(owner,id));
                CREATE TABLE IF NOT EXISTS yt_oauth (
                    state TEXT PRIMARY KEY, owner TEXT NOT NULL, expected TEXT,
                    verifier BLOB NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS yt_jobs (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, account TEXT NOT NULL,
                    clip TEXT NOT NULL, media_hash TEXT NOT NULL, metadata TEXT NOT NULL,
                    review TEXT NOT NULL, approval_hash TEXT NOT NULL, approval_note TEXT,
                    state TEXT NOT NULL, session BLOB, offset INTEGER NOT NULL DEFAULT 0,
                    video_id TEXT, url TEXT, error TEXT,
                    UNIQUE(owner,account,clip), UNIQUE(owner,account,media_hash));
                CREATE TABLE IF NOT EXISTS yt_events (
                    id INTEGER PRIMARY KEY, job TEXT NOT NULL, time REAL NOT NULL, state TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS yt_quota (
                    id INTEGER PRIMARY KEY, project TEXT NOT NULL, day TEXT NOT NULL,
                    kind TEXT NOT NULL, job TEXT);
                CREATE INDEX IF NOT EXISTS yt_quota_day ON yt_quota(project,day,kind);
                PRAGMA user_version=2;
            """)

    def account(self, owner, account):
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM yt_accounts WHERE owner=? AND id=?", (owner, account)
            ).fetchone()
        if row is None or not row["active"]:
            raise ValueError("YouTube account is disconnected; run connect")
        return dict(row)

    def job(self, owner, account, job):
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM yt_jobs WHERE owner=? AND account=? AND id=?",
                (owner, account, job),
            ).fetchone()
        if row is None:
            raise ValueError("YouTube job unavailable")
        return dict(row)
