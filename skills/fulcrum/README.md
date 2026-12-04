# Fulcrum

Fulcrum by **OragurAI** turns video and podcasts into captioned vertical shorts.
It combines context-assisted local transcription, cloud refinement, researched
clip selection, exact source targeting, stable captions, censorship and human
verification. Delivery can be a file, Instagram, YouTube, or both platforms.

## Version and verification

This collection packages **1.7.0**, the last human-verified release from
[OragurAI/Fulcrum](https://github.com/OragurAI/Fulcrum), source commit
[`5eccf56`](https://github.com/OragurAI/Fulcrum/commit/5eccf56108c7f7ac7851a577a7aa73e42d3493fa).
Runtime scripts, reference policy and bundled fonts retain that release's bytes.
Collection-specific README, diagram, package notices and ignore rules are added
here; local models, credentials, jobs, production/test videos and legacy demo
media are excluded.

**111 automated regressions passed** for the release. Human verification passed
exact clipping and selection reasoning, stable caption timing/layout, and the
1.7.0 test of one censored word, three consecutive censored words and a targeted
five-second blur. Acceptance belongs to those reviewed artifacts; new videos
still need their own human verification. Live Instagram/YouTube connection and
posting acceptance remain pending configured accounts and an authorized test.

## Install and use

Copy this entire folder into your workspace as `.agents/skills/fulcrum`, including
`LICENSE`, `LICENSE-MIT`, `fonts/` and `THIRD_PARTY_NOTICES.md`. Follow [SKILL.md](SKILL.md) as the
entry point. Commands below run from the installed skill folder.

The renderer needs Python 3.8+, ffmpeg/ffprobe on PATH and Pillow. Transcription
uses a compatible isolated Python environment, faster-whisper, supplied small.en
weights and Deepgram Nova-3. Supply the local model directory explicitly; models
are not bundled or silently downloaded. Forced caption alignment additionally
needs the supplied offline English alignment model and compatible runtime.

```bash
python -m pip install pillow
python scripts/check_setup.py
```

Provide the source file, relevant metadata/user context and any requested clip
intervals. For a fixed interval the skill preserves exact bounds; for discovery,
it researches candidates and supplies light reasoning. AI review uses the user's
selected cutoff (current profile: 0.80), which is not measured transcript accuracy.
The supervisor may inspect short targeted excerpts to resolve uncertainty.

Keep cloud keys in secure configuration and authorize a spending budget before
paid transcription. File delivery requires no social account. Posting requires
a configured destination and explicit approval of the exact file/account/text;
missing setup returns official API/client-credential links and instructions.
No scheduler is implemented.

## Workflow

![Fulcrum workflow from video intake through reviewed transcription, clipping, censorship, human verification and optional publishing](docs/fulcrum-flow.svg)

[Mermaid source](docs/fulcrum-flow.mmd)

Original words are aligned before redaction. One source-bound manifest drives
whole-mix audio muting, caption-word omission and optional source-frame masks.
Muting preserves duration and also silences background sound during the interval.
Masks run before reframing so the fit-background copy is censored too. Blurring
is human-triggered at final verification, or explicitly selected for a requested
test; no full semantic/nudity detector, OCR, automatic tracking or music separation
is included. New production caption jobs require a candidate-context censorship
check even with no lexical hits. A contextual problem may require rejecting a
clip rather than deleting a word.

## Detailed guides

| Area | Reference |
| --- | --- |
| Intake and resumable stages | [Intake](references/intake.md) |
| Local/cloud transcription and evidence review | [Verified transcription](references/verified-transcription.md) |
| Caption wording, alignment, stable layout and output QA | [Captioning](references/captioning.md) |
| Editorial dictionary, muting, omissions and manual masks | [Censorship](references/censorship.md) |
| Optional account setup and publishing | [Publishing](references/publishing.md) |
| Experimental opt-in terminology preparation | [Glossary](references/glossary.md) |

Synthetic examples generate their own test-pattern media. Source footage, private
review bundles, model weights, credentials and generated outputs remain local.
Only export the intended final video and redacted sidecars.

## License

OragurAI’s Fulcrum contributions in this repository are licensed under
[CC BY-NC-SA 4.0](LICENSE). Copyright © 2026 OragurAI.

The upstream code by Frank Heijdenrijk retains its [MIT license](LICENSE-MIT).
That notice also records the terms of the earlier Fulcrum release. The bundled
Poppins fonts retain the [SIL Open Font License 1.1](fonts/OFL-Poppins.txt).
See the [third-party notices](THIRD_PARTY_NOTICES.md).
