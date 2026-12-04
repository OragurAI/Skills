"""Lazy provider router. Existing Instagram endpoints remain supported."""

import json
import os
from pathlib import Path

from publishing_setup import SetupRequired


def shared_config():
    mapping = {
        "base_url": "BASE_URL",
        "data_dir": "DATA_DIR",
        "vault_key": "VAULT_KEY",
        "service_token": "SERVICE_TOKEN",
        "owner": "OWNER",
        "ffprobe": "FFPROBE",
    }
    result = {
        key: os.environ.get(
            "FULCRUM_PUBLISH_" + name, os.environ.get("FULCRUM_IG_" + name)
        )
        for key, name in mapping.items()
    }
    result["owner"] = result.get("owner") or "internal"
    result["ffprobe"] = result.get("ffprobe") or "ffprobe"
    return result


class Router:
    def __init__(self, config=None):
        self.config = config or shared_config()
        self.apps = {}

    def provider(self, name):
        if name in self.apps:
            return self.apps[name]
        config = dict(self.config)
        required = ["base_url", "data_dir", "vault_key", "service_token"]
        envs = (
            {
                "client_id": "FULCRUM_YT_CLIENT_ID",
                "client_secret": "FULCRUM_YT_CLIENT_SECRET",
                "project_id": "FULCRUM_YT_PROJECT_ID",
                "upload_limit": "FULCRUM_YT_UPLOAD_LIMIT",
                "read_limit": "FULCRUM_YT_READ_LIMIT",
            }
            if name == "youtube"
            else {
                "app_id": "FULCRUM_IG_APP_ID",
                "app_secret": "FULCRUM_IG_APP_SECRET",
                "api_version": "FULCRUM_IG_API_VERSION",
                "media_key": "FULCRUM_IG_MEDIA_KEY",
            }
        )
        config.update({key: os.environ.get(env) for key, env in envs.items()})
        missing = [key for key in required if not config.get(key)] + [
            env for key, env in envs.items() if not config.get(key)
        ]
        if missing:
            raise SetupRequired(name, missing)
        if not config["base_url"].startswith("https://") or config["base_url"].endswith(
            "/"
        ):
            raise SetupRequired(
                name, ["BASE_URL must be an HTTPS origin without trailing slash"]
            )
        if len(config["service_token"]) < 32:
            raise SetupRequired(
                name, ["Service bearer token must be at least 32 characters"]
            )
        from instagram.store import Store as IGStore, Vault
        from instagram.service import Application

        path = Path(config["data_dir"]) / "publishing.sqlite3"
        if name == "youtube":
            from youtube.client import Client
            from youtube.store import Store
            from youtube.publisher import Publisher

            for key in ("upload_limit", "read_limit"):
                try:
                    config[key] = int(config[key])
                except ValueError:
                    raise SetupRequired(
                        name, [key + " must be a verified integer quota"]
                    ) from None
                if config[key] <= 0:
                    raise SetupRequired(name, [key + " must be positive"])
            # Dependencies are optional until this provider is selected.
            try:
                import google_auth_oauthlib.flow
            except ImportError:
                raise SetupRequired(
                    name,
                    ["Install youtube/requirements.txt in the service environment"],
                ) from None

            class YouTubeApplication(Application):
                def prepare_upload(self, owner, account, env, path):
                    import urllib.parse

                    metadata = json.loads(
                        urllib.parse.unquote(env.get("HTTP_X_METADATA", "{}"))
                    )
                    return self.publisher.prepare(
                        owner,
                        account,
                        env.get("HTTP_X_CLIP_ID", ""),
                        path,
                        metadata,
                        urllib.parse.unquote(env.get("HTTP_X_REVIEW", "")),
                    )

            application = YouTubeApplication(
                Publisher(Store(path), Vault(config["vault_key"]), Client(), config),
                config,
            )
        else:
            from instagram.client import Client
            from instagram.publisher import Publisher

            application = Application(
                Publisher(IGStore(path), Vault(config["vault_key"]), Client(), config),
                config,
            )
        self.apps[name] = application
        return application

    def __call__(self, env, start):
        path = env["PATH_INFO"]
        name = (
            "youtube"
            if path.startswith("/youtube/") or path == "/oauth/google/callback"
            else "instagram"
        )
        routed = dict(env)
        if name == "youtube":
            routed["PATH_INFO"] = (
                "/oauth/callback"
                if path == "/oauth/google/callback"
                else path[len("/youtube") :]
            )
        try:
            return self.provider(name)(routed, start)
        except SetupRequired as error:
            body = json.dumps(error.guide).encode()
            start(
                "503 Service Unavailable",
                [
                    ("Content-Type", "application/json"),
                    ("Content-Length", str(len(body))),
                    ("Cache-Control", "no-store"),
                ],
            )
            return [body]
        except (ImportError, ValueError):
            guide = SetupRequired(
                name, ["Check provider dependencies and secure configuration"]
            ).guide
            body = json.dumps(guide).encode()
            start(
                "503 Service Unavailable",
                [
                    ("Content-Type", "application/json"),
                    ("Content-Length", str(len(body))),
                ],
            )
            return [body]
