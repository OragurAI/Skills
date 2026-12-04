"""YouTube channel connection, approval-bound uploads and resumable recovery."""

import datetime
import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from instagram.publisher import Publisher as InstagramPublisher, require
from instagram.store import fingerprint
from verified.policy import digest
from .client import GoogleError


def validate_metadata(metadata):
    require(
        isinstance(metadata, dict)
        and set(metadata) <= {"snippet", "status", "notifySubscribers"},
        "Use snippet/status metadata and notification choice",
    )
    result = json.loads(json.dumps(metadata))
    result.setdefault("notifySubscribers", False)
    require(
        isinstance(result["notifySubscribers"], bool),
        "Notification choice must be boolean",
    )
    snippet = result.setdefault("snippet", {})
    status = result.setdefault("status", {})
    require(
        set(snippet)
        <= {"title", "description", "categoryId", "tags", "defaultLanguage"},
        "Unsupported video metadata",
    )
    require(
        set(status)
        <= {
            "privacyStatus",
            "selfDeclaredMadeForKids",
            "containsSyntheticMedia",
            "license",
            "embeddable",
            "publicStatsViewable",
        },
        "Unsupported video status",
    )
    require(
        isinstance(snippet.get("title"), str) and 0 < len(snippet["title"]) <= 100,
        "Title must contain 1–100 characters",
    )
    require(
        "<" not in snippet["title"] and ">" not in snippet["title"],
        "Invalid title characters",
    )
    require(
        isinstance(snippet.get("description", ""), str)
        and len(snippet.get("description", "").encode()) <= 5000,
        "Description exceeds 5000 bytes",
    )
    require(
        str(snippet.get("categoryId", "")).isdigit(), "A valid categoryId is required"
    )
    status.setdefault("privacyStatus", "private")
    require(
        status["privacyStatus"] in ("private", "unlisted", "public"),
        "Explicit valid visibility required",
    )
    for key in (
        "selfDeclaredMadeForKids",
        "containsSyntheticMedia",
        "embeddable",
        "publicStatsViewable",
    ):
        if key in status:
            require(
                isinstance(status[key], bool), "Status declarations must be boolean"
            )
    if "tags" in snippet:
        require(
            isinstance(snippet["tags"], list)
            and all(isinstance(t, str) and t.strip() for t in snippet["tags"]),
            "Tags must be nonempty strings",
        )
        require(
            sum(len(t) + 2 for t in snippet["tags"]) <= 500,
            "Tags exceed conservative 500-character limit",
        )
    return result


def validate_media(path, ffprobe):
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
    )
    require(result.returncode == 0, "Video probe failed")
    metadata = json.loads(result.stdout)
    video = next((s for s in metadata["streams"] if s["codec_type"] == "video"), {})
    require(
        video
        and video.get("width", 0) > 0
        and video.get("height", 0) >= video["width"],
        "Shorts need square or vertical video",
    )
    require(
        0 < float(metadata["format"]["duration"]) <= 180,
        "Shorts must be at most 180 seconds",
    )
    require(
        video.get("codec_name") == "h264"
        and "mp4" in metadata["format"]["format_name"],
        "Use the existing MP4 H.264 export",
    )
    require(Path(path).stat().st_size <= 1_000_000_000, "Service upload limit is 1 GB")
    return metadata


class Publisher:
    def __init__(self, store, vault, client, config):
        self.store, self.vault, self.client, self.config = store, vault, client, config
        self.root = Path(config["data_dir"]) / "youtube"
        self.root.mkdir(parents=True, exist_ok=True)
        # Reuse the proven kernel lock, with provider/owner namespaces.
        self.locker = InstagramPublisher(
            store, vault, client, dict(config, data_dir=str(self.root))
        )

    def lock(self, owner, account):
        return self.locker.lock(owner, account)

    def key(self, owner, account):
        return json.dumps([owner, "youtube", account])

    def quota_day(self):
        return datetime.datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()

    def debit(self, kind, job=None):
        with self.lock(
            "project", self.config["project_id"]
        ), self.store.transaction() as db:
            limit = (
                self.config["upload_limit"]
                if kind == "upload"
                else self.config["read_limit"]
            )
            require(
                isinstance(limit, int) and limit > 0,
                "Configure verified Google project quotas",
            )
            cap = limit * 40 // 100
            used = db.execute(
                "SELECT COUNT(*) FROM yt_quota WHERE project=? AND day=? AND kind=?",
                (self.config["project_id"], self.quota_day(), kind),
            ).fetchone()[0]
            require(used < cap, "YouTube project 40% " + kind + " quota reached")
            db.execute(
                "INSERT INTO yt_quota(project,day,kind,job) VALUES (?,?,?,?)",
                (self.config["project_id"], self.quota_day(), kind, job),
            )

    def quota(self):
        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT kind,COUNT(*) AS count FROM yt_quota WHERE project=? AND day=? GROUP BY kind",
                (self.config["project_id"], self.quota_day()),
            ).fetchall()
        return dict(
            day=self.quota_day(),
            timezone="America/Los_Angeles",
            usage={r["kind"]: r["count"] for r in rows},
            upload_cap=self.config["upload_limit"] * 40 // 100,
            read_cap=self.config["read_limit"] * 40 // 100,
        )

    def get(self, token, resource, parameters):
        self.debit("read")
        return self.client.get(token, resource, parameters)

    def connect(self, owner, expected=None):
        state = secrets.token_urlsafe(32)
        url, verifier = self.client.authorization(self.config, state)
        with self.store.transaction() as db:
            db.execute("DELETE FROM yt_oauth WHERE expires<?", (time.time(),))
            db.execute(
                "INSERT INTO yt_oauth VALUES (?,?,?,?,?)",
                (
                    fingerprint(state),
                    owner,
                    expected,
                    self.vault.seal(self.key(owner, "oauth:" + state), verifier),
                    time.time() + 600,
                ),
            )
        return dict(authorization_url=url)

    def callback(self, state, code, denied=False):
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM yt_oauth WHERE state=?", (fingerprint(state),)
            ).fetchone()
            require(
                row and row["expires"] > time.time(),
                "Invalid or expired Google OAuth state",
            )
            db.execute("DELETE FROM yt_oauth WHERE state=?", (fingerprint(state),))
        require(not denied, "Google authorization cancelled")
        verifier = self.vault.open(
            self.key(row["owner"], "oauth:" + state), row["verifier"]
        )
        token = self.client.exchange(self.config, state, verifier, code)
        channels = self.get(
            token["access_token"], "channels", dict(part="id,snippet", mine="true")
        ).get("items", [])
        require(len(channels) == 1, "Reconnect and choose one intended YouTube channel")
        channel = channels[0]
        account = channel["id"]
        require(
            not row["expected"] or row["expected"] == account,
            "YouTube channel differs from requested account",
        )
        with self.lock(row["owner"], account), self.store.transaction() as db:
            active = db.execute(
                "SELECT id FROM yt_accounts WHERE owner=? AND active=1", (row["owner"],)
            ).fetchall()
            require(
                all(a["id"] == account for a in active),
                "Another YouTube channel is already active",
            )
            old = db.execute(
                "SELECT credential,active FROM yt_accounts WHERE owner=? AND id=?",
                (row["owner"], account),
            ).fetchone()
            if (
                not token.get("refresh_token")
                and old
                and old["credential"]
                and old["active"]
            ):
                token["refresh_token"] = self.vault.open(
                    self.key(row["owner"], account), old["credential"]
                ).get("refresh_token")
            require(
                token.get("refresh_token"),
                "Google offline access missing; reconnect with consent",
            )
            expires = time.time() + float(token["expires_in"])
            db.execute(
                "INSERT OR REPLACE INTO yt_accounts VALUES (?,?,?,?,?,1)",
                (
                    row["owner"],
                    account,
                    channel["snippet"]["title"],
                    self.vault.seal(self.key(row["owner"], account), token),
                    expires,
                ),
            )
        return dict(
            account_id=account, title=channel["snippet"]["title"], connected=True
        )

    def token(self, owner, account, force=False):
        row = self.store.account(owner, account)
        token = self.vault.open(self.key(owner, account), row["credential"])
        if force or row["expires"] < time.time() + 60:
            try:
                updated = self.client.refresh(self.config, token)
            except GoogleError as error:
                if error.status in (400, 401):
                    raise ValueError(
                        "Google authorization invalid; reconnect YouTube"
                    ) from None
                raise
            require(
                updated.get("access_token") and float(updated.get("expires_in", 0)) > 0,
                "Google refresh failed; reconnect",
            )
            token.update(updated)
            with self.store.transaction() as db:
                db.execute(
                    "UPDATE yt_accounts SET credential=?,expires=? WHERE owner=? AND id=?",
                    (
                        self.vault.seal(self.key(owner, account), token),
                        time.time() + float(updated["expires_in"]),
                        owner,
                        account,
                    ),
                )
        return token["access_token"]

    def accounts(self, owner):
        with self.store.transaction() as db:
            rows = db.execute(
                "SELECT id,title,active,expires FROM yt_accounts WHERE owner=?",
                (owner,),
            ).fetchall()
        return {"accounts": [dict(row) for row in rows]}

    def status(self, owner, account):
        with self.lock(owner, account):
            token = self.token(owner, account)
            channels = self.get(
                token, "channels", dict(part="id,snippet", mine="true")
            )["items"]
            require(
                len(channels) == 1 and channels[0]["id"] == account,
                "YouTube credential identity mismatch",
            )
            return dict(
                account_id=account,
                title=channels[0]["snippet"]["title"],
                quota=self.quota(),
            )

    def refresh(self, owner, account):
        with self.lock(owner, account):
            self.token(owner, account, force=True)
        return dict(account_id=account, refreshed=True)

    def disconnect(self, owner, account):
        with self.lock(owner, account):
            with self.store.transaction() as db:
                row = db.execute(
                    "SELECT * FROM yt_accounts WHERE owner=? AND id=?", (owner, account)
                ).fetchone()
                require(row is not None, "YouTube account unavailable")
                db.execute(
                    "UPDATE yt_accounts SET active=0 WHERE owner=? AND id=?",
                    (owner, account),
                )
            if not row["credential"]:
                return dict(
                    account_id=account, disconnected=True, revocation_pending=False
                )
            token = self.vault.open(self.key(owner, account), row["credential"])
            try:
                self.client.revoke(token["refresh_token"])
            except GoogleError:
                return dict(
                    account_id=account, disconnected=True, revocation_pending=True
                )
            with self.store.transaction() as db:
                db.execute(
                    "UPDATE yt_accounts SET credential=NULL WHERE owner=? AND id=?",
                    (owner, account),
                )
        return dict(account_id=account, disconnected=True, revocation_pending=False)

    def public(self, row):
        keys = (
            "id",
            "account",
            "clip",
            "media_hash",
            "review",
            "approval_hash",
            "state",
            "offset",
            "video_id",
            "url",
            "error",
        )
        return dict({k: row[k] for k in keys}, metadata=json.loads(row["metadata"]))

    def prepare(self, owner, account, clip, path, metadata, review):
        require(
            clip and review.strip(),
            "Stable clip ID and QA/human review reference required",
        )
        metadata = validate_metadata(metadata)
        self.status(owner, account)
        validate_media(path, self.config["ffprobe"])
        media_hash = digest(path)
        approval = fingerprint(
            [owner, "youtube", account, clip, media_hash, metadata, review]
        )
        with self.lock(owner, account), self.store.transaction() as db:
            prior = db.execute(
                "SELECT * FROM yt_jobs WHERE owner=? AND account=? AND (clip=? OR media_hash=?)",
                (owner, account, clip, media_hash),
            ).fetchone()
            if prior:
                require(
                    prior["approval_hash"] == approval,
                    "Clip already has another YouTube publication intent",
                )
                return self.public(dict(prior))
            job = secrets.token_hex(16)
            os.replace(path, self.root / (job + ".mp4"))
            db.execute(
                "INSERT INTO yt_jobs(id,owner,account,clip,media_hash,metadata,review,approval_hash,state) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    job,
                    owner,
                    account,
                    clip,
                    media_hash,
                    json.dumps(metadata),
                    review,
                    approval,
                    "prepared",
                ),
            )
        return self.public(self.store.job(owner, account, job))

    def update(self, job, state, **values):
        values["state"] = state
        with self.store.transaction() as db:
            db.execute(
                "UPDATE yt_jobs SET "
                + ",".join(k + "=?" for k in values)
                + " WHERE id=?",
                (*values.values(), job),
            )
            db.execute(
                "INSERT INTO yt_events(job,time,state) VALUES (?,?,?)",
                (job, time.time(), state),
            )

    def approve(self, owner, account, job, expected_hash, note):
        with self.lock(owner, account):
            row = self.store.job(owner, account, job)
            require(
                row["state"] == "prepared"
                and row["approval_hash"] == expected_hash
                and note.strip(),
                "Approval must match the exact YouTube publication",
            )
            self.update(job, "approved", approval_note=note)
        return self.public(self.store.job(owner, account, job))

    def reconcile_receipt(self, owner, account, job, media_id, note):
        require(note.strip(), "Human evidence matching the approved video is required")
        with self.lock(owner, account):
            row = self.store.job(owner, account, job)
            require(
                row["state"]
                in ("outcome_unknown", "session_expired", "initiating_upload"),
                "Job does not need manual receipt reconciliation",
            )
            result = self.get(
                self.token(owner, account),
                "videos",
                dict(part="snippet,status", id=media_id),
            ).get("items", [])
            metadata = json.loads(row["metadata"])
            require(
                len(result) == 1 and result[0]["snippet"]["channelId"] == account,
                "Receipt belongs to another channel",
            )
            require(
                result[0]["snippet"]["title"] == metadata["snippet"]["title"]
                and result[0]["status"]["privacyStatus"]
                == metadata["status"]["privacyStatus"],
                "Receipt metadata differs from approval",
            )
            self.update(job, "processing", video_id=media_id, error=None)
            with self.store.transaction() as db:
                db.execute(
                    "INSERT INTO yt_events(job,time,state) VALUES (?,?,?)",
                    (job, time.time(), "human_receipt: " + note),
                )
        return self.public(self.store.job(owner, account, job))

    def post(self, owner, account, job):
        with self.lock(owner, account):
            row = self.store.job(owner, account, job)
            if row["state"] == "completed":
                return self.public(row)
            require(row["approval_note"], "YouTube publication approval required")
            token = self.token(owner, account)
            path = self.root / (job + ".mp4")
            require(digest(path) == row["media_hash"], "Approved video changed")
            size = path.stat().st_size
            if not row["session"] and not row["video_id"]:
                require(
                    row["state"] == "approved",
                    "Uncertain initiation needs operator reconciliation",
                )
                self.debit("upload", job)
                self.update(job, "initiating_upload")
                try:
                    session = self.client.initiate(
                        token, json.loads(row["metadata"]), size
                    )
                    self.update(
                        job,
                        "uploading",
                        session=self.vault.seal(
                            self.key(owner, account) + ":" + job, session
                        ),
                    )
                except Exception:
                    self.update(
                        job,
                        "outcome_unknown",
                        error="Upload initiation requires reconciliation",
                    )
                    raise
                row = self.store.job(owner, account, job)
            if not row["video_id"]:
                session = self.vault.open(
                    self.key(owner, account) + ":" + job, row["session"]
                )
                try:
                    status, headers, result = self.client.probe(token, session, size)
                    if status == 308:
                        value = headers.get("Range", headers.get("range", ""))
                        match = re.fullmatch(r"bytes=0-(\d+)", value) if value else None
                        require(not value or match, "Invalid acknowledged upload range")
                        offset = int(match[1]) + 1 if match else 0
                        require(0 <= offset < size, "Invalid upload offset")
                        self.update(job, "uploading", offset=offset)
                        status, headers, result = self.client.upload(
                            token, session, path, offset
                        )
                    if status == 308:
                        return self.public(self.store.job(owner, account, job))
                    require(result.get("id"), "Upload acknowledgement missing video ID")
                    self.update(
                        job,
                        "processing",
                        video_id=result["id"],
                        offset=size,
                        error=None,
                    )
                except GoogleError as error:
                    if error.status == 404:
                        self.update(
                            job,
                            "session_expired",
                            error="Expired session needs receipt reconciliation before recreation",
                        )
                    else:
                        self.update(
                            job,
                            "uploading",
                            error="Resume the saved session after transport/provider failure",
                        )
                    raise
                row = self.store.job(owner, account, job)
            result = self.get(
                token,
                "videos",
                dict(part="snippet,status,processingDetails", id=row["video_id"]),
            ).get("items", [])
            require(len(result) == 1, "Uploaded video readback pending")
            video = result[0]
            require(
                video["snippet"]["channelId"] == account,
                "Uploaded video channel mismatch",
            )
            requested = json.loads(row["metadata"])
            require(
                video["status"]["privacyStatus"]
                == requested["status"]["privacyStatus"],
                "Video visibility differs from approval",
            )
            require(
                video["snippet"].get("title") == requested["snippet"]["title"],
                "Video title differs from approval",
            )
            require(
                video["snippet"].get("description", "")
                == requested["snippet"].get("description", ""),
                "Video description differs from approval",
            )
            processing = video.get("processingDetails", {}).get("processingStatus")
            if video["status"].get("uploadStatus") in (
                "failed",
                "rejected",
                "deleted",
            ) or processing in ("failed", "terminated"):
                self.update(
                    job, "failed", error="YouTube processing rejected the video"
                )
            elif (
                processing == "succeeded"
                or video["status"].get("uploadStatus") == "processed"
            ):
                self.update(
                    job,
                    "completed",
                    url="https://www.youtube.com/watch?v=" + row["video_id"],
                    error=None,
                )
                path.unlink(missing_ok=True)
            return self.public(self.store.job(owner, account, job))
