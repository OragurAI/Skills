# Instagram account connection and immediate Reel publication

1.6.0 adds optional YouTube alongside Instagram. Use [the shared publishing guide](publishing.md) for provider choice and required setup instructions. Existing Instagram command and credential formats remain supported.

Implemented for 1.5.0; live Meta acceptance is pending. The first release supports one active Instagram Business/Creator account per internal owner. All operations after connection require account_id. Jobs and encrypted credentials are account-scoped. Authentication and publication approval are separate operations.

## Server setup

Run the Python publishing service on a private server behind HTTPS ingress. The bundled serve command binds to loopback and supports concurrent media fetches. Configure a production WSGI host/reverse proxy for deployment, with upload sizes up to 1 GB and sufficient request timeout. Prevent HTTP access to the public hostname. Disable query-string/access-body logging on OAuth and signed media paths, and redact authorization headers everywhere. The service does not emit access logs. Network egress must permit Meta's HTTPS endpoints. Meta must be able to fetch the signed /media path without browser login or proxy authentication. /command and /upload require the service bearer token.

Install the isolated server dependency using the server's configured Python.

```sh
python -m pip install -r skills/fulcrum/scripts/instagram/requirements.txt
```

Configure these environment variables through the server's secure configuration mechanism.

| Variable prefix FULCRUM_IG_ | Value |
|---|---|
| BASE_URL | Public HTTPS origin, without trailing slash |
| APP_ID / APP_SECRET | Instagram Login app credentials from Meta; secret remains server-side |
| API_VERSION | Explicit supported version such as v27.0, verified for your app before live use |
| SERVICE_TOKEN | Random bearer credential of at least 32 characters |
| VAULT_KEY | A cryptography.fernet.Fernet.generate_key() key; hold separately from the database and repository |
| MEDIA_KEY | Separate random signing key of at least 32 characters |
| DATA_DIR | Server-private directory outside the checkout, readable only by the service owner |
| OWNER | Internal principal identifier; default internal |
| FFPROBE | Configured ffprobe executable; defaults to PATH |
| PORT | Loopback listener port; defaults to 8765 |

Keep tokens, app secret, vault/signing keys and service credentials out of repository files and clip manifests. The SQLite credential column is encrypted and bound to account identity. Protect database/backups and staged media using server filesystem permissions. A stolen vault key plus database exposes tokens. Configure registered callback BASE_URL/oauth/callback in Meta's app dashboard, enable Instagram Login and request instagram_business_basic plus instagram_business_content_publish. Add the professional test account with the required app role/access. Standard Access restrictions apply; external customer onboarding needs the applicable Advanced Access review.

```sh
python skills/fulcrum/scripts/instagram_publish.py serve
```

Future additional internal users need an authenticated-principal-to-owner mapping at the service ingress and server authorization boundary. The current owner comes only from server configuration, never caller JSON. API calls receive account credentials/configuration explicitly. SQLite uniqueness and account kernel locks isolate jobs. Kernel locks release after process death; durable intents force reconciliation before another external write.

## Client connection

Configure FULCRUM_IG_SERVICE_URL and FULCRUM_IG_SERVICE_TOKEN securely on the Fulcrum machine. SERVICE_URL is the HTTPS origin. The client never receives the Instagram token or app secret.

```sh
python scripts/instagram_publish.py connect
python scripts/instagram_publish.py status --account-id ACCOUNT
python scripts/instagram_publish.py refresh --account-id ACCOUNT
python scripts/instagram_publish.py disconnect --account-id ACCOUNT
```

Connect opens the browser for OAuth. The callback reports the verified account_id and username. For reconnect, supply --account-id ACCOUNT to connect so a different profile cannot replace the intended account. OAuth state is single-use, expires after ten minutes and is bound to the internal owner and expected account. Cancellation consumes the state without activating a connection. A second active account is refused. Disconnect deletes the local encrypted credential and disables future work by requiring reconnection. To revoke the provider grant as well, remove the app using Instagram's account controls. Refresh is explicit/foreground, eligible after 24 hours while the token remains valid. Expired or revoked authorization requires reconnect. Status returns expiry and an expiring_soon flag.

## Clip handoff and approval

Add export_profile instagram to the clip specification's style. The existing final encoder then uses AAC 48 kHz at 128 kbps, bounded H.264 video and faststart. The default export profile retains its existing settings. Existing videos that fail preflight need a compliant export/derivative and review of that final artifact. Preflight checks codec, duration, frame rate, width, file size and bitrates. Preflight requires the measured AAC average bitrate to remain at or below 128 kbps.

Run QA/human review, prepare the exact reviewed file and inspect the returned account, media hash, caption and approval_hash. review-reference records that human/QA evidence. The publisher verifies content identity but cannot infer that a human actually watched it.

```sh
python scripts/instagram_publish.py prepare CLIP.mp4 --account-id ACCOUNT --clip-id STABLE_CLIP_ID --caption-file caption.txt --review-reference REVIEW_EVIDENCE
python scripts/instagram_publish.py approve --account-id ACCOUNT --job-id JOB --approval-hash HASH --approval-note EXPLICIT_USER_AUTHORIZATION
python scripts/instagram_publish.py post --account-id ACCOUNT --job-id JOB
python scripts/instagram_publish.py job --account-id ACCOUNT --job-id JOB
python scripts/instagram_publish.py resume --account-id ACCOUNT --job-id JOB
```

Only run approve after the user authorizes that concrete account/video/caption. Reuse an existing exact authorization. Caption, source bytes, account, clip identity and review reference are bound into the approval hash. Changed inputs cannot silently reuse approval. Preparation refuses duplicate stable clip IDs or identical file hashes on the same account; the same video can have a separate job on another account. This initial release intentionally rejects repeat publication of that same clip to the same account. An explicit repost-intent workflow can be added later.

prepare uploads binary media to the private service and validates it before job creation. Signed media links expire after 48 hours and are created immediately before container creation. The database stores opaque job/media IDs, with no signed URLs in ordinary output. Confirmed publication removes the staging file. Failed/pending/unresolved staged files remain for diagnosis and reconciliation; manual retention cleanup is an operator responsibility in this release. Protect these files as source media.

post/resume create a REELS container, query readiness and publish its saved creation_id. The CLI polls processing every minute for up to five minutes. --wait-seconds 0 performs one attempt. State persists before external writes. A successful response is read back for permalink and REELS product type. Repeat post returns the saved receipt. A provider readback failure leaves verification_pending for explicit resume.

## 40 percent rolling publication policy

Read content_publishing_limit with fields quota_usage,config. Set cap = floor(quota_total * 40 / 100), using the provider's 24-hour rolling quota. A reported total of 100 yields 40; 50 yields 20. Missing/malformed limits or a different quota window stop publication. The service checks at preparation, reserves a slot before container creation under the account lock, and rechecks immediately before publishing. Usage is max(provider-reported usage, locally confirmed publications in the last 24 hours) plus pending/uncertain reservations. This conservatively accounts for activity by other API tools and uncertain outcomes. It can temporarily double-count provider-visible posts whose response was lost, favoring duplicate/cap protection. No midnight reset or scheduler is used. HTTP/Graph throttling errors stop the operation separately.

Unknown creation or publication outcomes hold their reservations. Resume reads the existing container; it never blindly repeats a publish call. PUBLISHED without a media ID becomes published_needs_receipt, blocking duplicates. A human who matched the approved clip to an actual Reel can supply its ID and evidence.

```sh
python scripts/instagram_publish.py reconcile-receipt --account-id ACCOUNT --job-id JOB --media-id MEDIA --evidence HUMAN_MATCH_EVIDENCE
```

The server checks the ID against up to 1,000 recent media entries on that account and records the evidence without creating a post. A missing/ambiguous receipt remains blocked for investigation. Uncertain creation with no container ID cannot automatically recover; retain the job and inspect Meta's account/activity before any operator database repair. Definite ERROR/EXPIRED container states release the reservation. This release preserves those failed jobs and requires operator investigation before replacing a container.

## Verification

78 offline regressions pass, including cap boundaries, missing quotas, reservations, account/owner isolation, lock contention, OAuth replay/account mismatch/cancellation, approval hashes, media tampering, duplicates, uncertain writes, expiry, receipt reconciliation, authenticated service requests and signed/range media serving. Real encrypted-vault round-trip passes in .local/publishing-env. Synthetic ffmpeg files passed 128 kbps preflight and failed at 192 kbps. The normal Fulcrum renderer with export_profile instagram also passed (measured AAC bitrate 127581 bps). No live login, upload, publication, token refresh/revocation or supported API-version acceptance has been performed against Meta. Authorize one concrete live Reel once HTTPS hosting and app credentials are configured.

References checked 2026-11-16 are [Meta publishing](https://developers.facebook.com/documentation/instagram-platform/content-publishing), [Meta Login](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/business-login), [publishing quota](https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/content_publishing_limit), and [Meta's Postman Reel specification](https://www.postman.com/meta/instagram/folder/830j7my/reels-publishing).
