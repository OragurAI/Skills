# Intake in 1.4.0

Run with the configured Python interpreter (the same environment used for transcription).

```sh
python scripts/verified_workflow.py intake VIDEO --job JOB --model-dir MODEL --threshold 0.80
python scripts/verified_workflow.py context --job JOB --packet REVIEWED_CONTEXT.json
python scripts/verified_workflow.py resume --job JOB
```

The model directory defaults to FULCRUM_MODEL_DIR or the repository .local/models/faster-whisper-small.en path; --model-dir overrides it. The first command discovers ffmpeg/ffprobe through PATH unless explicitly supplied, probes media and validates supplied model files. Choose `--audio-stream INDEX` using the absolute ffprobe stream index when selection is ambiguous. English/undetermined single tracks remain supported. Multiple tracks require a unique English non-commentary candidate or explicit selection. Declared non-English tracks and delayed tracks stop before inference with an explanation. Delayed-track source-clock normalization remains future work. Existing jobs retain their previous first-track behavior.

Intake preserves the supplied `--context` JSON as evidence. The context packet and its review requirements are unchanged. Empty reviewed terminology is allowed. Missing editorial/style choices can wait until clip selection/rendering. No glossary generation or ranking change is included in 1.4.0.

New jobs publish initialization through a sibling staging directory renamed atomically to JOB. Context revisions and local transcription publish complete directories the same way, on the same filesystem. Each commit.json records the input/configuration fingerprint and output file hashes. Resume validates committed outputs before reuse. Raw partial results never become successful stages. Concurrent local/context writers use exclusive locks; on process termination, inspect the PID in the lock before removing a stale lock. Failed staging directories remain available for diagnosis. An interrupted uncommitted initialization can be retried into a fresh staging directory. Completed local results are reused without another inference. Legacy jobs retain their existing resume rules and are not silently migrated.

Local model/runtime initialization is checked before full audio decoding. CUDA auto fallback remains CPU float32. The selected stream is used for local audio, spot audio and cloud preparation. Caption preparation carries it into alignment and the renderer. For manually authored caption-free clip specs, copy the job audio_stream into style.audio_stream. Omitting it retains the historical first-track default.

intake-metrics.json records initialization wall time; stage-metrics.json records context/local stage wall time, including checks performed within those stages. Existing local manifests retain initialization/inference timings. These measurements exclude user wait, supervisor work and agent tokens. No time or accuracy uplift has been measured for 1.4.0 yet.

## Glossary extension in 1.4.2

Draft evidence-linked candidate terms from supplied metadata/materials; distinguish spelling evidence from relevance; target research and short spot checks; preview admissions and exclusions; use the local tokenizer separately from the cloud budget. Evaluate glossary accuracy on held-out audio with independently adjudicated terms and erroneous insertions before changing defaults.

The evidence glossary path is now available explicitly; see [the glossary guide](glossary.md). Existing defaults remain subject to the held-out evaluation requirement.
