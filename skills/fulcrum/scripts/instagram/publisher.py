"""Account-scoped OAuth, approved immediate jobs and publication recovery."""

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import time
import urllib.parse
from pathlib import Path

from .store import fingerprint
from verified.policy import digest

SCOPES = {"instagram_business_basic", "instagram_business_content_publish"}
TERMINAL = {"published", "published_needs_receipt"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def capacity(config, usage, local_published, pending):
    total, duration = config.get("quota_total"), config.get("quota_duration")
    require(
        isinstance(total, int) and not isinstance(total, bool) and total > 0,
        "Instagram quota total unavailable",
    )
    require(
        duration == 86400, "Unsupported Instagram quota window; inspect before posting"
    )
    require(
        isinstance(usage, int) and not isinstance(usage, bool) and usage >= 0,
        "Instagram usage unavailable",
    )
    cap = total * 40 // 100
    used = max(usage, local_published) + pending
    return dict(
        instagram_limit=total,
        cap=cap,
        usage=used,
        remaining=max(0, cap - used),
        window_seconds=duration,
    )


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
    require(result.returncode == 0, "Media probe failed")
    metadata = json.loads(result.stdout)
    video = next((s for s in metadata["streams"] if s["codec_type"] == "video"), {})
    audio = next((s for s in metadata["streams"] if s["codec_type"] == "audio"), {})
    from fractions import Fraction

    require(
        "mp4" in metadata["format"]["format_name"]
        or "mov" in metadata["format"]["format_name"],
        "Reels require MOV/MP4",
    )
    require(
        3 <= float(metadata["format"]["duration"]) <= 900,
        "Reel duration must be 3–900 seconds",
    )
    require(Path(path).stat().st_size <= 1_000_000_000, "Reel exceeds 1 GB")
    require(
        video.get("codec_name") in ("h264", "hevc")
        and 0 < video.get("width", 0) <= 1920,
        "Unsupported Reel video",
    )
    require(
        23 <= float(Fraction(video.get("avg_frame_rate", "0"))) <= 60,
        "Unsupported frame rate",
    )
    require(
        0 < int(video.get("bit_rate", 0)) <= 25_000_000,
        "Video bitrate missing or over limit",
    )
    require(
        audio.get("codec_name") == "aac" and audio.get("sample_rate") == "48000",
        "Reels require AAC 48 kHz",
    )
    require(
        0 < int(audio.get("bit_rate", 0)) <= 128_000,
        "Audio bitrate missing or above 128 kbps",
    )
    return metadata


class Publisher:
    def __init__(self, store, vault, client, config):
        self.store, self.vault, self.client, self.config = store, vault, client, config
        self.root = Path(config["data_dir"])
        self.root.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def lock(self, owner, account):
        # Kernel locks release on process death; another account has a separate lock.
        path = self.root / (fingerprint([owner, account]) + ".lock")
        with path.open("a+b") as handle:
            handle.write(b"0")
            handle.flush()
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ValueError("Account operation already running") from None
            try:
                yield
            finally:
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def token(self, owner, account):
        row = self.store.account(owner, account)
        require(
            row["expires"] > time.time(), "Instagram token expired; reconnect account"
        )
        return self.vault.open(account, row["credential"])

    def call(self, token, method, edge, values=None):
        return self.client.call(self.config["api_version"], token, method, edge, values)

    def connect(self, owner, expected=None):
        state = secrets.token_urlsafe(32)
        with self.store.transaction() as db:
            db.execute("DELETE FROM oauth WHERE expires < ?", (time.time(),))
            db.execute(
                "INSERT INTO oauth VALUES (?,?,?,?)",
                (fingerprint(state), owner, expected, time.time() + 600),
            )
        return {
            "authorization_url": "https://www.instagram.com/oauth/authorize?"
            + urllib.parse.urlencode(
                dict(
                    client_id=self.config["app_id"],
                    redirect_uri=self.config["base_url"] + "/oauth/callback",
                    response_type="code",
                    scope=",".join(sorted(SCOPES)),
                    state=state,
                )
            )
        }

    def callback(self, state, code, denied=False):
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM oauth WHERE state=?", (fingerprint(state),)
            ).fetchone()
            require(
                row is not None and row["expires"] > time.time(),
                "Invalid or expired login state",
            )
            db.execute("DELETE FROM oauth WHERE state=?", (fingerprint(state),))
        require(not denied, "Instagram authorization cancelled")
        result = self.client.exchange(
            self.config["app_id"],
            self.config["app_secret"],
            self.config["base_url"] + "/oauth/callback",
            code,
        )
        permissions = result.get("permissions", [])
        if isinstance(permissions, str):
            permissions = permissions.split(",")
        require(
            SCOPES <= set(permissions),
            "Required Instagram permissions were not granted",
        )
        profile = self.call(
            result["access_token"], "GET", "me", {"fields": "user_id,username"}
        )
        account = str(profile.get("user_id", profile.get("id", "")))
        require(
            account.isdigit() and bool(profile.get("username")),
            "Instagram identity unavailable",
        )
        require(
            not row["expected"] or account == row["expected"],
            "Connected profile differs from requested account",
        )
        with self.lock(row["owner"], account), self.store.transaction() as db:
            existing = db.execute(
                "SELECT id FROM accounts WHERE owner=? AND active=1", (row["owner"],)
            ).fetchall()
            require(
                all(a["id"] == account for a in existing),
                "Single-account release already has another active account",
            )
            require(float(result["expires_in"]) > 0, "Token expiry missing")
            db.execute(
                "INSERT OR REPLACE INTO accounts VALUES (?,?,?,?,?,?,1)",
                (
                    row["owner"],
                    account,
                    profile["username"],
                    self.vault.seal(account, result["access_token"]),
                    time.time() + float(result["expires_in"]),
                    time.time(),
                ),
            )
        return dict(account_id=account, username=profile["username"], connected=True)

    def accounts(self, owner):
        with self.store.transaction() as db:
            rows = db.execute('SELECT id,username,active,expires FROM accounts WHERE owner=?', (owner,)).fetchall()
        return {'accounts': [dict(row) for row in rows]}

    def status(self, owner, account):
        token = self.token(owner, account)
        profile = self.call(token, "GET", "me", {"fields": "user_id,username"})
        require(
            str(profile.get("user_id", profile.get("id"))) == account,
            "Credential identity mismatch",
        )
        row = self.store.account(owner, account)
        return dict(
            account_id=account,
            username=profile["username"],
            expires_at=row["expires"],
            expiring_soon=row["expires"] - time.time() < 7 * 86400,
            quota=self.quota(owner, account, token),
        )

    def refresh(self, owner, account):
        with self.lock(owner, account):
            row = self.store.account(owner, account)
            require(
                time.time() - row["issued"] >= 86400,
                "Token is not yet eligible for refresh",
            )
            result = self.client.refresh(self.token(owner, account))
            with self.store.transaction() as db:
                db.execute(
                    "UPDATE accounts SET credential=?, expires=?, issued=? WHERE owner=? AND id=?",
                    (
                        self.vault.seal(account, result["access_token"]),
                        time.time() + float(result["expires_in"]),
                        time.time(),
                        owner,
                        account,
                    ),
                )
        return dict(account_id=account, refreshed=True)

    def disconnect(self, owner, account):
        with self.lock(owner, account), self.store.transaction() as db:
            db.execute(
                "UPDATE accounts SET active=0, credential=NULL WHERE owner=? AND id=?",
                (owner, account),
            )
        return dict(account_id=account, disconnected=True)

    def quota(self, owner, account, token):
        remote = self.call(
            token,
            "GET",
            account + "/content_publishing_limit",
            {"fields": "quota_usage,config"},
        )["data"][0]
        with self.store.transaction() as db:
            local = db.execute(
                "SELECT COUNT(*) FROM jobs WHERE owner=? AND account=? AND published>?",
                (owner, account, time.time() - 86400),
            ).fetchone()[0]
            pending = db.execute(
                "SELECT COUNT(*) FROM jobs WHERE owner=? AND account=? AND reserved IS NOT NULL AND published IS NULL",
                (owner, account),
            ).fetchone()[0]
        return capacity(
            remote.get("config", {}), remote.get("quota_usage"), local, pending
        )

    def prepare(self, owner, account, clip, path, caption, review):
        require(
            clip and review.strip() and len(caption) <= 2200,
            "Clip ID, human/QA review reference and valid caption required",
        )
        account_status = self.status(owner, account)
        require(
            account_status["quota"]["remaining"] > 0,
            "Fulcrum 40% rolling publishing cap reached",
        )
        validate_media(path, self.config["ffprobe"])
        media_hash = digest(path)
        approval = fingerprint([owner, account, clip, media_hash, caption, review])
        job = secrets.token_hex(16)
        with self.lock(owner, account), self.store.transaction() as db:
            prior = db.execute(
                "SELECT * FROM jobs WHERE owner=? AND account=? AND (clip=? OR media_hash=?)",
                (owner, account, clip, media_hash),
            ).fetchone()
            if prior:
                require(
                    prior["approval_hash"] == approval,
                    "Clip already has a different publication intent",
                )
                return self.public(dict(prior))
            destination = self.root / (job + ".mp4")
            os.replace(path, destination)
            db.execute(
                "INSERT INTO jobs(id,owner,account,clip,media_hash,caption,approval_hash,review,state,created) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    job,
                    owner,
                    account,
                    clip,
                    media_hash,
                    caption,
                    approval,
                    review,
                    "prepared",
                    time.time(),
                ),
            )
        return self.public(self.store.job(owner, account, job))

    def public(self, job):
        return {
            key: job[key]
            for key in (
                "id",
                "account",
                "clip",
                "media_hash",
                "caption",
                "approval_hash",
                "review",
                "state",
                "container",
                "media_id",
                "permalink",
                "error",
            )
        }

    def update(self, job, state, **values):
        values["state"] = state
        with self.store.transaction() as db:
            db.execute(
                "UPDATE jobs SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                (*values.values(), job),
            )
            db.execute(
                "INSERT INTO events(job,time,state) VALUES (?,?,?)",
                (job, time.time(), state),
            )

    def approve(self, owner, account, job, expected_hash, note):
        with self.lock(owner, account):
            row = self.store.job(owner, account, job)
            require(
                row["approval_hash"] == expected_hash and note.strip(),
                "Approval must match the reviewed publication",
            )
            require(row["state"] == "prepared", "Job cannot be approved in this state")
            self.update(job, "approved", approval_note=note)
        return self.public(self.store.job(owner, account, job))

    def reconcile_receipt(self, owner, account, job, media_id, note):
        """Record an operator-identified receipt, verifying it belongs to this account."""
        require(note.strip(), "Human reconciliation evidence required")
        with self.lock(owner, account):
            row = self.store.job(owner, account, job)
            require(
                row["state"]
                in ("outcome_unknown", "publishing", "published_needs_receipt"),
                "Job does not need receipt reconciliation",
            )
            token = self.token(owner, account)
            values = {"fields": "id,permalink,media_product_type", "limit": 100}
            found = None
            for page in range(10):
                result = self.call(token, "GET", account + "/media", values)
                found = next(
                    (m for m in result.get("data", []) if str(m["id"]) == media_id),
                    None,
                )
                if found or not result.get("paging", {}).get("next"):
                    break
                cursor = result.get("paging", {}).get("cursors", {}).get("after")
                require(cursor, "Cannot verify account media membership")
                values["after"] = cursor
            require(
                found
                and found.get("media_product_type") == "REELS"
                and found.get("permalink"),
                "Receipt is not a recent Reel on this account",
            )
            # Operator confirms the approved clip matches this provider receipt.
            self.update(
                job,
                "published",
                media_id=media_id,
                permalink=found["permalink"],
                published=row["published"] or time.time(),
                error=None,
            )
            with self.store.transaction() as db:
                db.execute(
                    "INSERT INTO events(job,time,state) VALUES (?,?,?)",
                    (job, time.time(), "human_receipt: " + note),
                )
            (self.root / (job + ".mp4")).unlink(missing_ok=True)
        return self.public(self.store.job(owner, account, job))

    def media_url(self, job):
        expires = int(time.time() + 172800)
        message = job + ":" + str(expires)
        signature = hmac.new(
            self.config["media_key"].encode(), message.encode(), hashlib.sha256
        ).hexdigest()
        return (
            self.config["base_url"]
            + "/media/"
            + job
            + "?expires="
            + str(expires)
            + "&signature="
            + signature
        )

    def media_path(self, job, expires, signature):
        require(
            len(job) == 32 and all(c in "0123456789abcdef" for c in job),
            "Invalid media identifier",
        )
        require(int(expires) >= time.time(), "Media link expired")
        expected = hmac.new(
            self.config["media_key"].encode(),
            (job + ":" + expires).encode(),
            hashlib.sha256,
        ).hexdigest()
        require(hmac.compare_digest(expected, signature), "Invalid media signature")
        return self.root / (job + ".mp4")

    def post(self, owner, account, job):
        with self.lock(owner, account):
            row = self.store.job(owner, account, job)
            if row["state"] in TERMINAL:
                return self.public(row)
            require(row["approval_note"], "Publication approval required")
            token = self.token(owner, account)
            require(
                digest(self.root / (job + ".mp4")) == row["media_hash"],
                "Approved media changed",
            )
            if (
                row["state"] in ("creating_container", "outcome_unknown")
                and not row["container"]
            ):
                raise ValueError(
                    "Uncertain container creation requires operator reconciliation"
                )
            if not row["container"]:
                require(
                    row["state"] == "approved", "Publication cannot start in this state"
                )
                require(
                    self.quota(owner, account, token)["remaining"] > 0,
                    "Fulcrum 40% rolling publishing cap reached",
                )
                self.update(job, "creating_container", reserved=time.time())
                try:
                    created = self.call(
                        token,
                        "POST",
                        account + "/media",
                        dict(
                            media_type="REELS",
                            video_url=self.media_url(job),
                            caption=row["caption"],
                        ),
                    )
                    self.update(job, "processing", container=created["id"])
                except Exception:
                    self.update(
                        job,
                        "outcome_unknown",
                        error="Container creation outcome requires reconciliation",
                    )
                    raise
                row = self.store.job(owner, account, job)
            # Never repeat a publish with an uncertain outcome, even if FINISHED is temporarily stale.
            status = self.call(
                token, "GET", row["container"], {"fields": "status_code"}
            )["status_code"]
            if status == "PUBLISHED":
                if row["media_id"]:
                    self.update(
                        job,
                        "verification_pending",
                        published=row["published"] or time.time(),
                    )
                else:
                    self.update(job, "published_needs_receipt", published=time.time())
                    return self.public(self.store.job(owner, account, job))
            elif row["state"] in (
                "publishing",
                "outcome_unknown",
                "verification_pending",
            ):
                return self.public(row)
            elif status == "IN_PROGRESS":
                return self.public(row)
            elif status in ("ERROR", "EXPIRED"):
                self.update(job, status.lower(), reserved=None)
                return self.public(self.store.job(owner, account, job))
            elif status == "FINISHED":
                require(
                    row["state"] in ("processing", "ready")
                    and row["reserved"] is not None,
                    "Job requires a valid publication reservation",
                )
                # Recheck current limit immediately before the irreversible operation.
                quota = self.quota(owner, account, token)
                require(
                    quota["usage"] <= quota["cap"],
                    "Fulcrum publishing cap changed; job remains reserved",
                )
                self.update(job, "publishing")
                try:
                    published = self.call(
                        token,
                        "POST",
                        account + "/media_publish",
                        {"creation_id": row["container"]},
                    )
                    self.update(
                        job,
                        "verification_pending",
                        media_id=published["id"],
                        published=time.time(),
                    )
                except Exception:
                    self.update(
                        job,
                        "outcome_unknown",
                        error="Publish outcome requires reconciliation",
                    )
                    raise
            else:
                raise ValueError("Unknown Instagram container status")
            row = self.store.job(owner, account, job)
            if row["media_id"]:
                result = self.call(
                    token,
                    "GET",
                    row["media_id"],
                    {"fields": "id,permalink,media_product_type"},
                )
                require(
                    result.get("media_product_type") == "REELS"
                    and result.get("permalink"),
                    "Published media verification pending",
                )
                self.update(job, "published", permalink=result["permalink"], error=None)
                (self.root / (job + ".mp4")).unlink(missing_ok=True)
            return self.public(self.store.job(owner, account, job))
