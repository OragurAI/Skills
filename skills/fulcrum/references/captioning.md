# Captioning — 1.3.0

Prepare captions after selecting/freezing clips, burn them in during the final
source-based encode, run output QA, then request human verification. Release
1.3.0 incorporates human-confirmed timing/highlighting and corrected single-line
layouts in clips 04 and 02. This is the default captioning workflow; new outputs
still require their own final review. Earlier human passes stay passed.

## Setup

Use a separate Python 3.12 environment for alignment. The tested alignment-only
profile uses CPU float32, eight threads, supplied English
`facebook/wav2vec2-base-960h` weights and WhisperX's alignment API. It neither loads
another Whisper ASR model nor installs/runs diarization. No driver changes needed.

```bash
python -m venv /path/to/caption-env
# Use that environment's Python for all following commands.
python -m pip install torch==2.5.1 torchaudio==2.5.1 --index-url https://download.pytorch.org/whl/cpu
python -m pip install transformers==4.48.3 numpy==1.26.4 pandas==2.2.3 nltk==3.9.1 pillow==13.0.0 ffmpeg-python==0.2.0
python -m pip install --no-deps whisperx==3.3.4
```

WhisperX is deliberately installed without its full ASR/diarization dependency
stack; this recipe supports alignment imports only, not its general ASR CLI.
Alignment runs offline with supplied safetensors/config/tokenizer files. Missing
weights stop; no silent downloads. Preserve model provenance and Apache-2.0
metadata, WhisperX's BSD-2-Clause terms and bundled Poppins's OFL notices.
The checkpoint's unused training-only `masked_spec_embed` initialization warning
was observed under eval-mode alignment; it is not a claim that training occurred.

Commands below run from the skill directory; ffmpeg/ffprobe must be on the process
PATH. Jobs and weights stay outside tracked code.

## Prepare and align

```bash
python scripts/prepare_captions.py init clips.json --workflow-job /path/to/verified-job --out /path/to/caption-job
python scripts/prepare_captions.py align --folder /path/to/caption-job/01 --source VIDEO --model-dir /path/to/wav2vec2-base-960h
```

Initialization binds source hash, final transcript/review, word IDs, relevant flags,
style/FPS and frozen source spans. Exact clips retain `[start,end)`; edited clips
must supply explicit ordered `source_spans`. Do not rebuild cuts from caption times.
The complete unresolved ledger is required; unlocated flags cannot be excluded.

Alignment retains every token and native estimates, preserves missing alignments
as unresolved, and does not establish wording truth. Unsupported/zero intervals
block word-highlight rendering. Scores remain uncalibrated. No forced nearest-word
interpolation or inheritance of old times after changing text.

## Text changes and style iteration

Use `correct --folder OLD --packet CORRECTION_JSON --out NEW` to version an explicit
source-ASR-supported text correction. The packet binds `input_sha256`, reviewer,
reason, uncalibrated confidence meeting the user's cutoff, and a source-ASR artifact
path/hash/quoted time window. Each edit has zero-based half-open `start_index` and
`end_index`, exact `original`, `replacement`, and source `context_start/context_end`.
The replacement must occur in the bound evidence quote. Context estimates only
guide realignment; replacement words have null acoustic times until realigned.
Keep the original input/timing, and disclose the correction as a candidate for human
review. ASR consensus is evidence, not a gold transcript or actual supervisor listening.

Use `restyle --folder OLD --style STYLE_JSON --out NEW` for layout-only revisions.
It reuses source-bound acoustic timing, preserving the prior timing fingerprint,
and creates a fresh review template. Style changes do not require another ASR or
alignment run. A complete style JSON replaces the previous style; update the job's
clip specification and bundle index to that version only after review.

## Review and readiness

Read `input.json`, `timing.json` and `review-template.json`. Supply an explicit
reviewer, basis, `text_accepted`, `timing_accepted`, `calibrated: false` and confidence
meeting the configured cutoff (current user choice 0.80, not an accuracy promise).
Every relevant flag needs an explained nonmaterial decision; material wording
needs correction/evidence before export. Do not bulk-clear the source's flags.

For a word partly outside a kept span, record `show` or `omit_fragment` with a
reason in `boundary_decisions`. A word refined entirely outside the clip requires
an explicit exclusion. Interior words cannot be dropped through this mechanism.
These decisions change captions only; never extend the source cut to fit text.

```bash
python scripts/prepare_captions.py review --folder /path/to/caption-job/01 --packet REVIEW_JSON
```

Approval writes a source-bound `bundle.json`, layout and derived SRT/VTT. It means
**ready to generate a human-review candidate**, not gold wording, human-verified
word timing or permission to publish. Human acceptance remains a separate field.
For a versioned correction/style folder, update that clip's `index.json` bundle
path explicitly; retain previous artifacts. Revalidate the index before rendering.

## Layout and render

The caption path measures painted bounds including stroke/shadow and separate-word
advance widths. It fits complete scheduled phrases to **one line**, choosing one
48–96 px font size for the entire clip (a higher floor can be set with
`caption_min_size`). Every phrase shares a fixed vertical baseline and horizontal
center; all words use baseline anchors rather than glyph-top anchors. Highlighting
changes color only. This prevents line-count jumps and apparent size/baseline changes.
Text that cannot fit at the readable floor stops export for a grouping/style decision;
it is never silently wrapped into a jumping block. Hooks share bounded geometry and cannot
collide with captions. The preset safe area is internal, not a guarantee about all
platform UI. No silent font substitutions. Preserve canonical text separately from
uppercase/display formatting.

Frame-based event schedules separate phrase visibility from active-word timing.
Short phrases are regrouped without dropping tokens; sub-frame words may have no
individually visible highlight and are reported. Overlap stays explicit; a phrase
that cannot be represented safely is blocked. Captions cannot cross deleted spans.

```bash
python scripts/make_shorts.py /path/to/caption-job/clips.json --caption-job /path/to/caption-job --out shorts/
python scripts/caption_qa.py --job /path/to/caption-job --out shorts/
```

The final ffmpeg pass combines framing, original-source cuts, captions and bounded
audio processing. `--only 02` retains compatible captioned entries in the manifest;
stale entries require a fresh output folder or full reviewed rerender.
`--no-captions` remains a separate exact-range review route. Legacy transcript
rendering remains for compatibility/synthetic fixtures; it does not bypass the
clip-caption readiness contract in this workflow.

QA checks actual decode/duration, complete planned token coverage, all painted
bounds and representative decoded overlay pixels at scheduled frames. Versioned
QA reports survive reruns. Source-correspondence checks and targeted frame/audio
review complement this; overlay pixel matching does not prove acoustic alignment.
Provide final MP4s/sidecars and exception notes for human verification. Never mark
1.3 caption tests human-passed based on the acceptance of earlier clean clips.

## 1.7.0 censorship handoff

Newly initialized caption jobs require a candidate censorship check before render.
Align and review original wording first, then follow [censorship](censorship.md).
The manifest omits selected IDs only in derived captions and exports redacted SRT/VTT.
Original bundles remain private. Timing stays fixed; omission barriers prevent
phrases from bridging a censored interval. Historical jobs may explicitly opt in.
