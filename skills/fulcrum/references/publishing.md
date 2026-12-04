# Optional publishing and provider setup

Fulcrum 1.6.0 supports file delivery, Instagram, YouTube, or both. The exported file is always retained locally. A connected account does not authorize posting. Use explicit provider/account and approval for the exact artifact and metadata.

## Required response when setup is missing

If the user requests Instagram or YouTube upload and that provider/service/account is not configured, give the relevant official console link and concrete setup steps below, plus the missing settings returned by the command. Explain where to obtain the app/client ID and secret and where to configure them securely. Do this for each requested provider independently. Preserve successful output/receipts for other providers. Provide the file path so file delivery remains available. Resume the requested publication after configuration and account confirmation. Never ask for a secret in chat.

YouTube setup links are [Google credentials](https://console.cloud.google.com/apis/credentials), [enable YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com) and [Google web OAuth guide](https://developers.google.com/identity/protocols/oauth2/web-server).

1. Create/select the Google Cloud project and enable YouTube Data API v3.
2. Configure Google Auth Platform branding, audience/test users and scopes youtube.upload plus youtube.readonly. Review verification requirements for the chosen audience.
3. Create an OAuth client of type Web application. Register the exact HTTPS BASE_URL/oauth/google/callback.
4. Obtain the client ID and client secret from that OAuth client. Configure FULCRUM_YT_CLIENT_ID, FULCRUM_YT_CLIENT_SECRET and FULCRUM_YT_PROJECT_ID in secure server configuration.
5. Verify the project's upload/general quota totals in Cloud Console. Configure FULCRUM_YT_UPLOAD_LIMIT and FULCRUM_YT_READ_LIMIT with those totals. Fulcrum applies 40% internally.
6. Configure the private service/client settings, run publish.py connect --provider youtube, and verify the actual channel ID/title. An API key alone cannot authorize uploads.

Instagram setup links are [Meta App Dashboard](https://developers.facebook.com/apps/) and [Meta's app setup guide](https://developers.facebook.com/documentation/instagram-platform/create-an-instagram-app).

1. Use a Business/Creator account, create/open the Meta app and add Instagram API with Instagram Login.
2. Configure instagram_business_basic and instagram_business_content_publish and the required test/app roles.
3. Register the exact HTTPS BASE_URL/oauth/callback.
4. Obtain the Instagram App ID and App Secret in the Instagram business-login settings. Configure FULCRUM_IG_APP_ID, FULCRUM_IG_APP_SECRET, a verified FULCRUM_IG_API_VERSION and random FULCRUM_IG_MEDIA_KEY securely on the server.
5. Configure the private service/client settings, run publish.py connect --provider instagram, and verify the account ID/username. [Instagram service details](instagram.md) apply.

The client emits these links/steps through publish.py setup and whenever connection configuration is missing. Server responses also include setup_required for missing provider configuration or detected disconnected/expired authorization. The skill must render this guidance as readable instructions for the user, rather than merely reporting a configuration error.

## Commands and destination choice

Run from the skill folder with its configured Python. File-only delivery uses the standard library and never loads a provider, connects to the service or requires credentials.

```sh
python scripts/publish.py deliver /absolute/path/clip.mp4
python scripts/publish.py setup --provider youtube
python scripts/publish.py setup --provider instagram
python scripts/publish.py connect --provider youtube
python scripts/publish.py accounts --provider youtube
python scripts/publish.py status --provider youtube --account-id CHANNEL_ID
python scripts/publish.py connect --provider instagram
```

Use deliver with --destination instagram, youtube or both to prepare publication jobs. For both, pass --instagram-account and --youtube-account. Supply --clip-id, --review-reference, --caption-file for Instagram, and --metadata-file for YouTube. Prepare returns independent jobs and approval hashes, preserving the local file if either destination fails. It does not publish. Then run provider/account-specific approve followed by post. Use job/status/resume to inspect existing work; retries target only the failed destination.

```sh
python scripts/publish.py deliver clip.mp4 --destination youtube --youtube-account CHANNEL_ID --clip-id CLIP_ID --review-reference REVIEW_EVIDENCE --metadata-file youtube.json
python scripts/publish.py approve --provider youtube --account-id CHANNEL_ID --job-id JOB --approval-hash HASH --approval-note USER_AUTHORIZATION
python scripts/publish.py post --provider youtube --account-id CHANNEL_ID --job-id JOB
python scripts/publish.py resume --provider youtube --account-id CHANNEL_ID --job-id JOB
```

Connect/status/refresh/disconnect and job/approve/post/resume are available for either provider. Legacy instagram_publish.py commands and /command, /upload, /media and /oauth/callback remain supported. Only run approval when the user's authorization covers the displayed destination, file and metadata. File rendering/export remains independent of the service. No scheduler is implemented.

## Shared server and client settings

Server settings are FULCRUM_PUBLISH_BASE_URL (HTTPS origin without trailing slash), DATA_DIR, VAULT_KEY, SERVICE_TOKEN, OWNER (default internal), FFPROBE (defaults to PATH), and PORT (loopback default 8765), each prefixed FULCRUM_PUBLISH_. Existing FULCRUM_IG_ equivalents remain fallbacks for base/data/vault/service/owner/ffprobe. Retain the vault key/data directory when adding YouTube to an existing server.

Install optional server requirements in the isolated publishing environment.

```sh
python -m pip install -r scripts/youtube/requirements.txt
python scripts/publish.py serve
```

Use HTTPS ingress and private server storage as described in the Instagram guide. The reverse proxy must pass OAuth callbacks, upload bodies, metadata headers and provider media paths. Allow suitable request timeouts/body limits and header capacity for percent-encoded captions/metadata (up to 64 KB); disable query/body/authorization logging. Set FULCRUM_PUBLISH_SERVICE_URL and FULCRUM_PUBLISH_SERVICE_TOKEN securely on the Fulcrum client. Existing IG client variables are fallbacks. Provider settings and optional libraries load only when selected; YouTube-only startup requires no Meta credentials. The private service uses a single configured internal owner. Multi-user ingress authentication/owner mapping remains a future extension; records and locks already preserve provider/owner/account boundaries.
