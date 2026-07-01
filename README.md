READ THIS

A backend API that classifies submitted text as human-written or AI-generated, returns a confidence score, surfaces a plain-language transparency label, and handles creator appeals. Built as a plug-in service for creative platforms (writing, music, art) that want to give audiences attribution context without policing creativity.


## Architecture

Text enters `POST /submit`, passes rate limiting, runs through both detection signals (in parallel conceptually stylometry first since it needs no network call and then Groq), scores are combined via a weighted average, mapped to a transparency label, written to SQLite, and returned.

Appeals enter `POST /appeal`, validate the `content_id` exists, log the appeal linked to the original decision, flip the decision's status to `under_review`, and return confirmation. No automated re-classification occurs — a human reviewer on the platform side makes the final call.

**used ai to format into vscode from diagram**

```
Client → POST /submit → Rate Limiter
                            │
              ┌─────────────┴──────────────┐
              ▼                             ▼
    Signal 1: Groq LLM           Signal 2: Stylometric
    llama-3.3-70b                (pure Python)
    → llm_score (0–1)            → style_score (0–1)
              │                             │
              └─────────────┬──────────────┘
                             ▼
                   Confidence Scorer
                   combined = llm×0.6 + style×0.4
                             │
                             ▼
                   Label Generator
                   ≥0.70 → AI / ≤0.30 → Human / else → Uncertain
                             │
                             ▼
                   Audit Logger (SQLite)
                             │
                             ▼
                   JSON Response → Client

Appeal flow:
Client → POST /appeal → validate content_id
                            │
                   Update status = under_review
                            │
                   Log appeal to appeals table
                            │
                   JSON confirmation → Client
```

---

### Signal 1: Groq LLM Classifier

**What it measures:**  semantic and stylistic coherence. The model returns a label (`ai`/`human`/`uncertain`), a confidence level, and a rationale.

**Why:** LLMs are good at recognizing their own output which usually contains overly balanced phrasing, hedging language, absence of specific lived detail, and predictable structure are patterns the model has seen extensively. This gives us a semantic signal that no amount of statistical math can replicate.

**Score conversion:** If the model says `label: "human", confidence: 0.85`, its 85% sure it's human, or 15% AI.

**Blind spots:** Self-reported confidence is not calibrated against a ground truth. A clean, precise human writer can look AI-like to the model. An AI explicitly prompted to write messily may fool it. It could never be perfect for this reason.

---

### Signal 2: Stylometric Heuristics

**What it measures:** Four structural statistics computed in pure Python:

| Metric | AI pattern | Human pattern |
| Sentence-length variance | Low (uniform) | High (bursty) |
| Type-token ratio | Lower (averaged vocab) | Higher (idiosyncratic) |
| Expressive punctuation density | Low (conservative) | Higher (dashes, ellipses, etc.) |
| Average word length | Longer (formal) | Shorter (casual) |

**Why:** These capture *structure*, not *meaning* completely independent of Signal 1. When both signals agree, the combined evidence is much stronger than either alone. When they disagree, that disagreement itself is informative (and pushes the score into the uncertain band).

**Blind spots:** Short texts (< 80 words) don't have enough data for variance-based stats to be reliable. TTR especially is meaningless at 40 words because almost every word appears once. The system neutralizes TTR for short samples and down-weights stylometry overall (10% weight vs. 40%) when word count is under 50.

---

## Confidence Scoring

### Formula

```
combined_score = (llm_score × 0.60) + (style_score × 0.40)
```

For short texts (< 50 words):
```
combined_score = (llm_score × 0.90) + (style_score × 0.10)
```

Groq is weighted higher because it captures semantic meaning holistically. Stylometry is a structural sanity-check — useful for corroboration, but unreliable alone on short samples.

### Thresholds

| Score range | Result |
|---|---|
| ≥ 0.70 | `ai` |
| ≤ 0.30 | `human` |
| 0.31 – 0.69 | `uncertain` |

The uncertain band is deliberately wide. The cost of a false accusation against a human creator is higher than the cost of an uncertain label, so ambiguous cases should not be pushed into a false high-confidence result.

### Example submissions showing meaningful score variation

**High-confidence AI (0.89):**
> "Artificial intelligence represents a transformative paradigm shift in modern society. It is important to note that while the benefits of AI are numerous, it is equally essential to consider the ethical implications. Furthermore, stakeholders across various sectors must collaborate to ensure responsible deployment."

```json
{
  "result": "ai",
  "confidence": 0.8885,
  "signals": {
    "llm": { "score": 0.9, "label": "ai" },
    "stylometric": { "score": 0.785 }
  }
}
```

**Low-confidence / human (0.27):**
> "ok so i finally tried that new ramen place downtown and honestly? underwhelming. the broth was fine but they put WAY too much sodium in it and i was thirsty for like three hours after."

```json
{
  "result": "human",
  "confidence": 0.2736,
  "signals": {
    "llm": { "score": 0.1, "label": "human" },
    "stylometric": { "score": 0.534 }
  }
}
```

The 0.62 difference between these two scores (0.89 vs 0.27) shows the system produces genuine variation across the full range — it is not clustering near 0.5.

---

## Transparency Labels

These are the exact strings the system returns and a platform would display to readers. Three variants, no others.

### Variant A — High-confidence AI (`combined_score >= 0.70`)

```
⚠️ AI-Generated Content
Our analysis suggests this content was likely created with AI assistance (confidence: {score}%).
This label is based on automated signals and may not be perfectly accurate.
The creator may appeal this classification if they believe it is incorrect.
```

### Variant B — High-confidence Human (`combined_score <= 0.30`)

```
✅ Human-Created Content
Our analysis suggests this content was created by a human author (confidence: {score}%).
This label is based on automated signals and may not be perfectly accurate.
```

### Variant C — Uncertain (`0.30 < combined_score < 0.70`)

```
❓ Origin Unclear
Our automated signals returned mixed results and could not confidently determine
whether this content was human-written or AI-generated (signal agreement: {score}%).
This does not imply AI use. If you are the creator, you may submit an appeal
to provide context.
```

`{score}` is replaced at runtime with `round(combined_score * 100, 1)` — e.g., `82.3%`.

---

## Appeals Workflow

**Who can appeal:** Any submitter who knows their `content_id` (returned at submission time). In production this would require authentication.

**What they submit:**
```json
{
  "content_id": "uuid",
  "creator_reasoning": "free text, max 1000 characters"
}
```

**What the system does:**
1. Validates `content_id` exists
2. Blocks duplicate appeals (returns 409 if already under review)
3. Writes an appeal record to the `appeals` table linked by `content_id`
4. Flips the decision's `status` to `under_review`
5. Returns confirmation with `appeal_id`

**What a reviewer sees in `GET /log`:**
```json
{
  "content_id": "61b2ae94-789f-46ee-8ec2-d2a815ca2c99",
  "result": "ai",
  "confidence": 0.7893,
  "status": "under_review",
  "llm_score": 0.8,
  "style_score": 0.693,
  "appeal": {
    "appeal_id": "...",
    "reason": "I wrote this myself. I am a non-native English speaker and my writing style may appear more formal than typical.",
    "appealed_at": "2026-06-30T22:31:00Z",
    "appeal_status": "pending"
  }
}
```

Automated re-classification is intentionally not implemented. The system flags for human review — it does not override its own decision based on a creator's appeal.

---

## Rate Limiting

**Limits:** 10 requests per minute, 100 requests per day, per IP address.

**Reasoning:**
- **10/minute:** A human submitting their own creative work one piece at a time will never approach this. It stops burst scripting (e.g., someone running a loop to flood the audit log or exhaust the Groq free-tier quota).
- **100/day:** Generous for a real user (that's a lot of creative work in one day), but low enough to protect against sustained automated abuse and Groq API quota exhaustion.

**Evidence — rate limit test (12 rapid requests, limit is 10/minute):**

```
200
200
200
200
200
200
200
200
200
200
429
429
```

Requests 1–10 succeed. Requests 11–12 return `429 Too Many Requests`.

---

## Audit Log

Every attribution decision is written to SQLite with the following fields. Appeals are stored in a linked `appeals` table and joined into the log response.

Sample output from `GET /log` (3 entries):

```json
{
  "count": 5,
  "entries": [
    {
      "content_id": "5e80f447-fafa-4ca9-92cf-83640869d637",
      "creator_id": "test-user-5",
      "timestamp": "2026-06-30T22:25:46Z",
      "result": "ai",
      "combined_score": 0.7802,
      "llm_score": 0.8,
      "style_score": 0.6022,
      "llm_rationale": "The text exhibits a balanced and neutral tone with structured presentation of opposing viewpoints.",
      "status": "classified",
      "short_text_warning": true,
      "appeal": null
    },
    {
      "content_id": "61b2ae94-789f-46ee-8ec2-d2a815ca2c99",
      "creator_id": "test-user-4",
      "timestamp": "2026-06-30T22:25:17Z",
      "result": "ai",
      "combined_score": 0.7893,
      "llm_score": 0.8,
      "style_score": 0.693,
      "llm_rationale": "Highly formal and structured tone, balanced sentence rhythm, absence of personal perspective.",
      "status": "under_review",
      "short_text_warning": true,
      "appeal": {
        "appeal_id": "abc-123",
        "reason": "I wrote this myself. I am a non-native English speaker and my writing style may appear more formal than typical.",
        "appealed_at": "2026-06-30T22:31:00Z",
        "appeal_status": "pending"
      }
    },
    {
      "content_id": "f552ae6c-18c0-4260-b27e-97d50601c3bd",
      "creator_id": "test-user-3",
      "timestamp": "2026-06-30T22:24:59Z",
      "result": "human",
      "combined_score": 0.2736,
      "llm_score": 0.1,
      "style_score": 0.534,
      "llm_rationale": "Informal language, personal opinions, specific lived-experience details.",
      "status": "classified",
      "short_text_warning": false,
      "appeal": null
    }
  ]
}
```

---

## Known Limitations

### Non-native English speakers writing formally
A human writer whose second language is English, writing carefully with simple vocabulary and consistent sentence structure, will score as AI-like on both signals. Stylometry sees low variance and low expressive punctuation. Groq sees formal, even phrasing without idiosyncrasy. This is a fundamental limitation of both approaches, neither signal has access to who the person *is*, only what the text *looks like*. The wide uncertain band and always-available appeal path are the only mitigations, and they only work if the creator knows to use them.

### Very short texts
Haiku, micro-fiction, two-sentence social captions. Stylometric variance stats are meaningless with 2–3 sentences, you can't measure variance from 3 data points. The system down-weights stylometry for short texts and flags a `short_text_warning`, but the combined score then rests almost entirely on Groq's judgment of a very small sample. Groq itself notes uncertainty on short samples, so scores tend toward 0.5 and land in the uncertain band — which is the honest answer, but not a useful one for the platform.

### What I would change for real deployment
The current thresholds (0.30 / 0.70) were chosen based on intuition and spot-testing against a handful of examples. A production system would need a labeled dataset of known-human and known-AI texts to calibrate these thresholds against recall/precision curves. The weights (60/40) would also need empirical validation, right now they reflect a reasonable prior about which signal is more reliable, but that prior hasn't been tested against ground truth.

---

## Spec Reflection

**One way the spec helped:** Writing out the exact label text verbatim in `planning.md` before writing any code meant the label strings in `app.py` were copied directly from the spec, not invented during implementation. This prevented the common failure mode of writing code that produces *a* label rather than *the* label the system was designed to show.

**One way the implementation diverged:** The spec assumed stylometric TTR (type-token ratio) would be a reliable signal across all text lengths. In practice, any text under ~80 words has TTR near 1.0 by definition — almost every word appears once in a short sample, making the metric meaningless. The implementation neutralizes TTR for short texts and adds a broader short-text weight adjustment that wasn't in the original spec. This was discovered during Milestone 4 testing when all short samples were scoring TTR = 0.0 (maximum human-like), regardless of their actual origin.

---

## AI Usage

**Instance 1 — Flask app skeleton and Groq signal:**
I provided the detection signals section of `planning.md` and the architecture diagram and asked for a Flask app skeleton with `POST /submit` and a `groq_classifier.py` module. The generated code used the `groq` SDK package. I revised it to use `requests` directly instead, since the `groq` SDK wasn't available in the development environment and `requests` is universally available. I also revised the score inversion logic — the initial output didn't handle the `label: "human"` case correctly, treating human-labeled output as high AI-likelihood rather than inverting it.

**Instance 2 — Stylometric signal:**
I provided the stylometric sub-metrics from the spec (sentence variance, TTR, punctuation density, word length) and asked for a `stylometric.py` module with a normalized output for each. The generated thresholds for TTR were set for long documents (40th–75th percentile range), which caused all short test texts to return TTR = 0. I debugged this by printing sub-scores for each test input, identified TTR as the broken metric, and rewrote the function to neutralize it for texts under 80 words and adjust the sliding-window thresholds based on observed output ranges.

---

## Running Locally

```bash
git clone <your-repo-url>
cd provenance-guard
pip install flask flask-limiter requests

export GROQ_API_KEY=gsk_your_key_here

PORT=5001 python app.py
```

### Endpoints
post `/submit` 
post `/appeal`
get `/log` 
get `/status/<content_id>` 

### Example 

```bash
curl -s -X POST http://localhost:5001/submit \
  -H "Content-Type: application/json" \
  -d '{"text": "Your text here.", "creator_id": "your-id"}' | python -m json.tool
```

```bash
curl -s -X POST http://localhost:5001/appeal \
  -H "Content-Type: application/json" \
  -d '{"content_id": "paste-content-id-here", "creator_reasoning": "I wrote this myself."}' | python -m json.tool
```