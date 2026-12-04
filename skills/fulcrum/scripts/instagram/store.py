"""Transactional publishing records and encrypted account credentials."""

import contextlib
import hashlib
import json
import sqlite3
from pathlib import Path


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                  owner TEXT NOT NULL, id TEXT NOT NULL, username TEXT NOT NULL,
                  credential BLOB, expires REAL, issued REAL, active INTEGER NOT NULL,
                  PRIMARY KEY(owner,id));
                CREATE TABLE IF NOT EXISTS oauth (
                  state TEXT PRIMARY KEY, owner TEXT NOT NULL, expected TEXT, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs (
                  id TEXT PRIMARY KEY, owner TEXT NOT NULL, account TEXT NOT NULL,
                  clip TEXT NOT NULL, media_hash TEXT NOT NULL, caption TEXT NOT NULL,
                  approval_hash TEXT NOT NULL, approval_note TEXT, review TEXT NOT NULL, state TEXT NOT NULL,
                  container TEXT, media_id TEXT, permalink TEXT, created REAL NOT NULL,
                  reserved REAL, published REAL, error TEXT,
                  UNIQUE(owner,account,clip), UNIQUE(owner,account,media_hash));
                CREATE TABLE IF NOT EXISTS events (
                  id INTEGER PRIMARY KEY, job TEXT NOT NULL, time REAL NOT NULL,
                  state TEXT NOT NULL);

            """)

    @contextlib.contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def account(self, owner, account):
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM accounts WHERE owner=? AND id=?", (owner, account)
            ).fetchone()
        if row is None or not row["active"]:
            raise ValueError("Account is disconnected or unavailable")
        return dict(row)

    def job(self, owner, account, job):
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM jobs WHERE owner=? AND account=? AND id=?",
                (owner, account, job),
            ).fetchone()
        if row is None:
            raise ValueError("Publication job is unavailable")
        return dict(row)


class Vault:
    def __init__(self, key):
        from cryptography.fernet import Fernet

        self.cipher = Fernet(key)

    def seal(self, account, token):
        return self.cipher.encrypt(
            json.dumps(dict(account=account, token=token)).encode()
        )

    def open(self, account, value):
        data = json.loads(self.cipher.decrypt(value))
        if data["account"] != account:
            raise ValueError("Credential account mismatch")
        return data["token"]
