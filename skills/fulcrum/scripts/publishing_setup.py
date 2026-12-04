"""Human-readable setup guidance with official provider configuration links."""


def setup(provider, missing=None):
    common = [
        "Configure the private publishing service HTTPS origin, secure server vault and client service credential.",
        "Store secrets in server secure configuration. Keep secrets out of chat, manifests and Git.",
        "Complete browser OAuth, verify the destination account, then approve the exact file and post metadata.",
    ]
    if provider == "youtube":
        links = {
            "console": "https://console.cloud.google.com/apis/credentials",
            "api": "https://console.cloud.google.com/apis/library/youtube.googleapis.com",
            "oauth": "https://developers.google.com/identity/protocols/oauth2/web-server",
        }
        steps = [
            "Create/select a Google Cloud project and enable YouTube Data API v3.",
            "Configure Google Auth Platform branding, audience and test users. Add youtube.upload and youtube.readonly scopes.",
            "Create an OAuth client of type Web application in Credentials. Register BASE_URL/oauth/google/callback exactly.",
            "Obtain the OAuth client ID and client secret. Set FULCRUM_YT_CLIENT_ID, FULCRUM_YT_CLIENT_SECRET and FULCRUM_YT_PROJECT_ID securely on the server.",
            "Verify project quotas in Cloud Console and set FULCRUM_YT_UPLOAD_LIMIT and FULCRUM_YT_READ_LIMIT. Fulcrum uses 40% of each configured limit.",
            "Run publish.py connect --provider youtube and select the intended YouTube channel. An API key alone cannot authorize uploads.",
        ]
    elif provider == "instagram":
        links = {
            "console": "https://developers.facebook.com/apps/",
            "guide": "https://developers.facebook.com/documentation/instagram-platform/create-an-instagram-app",
        }
        steps = [
            "Use an Instagram Business or Creator account.",
            "Create/open the Meta app and add Instagram API with Instagram Login.",
            "Configure instagram_business_basic and instagram_business_content_publish, and add the required test/app roles.",
            "Register BASE_URL/oauth/callback. Obtain the Instagram App ID and App Secret from Instagram business-login settings.",
            "Set FULCRUM_IG_APP_ID, FULCRUM_IG_APP_SECRET, FULCRUM_IG_API_VERSION and FULCRUM_IG_MEDIA_KEY securely on the server.",
            "Run publish.py connect --provider instagram and verify the authorized account.",
        ]
    else:
        raise ValueError("Unsupported publishing provider")
    return dict(
        provider=provider,
        status="setup_required",
        missing=missing or [],
        links=links,
        steps=steps + common,
    )


class SetupRequired(ValueError):
    def __init__(self, provider, missing):
        self.guide = setup(provider, missing)
        super().__init__("Configure " + provider + " publishing")
