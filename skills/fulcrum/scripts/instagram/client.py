"""Stateless, redacted Instagram Login API transport."""

import json
import urllib.error
import urllib.parse
import urllib.request


class APIError(ValueError):
    def __init__(self, code, subcode=None):
        self.code, self.subcode = code, subcode
        super().__init__(
            "Instagram request failed (code %s, subcode %s)" % (code, subcode)
        )


def request(method, url, values=None, token=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if values:
        encoded = urllib.parse.urlencode(values)
        if method == "GET":
            url += "?" + encoded
        else:
            data = encoded.encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, data=data, headers=headers, method=method),
            timeout=45,
        ) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        try:
            detail = json.load(error).get("error", {})
            raise APIError(
                detail.get("code", error.code), detail.get("error_subcode")
            ) from None
        except (json.JSONDecodeError, AttributeError):
            raise APIError(error.code) from None
    except (OSError, TimeoutError, json.JSONDecodeError):
        # A POST may have succeeded. Never retry writes in this layer.
        raise APIError("transport_outcome_unknown") from None


class Client:
    def call(self, version, token, method, edge, values=None):
        return request(
            method, "https://graph.instagram.com/" + version + "/" + edge, values, token
        )

    def exchange(self, app_id, app_secret, redirect, code):
        result = request(
            "POST",
            "https://api.instagram.com/oauth/access_token",
            dict(
                client_id=app_id,
                client_secret=app_secret,
                redirect_uri=redirect,
                grant_type="authorization_code",
                code=code,
            ),
        )
        if "data" in result:
            if len(result["data"]) != 1:
                raise APIError("ambiguous_token_response")
            result = result["data"][0]
        short = result["access_token"]
        long = request(
            "GET",
            "https://graph.instagram.com/access_token",
            dict(
                grant_type="ig_exchange_token",
                client_secret=app_secret,
                access_token=short,
            ),
        )
        return dict(long, permissions=result.get("permissions", []))

    def refresh(self, token):
        return request(
            "GET",
            "https://graph.instagram.com/refresh_access_token",
            dict(grant_type="ig_refresh_token", access_token=token),
        )
