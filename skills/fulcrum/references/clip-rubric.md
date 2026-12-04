# Clip rubric

How to find the moments worth clipping in a transcript, score them and trim them. Score every
candidate; don't trust a first impression.

## Hard gates

Fail any one and the candidate is out, however good the line.

1. **The first sentence works with no context.** No "that", "he", "like I said", "so the second
   thing" pointing at something the viewer never saw. Start later if you have to.
2. **One complete idea.** It resolves, or stops on a deliberate cliffhanger at a natural beat.
3. **Length within limits** (below).
4. **No intro, outro, sponsor read, housekeeping or long crosstalk.**

## Score (0 to 100)

| Criterion | Points | What earns them |
|---|---|---|
| Hook | 25 | The first 3 seconds hold the most surprising, contrarian, high-stakes or specific line. It opens a question. |
| Stands alone | 20 | A stranger gets who, what and why without the episode. |
| Payoff or turn | 20 | A reveal, punchline, reversal, concrete takeaway or emotional peak before the end. |
| Emotion and energy | 15 | Laughter, conviction, disagreement, a vivid story, a voice that rises. |
| Specifics | 10 | Numbers, names, a concrete example, a small story with stakes. |
| Ending | 10 | Ends on a strong last line with no trailing filler; makes people watch again. |

- **70 and up:** ship.
- **55 to 69:** show the user as "maybe".
- **Below 55:** drop.

## Lengths

| | Length |
|---|---|
| Default target | 25 to 45 s |
| Allowed | 15 to 60 s |
| Story or explainer scoring 85+ | up to 90 s, if the payoff lands after 45 s |
| YouTube clip expected to receive a Content ID claim | 60 s at most; longer Shorts with a claim may be blocked |
| Hard limits | YouTube Shorts 3 min, TikTok through the API 3 min for everyone, Reels 15 min |

Over 40 seconds: put a turn or a new question around 15 and 30 seconds so people stay.

## Where to start and end

- **Start on the strongest line.** Speakers warm up ("I think one of the things that's been
  interesting is..."). Cut the warm-up when the clip still makes sense without it; if it doesn't,
  keep it short and let the on-screen hook carry the first seconds.
- **Don't repeat the hook.** If the hook text says "The backup saved our deadline", the first
  spoken line shouldn't say the same words a second later.
- **End on the last strong sentence.** Drop "so yeah", "anyway", "and that's kind of it".
- **Snap to word edges.** Use the word timings in `transcript.json`; never cut mid-word.

## The hook text

The on-screen line for the first 3 seconds.

- 3 to 8 words, the clip's promise or tension in plain words.
- Specific beats clever: "One checklist prevented three release failures" beats "This blew my mind".
- True to the clip. No bait the clip doesn't pay off, no words the speaker didn't mean.

## Spread across a batch

- No overlapping clips.
- Clips from across the whole video, not all from the first ten minutes.
- One clip per sub-topic unless both score 85+.

## Illustrative examples

These are fictional editorial situations, not measured performance or source quotes.

| Candidate | Decision | Why |
|---|---|---|
| A team explains how one checklist prevented three release failures | Consider | Specific stakes, a standalone explanation and a concrete payoff |
| A customer describes an unexpected result and explains the cause | Consider | Clear setup, turn and ending; verify delivery against the audio/video |
| An explanation begins "As I said earlier, that was the second reason" | Reject or move the start | Requires missing context |
| A story ends before the promised result | Reject or extend within the requested scope | Missing payoff |

For a runnable technical example, use `examples/synthetic/run_example.py`. The
test-pattern/tone fixture verifies rendering and targeting, not editorial quality.
