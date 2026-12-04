"""Google authorization and stateless YouTube transport."""

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]


class GoogleError(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__("Google request failed with status " + str(status))


def request(method, url, token=None, body=None, headers=None):
    headers = dict(headers or {})
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        response = urllib.request.urlopen(
            urllib.request.Request(url, data=body, headers=headers, method=method),
            timeout=60,
        )
    except urllib.error.HTTPError as error:
        if error.code == 308:
            return 308, dict(error.headers), {}
        raise GoogleError(error.code) from None
    except (OSError, TimeoutError):
        raise GoogleError("outcome_unknown") from None
    with response:
        data = response.read()
        try:
            return (
                response.status,
                dict(response.headers),
                json.loads(data) if data else {},
            )
        except (ValueError, UnicodeError):
            raise GoogleError("invalid_response") from None


class Client:
    def flow(self, config, state=None, verifier=None):
        from google_auth_oauthlib.flow import Flow

        flow = Flow.from_client_config(
            {
                "web": {
                    "client_id": config["client_id"],
                    "client_secret": config["client_secret"],
                    "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            },
            scopes=SCOPES,
            state=state,
            code_verifier=verifier,
            autogenerate_code_verifier=verifier is None,
        )
        flow.redirect_uri = config["base_url"] + "/oauth/google/callback"
        return flow

    def authorization(self, config, state):
        flow = self.flow(config, state)
        url, _ = flow.authorization_url(
            access_type="offline", include_granted_scopes="true", prompt="consent"
        )
        return url, flow.code_verifier

    def exchange(self, config, state, verifier, code):
        flow = self.flow(config, state, verifier)
        try:
            flow.fetch_token(code=code)
        except Exception:
            raise GoogleError("authorization_failed") from None
        token = dict(flow.oauth2session.token)
        granted = token.get("scope", [])
        if isinstance(granted, str):
            granted = granted.split()
        if not set(SCOPES) <= set(granted):
            raise GoogleError("missing_scope")
        return token

    def refresh(self, config, token):
        body = urllib.parse.urlencode(
            dict(
                client_id=config["client_id"],
                client_secret=config["client_secret"],
                refresh_token=token["refresh_token"],
                grant_type="refresh_token",
            )
        ).encode()
        _, _, updated = request(
            "POST",
            "https://oauth2.googleapis.com/token",
            body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        return updated

    def revoke(self, token):
        body = urllib.parse.urlencode({"token": token}).encode()
        request(
            "POST",
            "https://oauth2.googleapis.com/revoke",
            body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def get(self, token, resource, parameters):
        url = (
            "https://www.googleapis.com/youtube/v3/"
            + resource
            + "?"
            + urllib.parse.urlencode(parameters)
        )
        return request("GET", url, token)[2]

    def initiate(self, token, metadata, size):
        body = dict(metadata)
        notify = body.pop("notifySubscribers", False)
        _, headers, _ = request(
            "POST",
            "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status&notifySubscribers="
            + str(notify).lower(),
            token,
            json.dumps(body).encode(),
            {
                "Content-Type": "application/json",
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": "video/mp4",
            },
        )
        url = headers.get("Location") or headers.get("location")
        self.session(url)
        return url

    def session(self, url):
        parsed = urllib.parse.urlsplit(url or "")
        if (
            parsed.scheme != "https"
            or parsed.hostname not in ("www.googleapis.com", "youtube.googleapis.com")
            or parsed.port not in (None, 443)
            or parsed.username
            or parsed.password
            or not parsed.path.startswith("/upload/youtube/v3/videos")
        ):
            raise GoogleError("invalid_upload_session")
        return parsed

    def probe(self, token, url, size):
        self.session(url)
        return request(
            "PUT",
            url,
            token,
            b"",
            {"Content-Length": "0", "Content-Range": "bytes */" + str(size)},
        )

    def upload(self, token, url, path, offset):
        # Stream the remaining bytes. A restart probes the same server session.
        parsed = self.session(url)
        size = path.stat().st_size
        connection = http.client.HTTPSConnection(parsed.hostname, timeout=60)
        try:
            with path.open("rb") as stream:
                stream.seek(offset)
                connection.request(
                    "PUT",
                    parsed.path + "?" + parsed.query,
                    body=stream,
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "video/mp4",
                        "Content-Length": str(size - offset),
                        "Content-Range": f"bytes {offset}-{size-1}/{size}",
                    },
                )
            response = connection.getresponse()
            data = response.read()
            if response.status not in (200, 201, 308):
                raise GoogleError(response.status)
            return (
                response.status,
                dict(response.headers),
                json.loads(data) if data else {},
            )
        except (OSError, TimeoutError, http.client.HTTPException, json.JSONDecodeError):
            raise GoogleError("outcome_unknown") from None
        finally:
            connection.close()
