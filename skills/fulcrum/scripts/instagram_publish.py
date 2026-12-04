#!/usr/bin/env python3
"""Fulcrum direct Instagram connection and immediate posting CLI."""

import argparse
import http.client
import json
import os
from pathlib import Path
import ssl
import time
import urllib.parse
import webbrowser


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve")
    for name in (
        "connect",
        "status",
        "refresh",
        "disconnect",
        "prepare",
        "job",
        "approve",
        "post",
        "resume",
        "reconcile-receipt",
    ):
        p = sub.add_parser(name)
        p.add_argument("--account-id", required=name != "connect")
        if name in ("job", "approve", "post", "resume", "reconcile-receipt"):
            p.add_argument("--job-id", required=True)
        if name in ("post", "resume"):
            p.add_argument("--wait-seconds", type=int, default=300)
        if name == "approve":
            p.add_argument("--approval-hash", required=True)
            p.add_argument("--approval-note", required=True)
        if name == "reconcile-receipt":
            p.add_argument("--media-id", required=True)
            p.add_argument("--evidence", required=True)
        if name == "prepare":
            p.add_argument("video")
            p.add_argument("--clip-id", required=True)
            p.add_argument("--caption-file", required=True)
            p.add_argument("--review-reference", required=True)
    args = parser.parse_args(argv)
    if args.command == "serve":
        from publishing_service import Router
        from wsgiref.simple_server import make_server, WSGIRequestHandler, WSGIServer
        from socketserver import ThreadingMixIn

        class ThreadedServer(ThreadingMixIn, WSGIServer):
            daemon_threads = True

        class QuietHandler(WSGIRequestHandler):
            def log_message(self, *args):
                pass

        app = Router()
        with make_server(
            "127.0.0.1",
            int(os.environ.get("FULCRUM_IG_PORT", "8765")),
            app,
            server_class=ThreadedServer,
            handler_class=QuietHandler,
        ) as server:
            print(
                "Private publishing server listening on loopback; HTTPS ingress required.",
                flush=True,
            )
            server.serve_forever()
        return
    if not os.environ.get(
        "FULCRUM_PUBLISH_SERVICE_URL", os.environ.get("FULCRUM_IG_SERVICE_URL")
    ) or not os.environ.get(
        "FULCRUM_PUBLISH_SERVICE_TOKEN", os.environ.get("FULCRUM_IG_SERVICE_TOKEN")
    ):
        from publishing_setup import setup

        print(
            json.dumps(
                setup("instagram", ["Configure the client service URL and token"]),
                indent=2,
            )
        )
        return
    endpoint = urllib.parse.urlsplit(
        os.environ.get(
            "FULCRUM_PUBLISH_SERVICE_URL", os.environ.get("FULCRUM_IG_SERVICE_URL", "")
        )
    )
    if endpoint.scheme != "https" or endpoint.path not in ("", "/"):
        raise ValueError("Service URL must be an HTTPS origin")
    connection = http.client.HTTPSConnection(
        endpoint.hostname,
        endpoint.port,
        timeout=90,
        context=ssl.create_default_context(),
    )
    headers = {
        "Authorization": "Bearer "
        + os.environ.get(
            "FULCRUM_PUBLISH_SERVICE_TOKEN",
            os.environ.get("FULCRUM_IG_SERVICE_TOKEN", ""),
        )
    }
    try:
        if args.command in ("post", "resume") and not 0 <= args.wait_seconds <= 300:
            raise ValueError("Wait must be between 0 and 300 seconds")
        if args.command == "prepare":
            path = Path(args.video)
            caption = Path(args.caption_file).read_text(encoding="utf-8")
            headers.update(
                {
                    "Content-Type": "video/mp4",
                    "Content-Length": str(path.stat().st_size),
                    "X-Account-ID": args.account_id,
                    "X-Clip-ID": args.clip_id,
                    "X-Caption": urllib.parse.quote(caption),
                    "X-Review": urllib.parse.quote(args.review_reference),
                }
            )
            with path.open("rb") as stream:
                connection.request("POST", "/upload", body=stream, headers=headers)
        else:
            packet = vars(args)
            headers["Content-Type"] = "application/json"
            connection.request(
                "POST", "/command", body=json.dumps(packet).encode(), headers=headers
            )
        response = connection.getresponse()
        result = json.loads(response.read())
        if response.status >= 400:
            raise ValueError(result.get("error", "Publishing operation failed"))
        if args.command == "connect":
            webbrowser.open(result["authorization_url"])
            print("Complete Instagram authorization in your browser.")
        else:
            deadline = time.monotonic() + getattr(args, "wait_seconds", 0)
            while (
                args.command in ("post", "resume")
                and result.get("state")
                in ("processing", "ready", "verification_pending")
                and time.monotonic() < deadline
            ):
                print("Instagram processing; saved job " + args.job_id, flush=True)
                time.sleep(min(60, max(0, deadline - time.monotonic())))
                connection.request(
                    "POST",
                    "/command",
                    body=json.dumps(
                        dict(
                            command="resume",
                            account_id=args.account_id,
                            job_id=args.job_id,
                        )
                    ).encode(),
                    headers=headers,
                )
                response = connection.getresponse()
                result = json.loads(response.read())
                if response.status >= 400:
                    raise ValueError("Instagram resume failed; inspect saved job")
            print(json.dumps(result, indent=2))
    finally:
        connection.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        # Avoid logging HTTP exception text that could contain credential-bearing URLs.
        print(
            "Instagram operation stopped. Check configuration or the saved job; credentials are omitted."
        )
        raise SystemExit(1)
