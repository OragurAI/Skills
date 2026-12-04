#!/usr/bin/env python3
"""Optional Instagram/YouTube publication, or file-only delivery without setup."""

import argparse
import http.client
import json
import os
from pathlib import Path
import ssl
import time
import urllib.parse
import webbrowser

from publishing_setup import setup


def remote(provider, command, account=None, extra=None, path=None):
    origin = os.environ.get(
        "FULCRUM_PUBLISH_SERVICE_URL", os.environ.get("FULCRUM_IG_SERVICE_URL", "")
    )
    credential = os.environ.get(
        "FULCRUM_PUBLISH_SERVICE_TOKEN", os.environ.get("FULCRUM_IG_SERVICE_TOKEN", "")
    )
    if not origin or not credential:
        return setup(provider, ["Configure client service URL and service token"])
    url = urllib.parse.urlsplit(origin)
    if url.scheme != "https" or url.path not in ("", "/"):
        return setup(provider, ["Client service URL must be an HTTPS origin"])
    if command not in ("connect", "accounts") and not account:
        return setup(provider, ["Connect and select an explicit account_id"])
    connection = http.client.HTTPSConnection(
        url.hostname, url.port, timeout=90, context=ssl.create_default_context()
    )
    headers = {"Authorization": "Bearer " + credential}
    prefix = "/youtube" if provider == "youtube" else ""
    extra = extra or {}
    try:
        if path:
            headers.update(
                {
                    "Content-Type": "video/mp4",
                    "Content-Length": str(path.stat().st_size),
                    "X-Account-ID": account,
                    "X-Clip-ID": extra["clip_id"],
                    "X-Review": urllib.parse.quote(extra["review"]),
                }
            )
            if provider == "youtube":
                headers["X-Metadata"] = urllib.parse.quote(
                    json.dumps(extra["metadata"])
                )
            else:
                headers["X-Caption"] = urllib.parse.quote(extra["caption"])
            with path.open("rb") as stream:
                connection.request(
                    "POST", prefix + "/upload", body=stream, headers=headers
                )
        else:
            headers["Content-Type"] = "application/json"
            connection.request(
                "POST",
                prefix + "/command",
                body=json.dumps(
                    dict(command=command, account_id=account, **extra)
                ).encode(),
                headers=headers,
            )
        response = connection.getresponse()
        result = json.loads(response.read())
        if result.get("status") == "setup_required":
            return result
        if response.status >= 400:
            return dict(
                provider=provider,
                status="failed",
                error=result.get("error", "Publishing operation failed"),
            )
        return result
    except (OSError, http.client.HTTPException, ValueError):
        return dict(
            provider=provider,
            status="outcome_unknown",
            error="Service unavailable; inspect the saved job before retrying",
        )
    finally:
        connection.close()


def deliver(
    video,
    destination="file",
    accounts=None,
    clip=None,
    review=None,
    metadata=None,
    caption=None,
):
    path = Path(video).resolve()
    if not path.is_file():
        raise ValueError("Exported file is missing")
    result = dict(file=str(path), destinations={})
    if destination == "file":
        return result
    for provider in (
        ("instagram", "youtube") if destination == "both" else (destination,)
    ):
        account = (accounts or {}).get(provider)
        if not account:
            result["destinations"][provider] = setup(
                provider, ["Select the connected destination account_id"]
            )
            continue
        if not clip or not review:
            raise ValueError(
                "Publishing preparation needs stable clip ID and review reference"
            )
        extra = dict(clip_id=clip, review=review)
        if provider == "youtube":
            if metadata is None:
                result["destinations"][provider] = dict(
                    status="metadata_required",
                    error="Supply reviewed YouTube snippet/status JSON",
                )
                continue
            extra["metadata"] = metadata
        else:
            extra["caption"] = caption or ""
        result["destinations"][provider] = remote(
            provider, "prepare", account, extra, path
        )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve")
    p = sub.add_parser("setup")
    p.add_argument("--provider", choices=["instagram", "youtube"], required=True)
    p = sub.add_parser("deliver")
    p.add_argument("video")
    p.add_argument(
        "--destination",
        choices=["file", "instagram", "youtube", "both"],
        default="file",
    )
    p.add_argument("--instagram-account")
    p.add_argument("--youtube-account")
    p.add_argument("--clip-id")
    p.add_argument("--review-reference")
    p.add_argument("--metadata-file")
    p.add_argument("--caption-file")
    for name in (
        "connect",
        "accounts",
        "status",
        "refresh",
        "disconnect",
        "job",
        "approve",
        "post",
        "resume",
        "reconcile-receipt",
    ):
        p = sub.add_parser(name)
        p.add_argument("--provider", choices=["instagram", "youtube"], required=True)
        p.add_argument("--account-id")
        if name in ("job", "approve", "post", "resume", "reconcile-receipt"):
            p.add_argument("--job-id", required=True)
        if name == "approve":
            p.add_argument("--approval-hash", required=True)
            p.add_argument("--approval-note", required=True)
        if name in ("post", "resume"):
            p.add_argument("--wait-seconds", type=int, default=300)
        if name == "reconcile-receipt":
            p.add_argument("--media-id", required=True)
            p.add_argument("--evidence", required=True)
    args = parser.parse_args(argv)
    if args.command == "serve":
        from publishing_service import Router
        from wsgiref.simple_server import make_server, WSGIRequestHandler, WSGIServer
        from socketserver import ThreadingMixIn

        class Server(ThreadingMixIn, WSGIServer):
            daemon_threads = True

        class Quiet(WSGIRequestHandler):
            def log_message(self, *args):
                pass

        with make_server(
            "127.0.0.1",
            int(os.environ.get("FULCRUM_PUBLISH_PORT", 8765)),
            Router(),
            server_class=Server,
            handler_class=Quiet,
        ) as server:
            print(
                "Publishing service on loopback; configure HTTPS ingress.", flush=True
            )
            server.serve_forever()
        return
    if args.command == "setup":
        result = setup(args.provider)
    elif args.command == "deliver":
        metadata = (
            json.loads(Path(args.metadata_file).read_text(encoding="utf-8"))
            if args.metadata_file
            else None
        )
        caption = (
            Path(args.caption_file).read_text(encoding="utf-8")
            if args.caption_file
            else None
        )
        result = deliver(
            args.video,
            args.destination,
            dict(instagram=args.instagram_account, youtube=args.youtube_account),
            args.clip_id,
            args.review_reference,
            metadata,
            caption,
        )
    else:
        if not 0 <= getattr(args, "wait_seconds", 0) <= 300:
            raise ValueError("Wait must be 0–300 seconds")
        extra = {
            k: v
            for k, v in vars(args).items()
            if k not in ("command", "provider", "account_id", "wait_seconds")
        }
        result = remote(args.provider, args.command, args.account_id, extra)
        if args.command == "connect" and result.get("authorization_url"):
            webbrowser.open(result["authorization_url"])
            result = dict(
                provider=args.provider, status="browser_authorization_started"
            )
        wait = getattr(args, "wait_seconds", 0)
        if not 0 <= wait <= 300:
            raise ValueError("Wait must be 0–300 seconds")
        deadline = time.monotonic() + wait
        while (
            args.command in ("post", "resume")
            and result.get("state")
            in ("uploading", "processing", "verification_pending")
            and time.monotonic() < deadline
        ):
            print("Provider processing; saved job " + args.job_id, flush=True)
            time.sleep(min(60, max(0, deadline - time.monotonic())))
            result = remote(
                args.provider, "resume", args.account_id, dict(job_id=args.job_id)
            )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError):
        print(
            "Publishing stopped. Check the selected provider setup or saved job; sensitive details are omitted."
        )
        raise SystemExit(1)
