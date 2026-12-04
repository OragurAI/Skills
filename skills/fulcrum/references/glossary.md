# Evidence glossary in 1.4.2

Use `--glossary-mode evidence` on a new intake job to test the new path. Legacy remains the default until held-out acoustic evaluation supports changing it. Existing job settings and prompts remain frozen.

```sh
python scripts/verified_workflow.py intake VIDEO --job JOB --threshold 0.80 --glossary-mode evidence
python scripts/verified_workflow.py glossary-draft --job JOB
python scripts/verified_workflow.py context --job JOB --packet REVIEWED_CONTEXT.json
python scripts/verified_workflow.py glossary-preview --job JOB
python scripts/verified_workflow.py resume --job JOB
```

The context-template.json includes immutable intake fingerprints, JSON pointer locators into metadata/user context and an empty candidate list. glossary-draft prints the same material inventory without inference. Codex reads those materials, identifies plausible names, titles and technical terms, and fills the packet. Absent semantic titles or descriptions provide no candidate evidence. Supplied transcripts are unverified references. Treat their wording as a hypothesis, including when multiple ASR sources agree.

For each candidate, preserve the existing review item fields (unique id, kind term, material, scope, status, confidence, calibrated false, reviewer, reason, conflicts_resolved and evidence). Canonical spelling evidence may cite a checked primary reference. Add relevance citations and judgment fields using this shape.

```json
{
  "relevance": [{"path": "/user_context/title", "quote": "Henry Longfellow"}],
  "relevance_reason": "The supplied title identifies this speaker or subject.",
  "entity_id": "longfellow",
  "relevance_score": 0.9,
  "confusion_risk": 0.8,
  "evidence_quality": 0.9,
  "conflicting_variants": [],
  "conflict_resolution": ""
}
```

The quote must occur exactly at the cited locator. This proves provenance; Codex must judge whether it supports relevance. A title alone does not establish that exact words were spoken. Keep uncertain/rejected candidates and variants in the packet. Resolve variants explicitly before approval. Different approved spellings sharing one entity_id are both excluded. Terms without a valid intake relevance citation are excluded even with a canonical reference. Normal threshold/evidence checks still apply. A complete empty glossary requires empty_reason. No minimum term count applies.

Research only uncertain identities whose resolution could change admission. Use checked primary sources for spelling. Timestamped disagreements can justify a targeted 5–7 second spot check under existing observation rules. Record the modalities actually inspected and preserve speech wording independently of canonical spelling. Avoid exhaustive searches or watching the entire source.

The experimental rank is the sum of supervisor relevance_score, confusion_risk and evidence_quality (each 0–1), with item ID as deterministic tie breaker. These are judgments and require held-out evaluation. Deduplicate case-insensitively. glossary-preview uses the supplied local tokenizer, with the same comma-separated hotwords and 223-token small.en budget as inference. It loads tokenizer data only. It records included terms, budget omissions, evidence exclusions, source, device and stream in an atomic version under glossary-previews. It does not initialize the ASR model or consume cloud credit. The actual local run recomputes fitting and records omissions in its manifest.

For subsequent cloud review terms, relevance can cite /metadata/local_transcript with an exact quote from local/raw.json text. Intake locators remain valid. Local review can revoke intake terms using the existing entity_id mechanism. Cloud admission revalidates relevance and canonical evidence, then applies its independent conservative 500-byte bound. Raw transcripts are preserved. Research validity is not acoustic verification.

Validation includes offline gates and normal job handoffs. No new full recording benchmark, blind human adjudication or measured accuracy improvement is claimed. Before changing defaults, freeze a new recording and adjudicated target/ordinary-speech spans independently of glossary preparation. Compare legacy and evidence intake under identical model/decoder conditions; score useful term recovery, wrong insertions, negations, preparation time and tokens where available.
