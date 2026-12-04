"""Private WSGI publishing API. Deploy behind authenticated HTTPS ingress."""

import hashlib
import hmac
import json
import os
import re
import tempfile
import urllib.parse
from pathlib import Path

from .client import Client
from .publisher import Publisher, require
from .store import Store, Vault


def environment():
    names = (
        "BASE_URL",
        "APP_ID",
        "APP_SECRET",
        "API_VERSION",
        "SERVICE_TOKEN",
        "VAULT_KEY",
        "MEDIA_KEY",
        "DATA_DIR",
    )
    config = {name.lower(): os.environ["FULCRUM_IG_" + name] for name in names}
    config["ffprobe"] = os.environ.get("FULCRUM_IG_FFPROBE", "ffprobe")
    require(
        config["base_url"].startswith("https://")
        and not config["base_url"].endswith("/"),
        "BASE_URL must be HTTPS without trailing slash",
    )
    require(
        re.fullmatch(r"v\d+\.\d+", config["api_version"]),
        "Pin an Instagram API version",
    )
    require(
        len(config["service_token"]) >= 32 and len(config["media_key"]) >= 32,
        "Use random service and media keys of at least 32 characters",
    )
    config["owner"] = os.environ.get("FULCRUM_IG_OWNER", "internal")
    return config


class Application:
    def __init__(self, publisher, config):
        self.publisher, self.config = publisher, config

    def __call__(self, environ, start_response):
        try:
            return self.dispatch(environ, start_response)
        except ValueError as error:
            if (
                any(
                    word in str(error).lower()
                    for word in ("disconnected", "reconnect", "token expired")
                )
                or getattr(error, "code", None) == 190
                or getattr(error, "status", None) == 401
            ):
                from publishing_setup import setup

                provider = (
                    "youtube"
                    if self.publisher.__class__.__module__.startswith("youtube")
                    else "instagram"
                )
                return self.reply(
                    start_response,
                    "400 Bad Request",
                    setup(
                        provider,
                        ["Connect or renew the selected account authorization"],
                    ),
                )
            return self.reply(start_response, "400 Bad Request", {"error": str(error)})
        except Exception:
            return self.reply(
                start_response,
                "503 Service Unavailable",
                {
                    "error": "Operation unavailable; inspect account/job status before retrying"
                },
            )

    def reply(self, start, status, value):
        body = json.dumps(value).encode()
        start(
            status,
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
            ],
        )
        return [body]

    def prepare_upload(self, owner, account, env, path):
        return self.publisher.prepare(
            owner,
            account,
            env.get("HTTP_X_CLIP_ID", ""),
            path,
            urllib.parse.unquote(env.get("HTTP_X_CAPTION", "")),
            urllib.parse.unquote(env.get("HTTP_X_REVIEW", "")),
        )

    def dispatch(self, env, start):
        path, method = env["PATH_INFO"], env["REQUEST_METHOD"]
        query = urllib.parse.parse_qs(env.get("QUERY_STRING", ""))
        if path == "/oauth/callback" and method == "GET":
            result = self.publisher.callback(
                query.get("state", [""])[0],
                query.get("code", [""])[0],
                "error" in query,
            )
            return self.reply(start, "200 OK", result)
        if path.startswith("/media/") and method in ("GET", "HEAD"):
            media = self.publisher.media_path(
                path.split("/")[-1],
                query.get("expires", ["0"])[0],
                query.get("signature", [""])[0],
            )
            size = media.stat().st_size
            first, last = 0, size - 1
            status = "200 OK"
            headers = [
                ("Content-Type", "video/mp4"),
                ("Accept-Ranges", "bytes"),
                ("Cache-Control", "private, no-store"),
            ]
            if env.get("HTTP_RANGE"):
                match = re.fullmatch(r"bytes=(\d+)-(\d*)", env["HTTP_RANGE"])
                require(match is not None, "Unsupported media range")
                first = int(match[1])
                last = min(size - 1, int(match[2]) if match[2] else size - 1)
                require(0 <= first <= last < size, "Invalid media range")
                status = "206 Partial Content"
                headers.append(("Content-Range", f"bytes {first}-{last}/{size}"))
            headers.append(("Content-Length", str(last - first + 1)))
            start(status, headers)
            if method == "HEAD":
                return []

            def chunks():
                with media.open("rb") as stream:
                    stream.seek(first)
                    remaining = last - first + 1
                    while remaining:
                        block = stream.read(min(65536, remaining))
                        if not block:
                            break
                        remaining -= len(block)
                        yield block

            return chunks()
        expected = "Bearer " + self.config["service_token"]
        if not hmac.compare_digest(env.get("HTTP_AUTHORIZATION", ""), expected):
            return self.reply(
                start, "401 Unauthorized", {"error": "Service authentication required"}
            )
        owner = self.config["owner"]
        if path == "/upload" and method == "POST":
            length = int(env.get("CONTENT_LENGTH", "0"))
            require(0 < length <= 1_000_000_000, "Invalid upload size")
            account = env.get("HTTP_X_ACCOUNT_ID", "")
            self.publisher.store.account(owner, account)
            # Uploaded bytes remain temporary until prepare validates the media.
            with tempfile.NamedTemporaryFile(
                dir=self.publisher.root, suffix=".mp4", delete=False
            ) as stream:
                temporary = Path(stream.name)
                try:
                    remaining = length
                    while remaining:
                        block = env["wsgi.input"].read(min(65536, remaining))
                        require(bool(block), "Incomplete upload")
                        stream.write(block)
                        remaining -= len(block)
                    stream.close()
                    result = self.prepare_upload(owner, account, env, temporary)
                finally:
                    temporary.unlink(missing_ok=True)
            return self.reply(start, "200 OK", result)
        require(method == "POST" and path == "/command", "Unknown operation")
        length = int(env.get("CONTENT_LENGTH", "0"))
        require(0 < length <= 65536, "Invalid request size")
        packet = json.loads(env["wsgi.input"].read(length))
        command = packet["command"]
        if command == "accounts":
            result = self.publisher.accounts(owner)
        elif command == "connect":
            result = self.publisher.connect(owner, packet.get("account_id"))
        else:
            account = packet["account_id"]
            require(bool(account), "Explicit account_id required")
            if command == "status":
                result = self.publisher.status(owner, account)
            elif command == "refresh":
                result = self.publisher.refresh(owner, account)
            elif command == "disconnect":
                result = self.publisher.disconnect(owner, account)
            elif command == "job":
                result = self.publisher.public(
                    self.publisher.store.job(owner, account, packet["job_id"])
                )
            elif command == "approve":
                result = self.publisher.approve(
                    owner,
                    account,
                    packet["job_id"],
                    packet["approval_hash"],
                    packet["approval_note"],
                )
            elif command == "reconcile-receipt":
                result = self.publisher.reconcile_receipt(
                    owner,
                    account,
                    packet["job_id"],
                    packet["media_id"],
                    packet["evidence"],
                )
            elif command in ("post", "resume"):
                result = self.publisher.post(owner, account, packet["job_id"])
            else:
                raise ValueError("Unknown command")
        return self.reply(start, "200 OK", result)


def create_app():
    config = environment()
    store = Store(Path(config["data_dir"]) / "publishing.sqlite3")
    return Application(
        Publisher(store, Vault(config["vault_key"]), Client(), config), config
    )
