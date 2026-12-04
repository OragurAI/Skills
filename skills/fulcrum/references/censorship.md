# Censorship: audio, captions and manual visual masks (1.7.0)

The final reviewed cloud transcript remains intact for research. Finalize now
writes a policy-hashed `censorship-scan.json` into its revision and research
handoff. Selected caption jobs receive a scoped occurrence scan and require a
candidate censorship review before rendering, including when there are no hits.
Historical jobs retain their old contract; explicitly prepare a manifest to
censor an older job. No cloud call or new model is needed for this stage.

## Review and prepare

Use `censorship-policy.json`: five English strong/moderate editorial groups are
automatically muted and omitted. Mild optional terms remain off; slurs, masked
spellings, threats and sensitive topic terms are contextual review signals.
Generic anatomy/identity/topic words are not automatically erased. This is an
editorial dictionary with source links and limits, not an official banned-word
list or exhaustive policy classifier. Match exact normalized tokens/phrases,
longest first; preserve occurrence IDs and original spellings. Inspect the
candidate's context, including clipped qualifiers, under the user's evidence
cutoff (currently 0.80, uncalibrated). Reject/reselect an unsuitable clip rather
than assuming a word edit resolves harmful meaning. There is no semantic model
inside the lexical scanner: the supervising agent supplies this review.

```bash
python scripts/prepare_redactions.py template --bundle JOB/05/bundle.json --out review.json
python scripts/prepare_redactions.py prepare --bundle JOB/05/bundle.json --decisions review.json --source SOURCE.mp4 --out JOB/redactions-05
```

Complete the template's `context_review` reviewer, basis, confidence and accepted
fields after reviewing every listed contextual rule. Resolve contextual
`occurrences` individually with `keep` or `mute_and_omit` plus a reason. Automatic
editorial hits need no occurrence override; a justified override can keep one.
Output title/description/hook lexical hits require revision/reapproval or explicit
`metadata_review: {"keep": true, "reason": "..."}`. Review visible source text
manually; no OCR is implemented.

For a custom word or consecutive phrase, add an entry to `selections`:

```json
{"word_ids": ["w000010", "w000011", "w000012"], "reason": "Requested three-word omission"}
```

Align and approve the **original** wording first. Select actual ordered word IDs,
not guessed times or substring matches. Untargeted overlapping speech blocks
preparation unless the occurrence explicitly accepts `allow_overlapping_speech`;
whole-mix muting also affects that speech. Missing/zero times require alignment
and review. Inspect only short targeted source excerpts to resolve doubtful edges.

Preparation atomically commits a revision with input/configuration/output hashes.
Identical inputs resume after receipt verification. Source, original caption
bundle, alignment, spans, decisions, policy and source dimensions are bound;
changed inputs require a new revision. Preserve old outputs and receipts.
`current.json` points to the committed manifest, which is passed explicitly below.

## Human-triggered visual redaction

Current QA decodes the entire file technically and samples visuals. It does not
perform a full semantic/nudity scan. At final verification a human can flag a
region/time range, then the agent regenerates only that clip from the source.
For a requested test the agent may choose a benign region. If a full semantic
scan is added later, include nudity checks there; no nudity model is added now.

Add a static source-frame mask to `visual_masks`:

```json
{"source_start": 2555.84, "source_end": 2560.84, "box": [210, 0, 320, 270], "method": "blur", "reason": "User-flagged region"}
```

Coordinates are integer x/y/width/height in the oriented original frame; times
are original source seconds, with an exclusive end. Methods are `blur` (Gaussian,
sigma 35) or `opaque` (black). Apply masks before reframing and fit-background
duplication, so no uncensored duplicate survives there. Covers/contact sheets
come from the edited output. Use multiple bounded masks for changed positions;
automatic object tracking is not implemented. Check shot changes and the mask's
full duration. Blurring alone does not establish platform acceptability.

## Render, QA and handoff

```bash
python scripts/make_shorts.py JOB/clips.json --caption-job JOB --redactions JOB/redactions-05/revision-HASH/manifest.json --only 05 --out OUTPUT
python scripts/caption_qa.py --job JOB --out OUTPUT
python scripts/redaction_qa.py --job JOB --out OUTPUT
```

Repeat `--redactions` for multiple clips. An empty-edit manifest still records the
required contextual check. Final rendering uses the source and one video encode.
Audio is **whole-mix mute**, not a cut: keep duration and both channel clocks.
Guard padding uses available gaps without consuming neighboring aligned words;
short gain ramps stay outside target word intervals. Sample-based gain follows
loudness normalization to prevent filter ringing from reintroducing speech.
Encoded AAC can retain tiny transition residue, so verify the output. Music,
ambience and overlapping speech inside a mute are also silenced. Independent
stems and source separation are deferred; background preservation is explicitly
false, never inferred from stereo channels.

The same manifest removes target IDs from burned captions, SRT and VTT, without
shifting remaining times. Regroup at omission barriers using the stable one-line,
whole-clip font and baseline. Completely omitted phrases leave a blank caption
interval. Internal original/review/manifest bundles remain in the private job;
the output folder contains the MP4, redacted sidecars and derived QA/layout/cover
artifacts. Never ship the private job as a public caption package.

Caption QA checks full decode/duration, retained token coverage and sampled
burned overlays. Censorship QA checks complete aligned word intervals for encoded
audio leakage, uncensored source-audio anchors, exact derived sidecars and sampled
source-bound mask rendering. These are transport/regression checks, not measured
word-boundary accuracy or semantic compliance. A very short/featureless mask may
need explicit manual review rather than an automatic pass. Human verification
is pending for every new output. Changed files invalidate publishing approval
through the existing file hashes; connection alone never authorizes upload.

## Accepted 1.7.0 test — 2026-11-19

The user passed the 56-second clip 05 output: appendix omitted/muted, poor judges
of omitted/muted, and upper-left books blurred at 11-16 seconds. A separate
`fulcrum.human-review.v1` receipt binds the accepted MP4/SRT/VTT, original caption
bundle and redaction manifest hashes. Raw preparation and automated QA records
retain their historical generation status; the later receipt and output manifest
record the human pass. Keep future jobs pending until their own explicit review.
Human acceptance never authorizes publishing by itself.
