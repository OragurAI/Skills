# YouTube upload provider in 1.6.0

Use [the publishing guide](publishing.md) for file/Instagram/YouTube/both selection and the required setup response. Instagram remains independently available. Live Google authorization/upload is pending deployment configuration.

## Channel connection

Google OAuth Web authorization uses PKCE and a single-use ten-minute state bound to owner/provider/expected channel. The Google callback is /oauth/google/callback. youtube.upload permits uploads; youtube.readonly permits authenticated channel identification and upload readback. Server-side access/refresh tokens, PKCE verifier and resumable session URIs are encrypted with owner/provider/channel-bound keys. Existing Instagram credentials keep their original decryptable format. OAuth state is consumed before token exchange to prevent replay.

Call channels.list(mine=true) and require exactly one channel. Display actual ID/title. A requested account mismatch, missing channel, multiple channels or a second active YouTube channel blocks activation. Reconnect and select the intended channel, including Brand Accounts, using Google's authorization flow. Merely passing a different CLI channel ID cannot redirect an upload.

Refresh occurs in the foreground when necessary; an omitted replacement refresh token preserves the existing token. Rejected refresh grants return reconnection/setup guidance. External consent in Testing can produce seven-day refresh-token lifetimes. Disconnect first disables local work and attempts Google revocation; on failure, revocation_pending retains encrypted credentials so repeating disconnect can finish. Successful revocation deletes the credential. Google revocation may affect other grants associated with that client/account; show this effect before user-authorized disconnect.

## Artifact and metadata

The Shorts path accepts an existing MP4 H.264 export, square/vertical and at most 180 seconds, within this service's 1 GB limit. It reuses compatible accepted files without re-encoding. The file stays on the Fulcrum machine. The private server stages bytes directly for authenticated upload; no public Meta-style video URL is required.

Example metadata follows. categoryId must be appropriate for the video. Declare audience/synthetic-media facts where applicable and supplied by the user. Omitted declarations remain omitted, and are not treated as confirmed negatives. This initial adapter accepts snippet/status plus notification choice, without scheduled publication or paid-placement metadata. Videos requiring unsupported metadata should use file delivery/manual Studio handling until that field is implemented.

```json
{
  "snippet": {
    "title": "Approved title",
    "description": "Approved description",
    "categoryId": "22"
  },
  "status": {
    "privacyStatus": "private",
    "selfDeclaredMadeForKids": false
  },
  "notifySubscribers": false
}
```

An omitted privacy setting defaults to private, and subscriber notification defaults to false; both defaults are visible in the returned approval-bound metadata. User-selected public/unlisted visibility is supported. Approval binds provider, owner/channel, stable clip ID, media hash, metadata and human/QA review reference. Source/caption/visibility changes cannot reuse approval. Duplicate clip IDs or identical file hashes within a channel are refused unless the existing intent matches. An explicit repost-intent workflow is deferred.

## Upload recovery and quotas

State moves prepared → approved → initiating_upload → uploading → processing → completed. Persist the encrypted Google session URI before video bytes. Probe its acknowledged offset after interruption. A lost final response is recovered by probing that same session. Save the returned video ID, then verify channel, title, description, privacy and processing through videos.list. Receipt URLs are watch URLs; Shorts eligibility does not guarantee observed Shorts presentation. Definitive rejection becomes failed. Completion removes private server staging bytes while the local original remains available.

An uncertain session initiation without a saved URI stops for operator investigation. Expired sessions retain their job/debit and require receipt reconciliation before a new upload is considered. Never initiate a duplicate upload automatically after an uncertain result. For a human-matched receipt, use reconcile-receipt --provider youtube --account-id CHANNEL_ID --job-id JOB --media-id VIDEO_ID --evidence MATCH_EVIDENCE. This verifies channel/title/privacy and records evidence; resume performs readback without another upload.

The server debits floor(verified project limit * 0.40), shared across local channels/owners in that project. Upload initiations and one-unit read requests have separate counters. A configured upload total of 100 yields 40 per Pacific calendar day. Use the configured general one-unit read budget for channel/video reads. Date boundaries use America/Los_Angeles including DST, with tzdata available on Windows. Debits occur before requests and charged/unknown attempts remain counted. These are local service budgets; other tools using the same Google project can exhaust the actual provider quota earlier. API errors still stop work. Multiple server deployments need shared quota state/coordination before sharing a project.

## Storage compatibility and verification

Additive yt_accounts/yt_oauth/yt_jobs/yt_events/yt_quota tables use schema version 2. Existing Instagram tables remain usable and opening the Instagram store preserves newer schema versions. YouTube uses its own provider namespace for credentials, locks and unique publication identity. Shared routing initializes only the selected provider.

95 offline tests pass. They cover existing Instagram behavior, additive migration, channel mismatch/state reuse, credential namespaces, refresh preservation, resumable offsets and lost responses, expiry, quota boundaries/reset, approval/duplicate protection, manual reconciliation, file-only delivery and independent destinations. A smoke test using the actual Google OAuth library and encryption store generated PKCE and booted YouTube-only without Meta settings. No real Google token, channel, upload or provider processing result has been tested. Final acceptance requires a configured Google project/OAuth Web client, HTTPS callback and one user-approved private upload, followed by receipt reuse and Instagram regression checks.

Official references are [OAuth](https://developers.google.com/identity/protocols/oauth2/web-server), [upload API](https://developers.google.com/youtube/data/reference/rest/v3/videos/insert), [resumable protocol](https://developers.google.com/youtube/data/guides/using_resumable_upload_protocol), [quotas](https://developers.google.com/youtube/data/determine_quota_cost) and [Shorts eligibility](https://support.google.com/youtube/answer/15424877).
