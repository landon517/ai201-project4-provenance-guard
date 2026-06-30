# Provenance Guard — Planning

A single piece of submitted text travels through the system as follows:

1. **Client** sends text to `POST /submit`
2. **Flask app** receives the request and passes it through **Flask-Limiter**. If the caller has exceeded their rate limit the request is rejected.
3. **Signal 1 Groq LLM** receives the raw text and returns a human vs AI judgment plus its own confidence between 0 and 1 and a short reasoning. This captures whether the text reads as semantically/stylistically coherent in the way AI-generated text tends to.
4. **Signal 2 Stylometric** independently receives the same raw text and computes structural statistics: sentence-length variance, type-token ratio, punctuation density, average sentence complexity. It converts these into its own AI score.
5. **Confidence scorer** combines the two signal scores into one overall confidence score and determines the attribution result `ai`, `human`, or `uncertain`. 60% groq, 40% stylometry.
6. **Label generator** maps the combined score + result into one of three labels (high-confidence AI / high-confidence human / uncertain). 
7. **Audit logger** writes a record (content id, timestamp, both raw signal scores, combined score, result, label text) to the audit log (SQLite or JSON).
8. **Response** is returned to the client: content id, result, combined confidence, label text, and the individual signal scores (for transparency/debugging).

//for appeals
1. **Client** sends `POST /appeal` with a `content_id` and their written reasoning.
2. **Flask app** looks up the original audit record by `content_id`.
3. **Appeal logger** writes the appeal (content id, reasoning, timestamp) linked to the original decision, into the same audit log store.
4. **Status updater** flips that content's status to `"under_review"`.
5. **Response** confirms the new status back to the client.

A `GET /log` endpoint exists purely for inspection/grading — it returns the audit log (original decisions + linked appeals) so graders and platform operators can see the full decision history.

### Signal 1: LLM-based classification (Groq)
- **What it measures:** whether the text's voice, flow, idiosyncrasies, and overall feel match patterns the model associates with AI generation vs. human writing. The model is prompted to output a label, a confidence, and a short rationale.
- **Why it differs human vs. AI:** LLMs are well-calibrated to recognize their own kind of output, such as Overly balanced phrasing, lack of specific lived details, predictable structure.
- **Blind spot:** It's a single model's subjective judgment, not a measurement. It can be fooled by AI text that was explicitly prompted to sound human, and it can falsely flag clean, precise human writing editors. It also offers no insight into why beyond what it says in its rationale, and confidence is self-reported, not calibrated against ground truth.

### Signal 2: Stylometric heuristics (pure Python)
- **What it measures:** Quantifiable structural statistics: variance in sentence length, type-token ratio (vocabulary diversity), punctuation density, average sentence complexity (e.g., clauses per sentence, avg word length).
- **Why it differs human vs. AI:** AI-generated text tends toward statistical uniformity — sentences cluster around a similar length, vocabulary is "averaged" rather than idiosyncratic, punctuation usage is consistent and unsurprising. Human writing tends to be burstier: short fragments next to long run-ons, idiosyncratic punctuation, repeated pet words/phrases.
- **Blind spot:** Short samples (a few sentences) don't contain enough data for variance-based stats to be statistically meaningful — the same text might score very differently at 50 words vs. 500 words. It also can't detect *meaning* — a deliberately "randomized" AI output (e.g., prompted to vary sentence length) can fake the structural signature of human writing, and a very disciplined/minimalist human writer can look artificially uniform.

**Why these two together:** One is semantic (model judgment over meaning and voice), the other is structural (math over surface statistics). They can disagree, and that disagreement is informative — agreement in the same direction is much stronger evidence than either alone, and disagreement is itself a signal that the case is genuinely uncertain.

## 3. False Positive Trace

**Scenario:** A human writer submits a tightly edited, precise personal essay.

- Groq sees smooth, well-structured prose with even pacing and limited "noise" → leans AI, say 0.70 AI-likelihood.
- Stylometry sees low sentence-length variance (because the writer is just disciplined) and consistent punctuation → leans AI, say 0.60 AI-likelihood.
- Combined weighted score lands around ~0.65 — high enough to *suspect* AI involvement, but well short of confident.
- **This must not round up to "high-confidence AI."** The thresholds are deliberately set with a wide uncertain band so a 0.65 lands in **uncertain**, producing a label like "Signals are mixed; we can't confidently determine the origin of this content," rather than a false accusation.
- The creator sees the uncertain label, disagrees even with that level of suspicion, and calls `POST /appeal` with their reasoning ("I wrote every word myself, I just edit heavily"). The system logs the appeal against the original decision and flips status to `under_review`. A human moderator on the platform side (out of scope for this system) makes the final call.

This trace is why: (a) the uncertain band must be wide rather than narrow, (b) confidence scores and rationale are surfaced rather than hidden, and (c) the appeal path is always available regardless of which label was shown.

## 4. API Surface

| Endpoint | Method | Body | Returns |
| `/submit` | POST | `{ "text": "<content>" }` | `{ "content_id", "result", "confidence", "label", "signals": { "llm": {...}, "stylometric": {...} }, "status" }` |
| `/appeal` | POST | `{ "content_id", "reason" }` | `{ "content_id", "status": "under_review", "appeal_logged":true` |
| `/log` | GET | — | List of audit log entries (decisions + linked appeals) |
| `/status/<content_id>` | GET | — | `{ "content_id", "status", "result", "confidence", "label" }` |

Rate limiting (via Flask-Limiter) is applied to `/submit` specifically — see README for chosen limits and reasoning.
                         ┌─────────────────────────-┐
                         │        Client            │
                         └───────────┬──────────────┘
                                     │ POST /submit { "text": "..." }
                                     ▼
                         ┌─────────────────────────┐
                         │   Flask-Limiter check    │
                         │   (reject if over limit) │
                         └───────────┬──────────────┘
                                     │ raw text (passes limit check)
                       ┌─────────────┴──────────────┐
                       ▼                             ▼
          ┌─────────────────────┐       ┌─────────────────────────┐
          │  Signal 1: Groq LLM │       │  Signal 2: Stylometric   │
          │  llama-3.3-70b       │       │  heuristics (pure Python)│
          │  → JSON: label,      │       │  → style_score (0–1)     │
          │    confidence,       │       │  → sub_scores dict       │
          │    rationale         │       │                          │
          │  → llm_score (0–1)   │       │                          │
          └──────────┬───────────┘       └──────────────┬──────────┘
                     │ llm_score (float)                 │ style_score (float)
                     └───────────────┬───────────────────┘
                                     ▼
                         ┌─────────────────────────┐
                         │  Confidence Scorer        │
                         │  combined = llm*0.6       │
                         │           + style*0.4     │
                         │  → combined_score (0–1)   │
                         │  → result: ai/human/      │
                         │           uncertain       │
                         └───────────┬──────────────┘
                                     │ combined_score, result
                                     ▼
                         ┌─────────────────────────┐
                         │  Label Generator          │
                         │  ≥0.70 → Variant A (AI)  │
                         │  ≤0.30 → Variant B (Human)│
                         │  else  → Variant C (?)    │
                         └───────────┬──────────────┘
                                     │ label_text, full record
                                     ▼
                         ┌─────────────────────────┐
                         │  Audit Logger (SQLite)    │
                         │  decisions table:         │
                         │  id, text_hash, scores,   │
                         │  result, label, timestamp │
                         └───────────┬──────────────┘
                                     │
                                     ▼
                         ┌─────────────────────────┐
                         │  JSON Response to Client  │
                         │  content_id, result,      │
                         │  confidence, label,       │
                         │  signals, status          │
                         └─────────────────────────┘


                    ── Appeal Flow ──

          ┌────────────────────────────┐
          │  Client                     │
          └──────────────┬─────────────┘
                          │ POST /appeal
                          │ { content_id, reason }
                          ▼
          ┌────────────────────────────┐
          │  Validate content_id exists │
          │  Validate reason non-empty  │
          └──────────────┬─────────────┘
                          │ valid
                          ▼
          ┌────────────────────────────┐
          │  decisions table:           │
          │  SET status="under_review"  │
          │  WHERE id=content_id        │
          └──────────────┬─────────────┘
                          │
                          ▼
          ┌────────────────────────────┐
          │  appeals table:             │
          │  INSERT appeal_id,          │
          │  content_id, reason,        │
          │  appealed_at, status=pending│
          └──────────────┬─────────────┘
                          │
                          ▼
          ┌────────────────────────────┐
          │  JSON Response              │
          │  { content_id,              │
          │    status: "under_review",  │
          │    appeal_logged: true }    │
          └────────────────────────────┘
``

AI Tool Plan

M3 Submission endpoint + Signal 1 (Groq)
 
**Spec sections to provide:** Section 2 (Signal 1 output format + prompt contract), Section 8 (API surface), and the Architecture diagram.
 
**What to ask for:**
> "Using this spec, generate: (1) a Flask app skeleton with `POST /submit` wired up, rate-limited with Flask-Limiter; (2) a `signals/groq_classifier.py` module with a `classify(text)` function that calls the Groq API using llama-3.3-70b-versatile, uses this exact system prompt, and returns `{ llm_score, label, rationale }` as specified in the spec."
 
**How to verify before wiring in:**
- Call `classify()` directly on 3 test strings: one obvious GPT output, one handwritten paragraph, one ambiguous case.
- Confirm it returns valid JSON with `llm_score` in [0.0, 1.0] range.
- Confirm the score direction is correct: AI text should score higher than human text.
- Confirm it doesn't crash on very short input (< 10 words).
---
 
M4 — Signal 2 (stylometry) + confidence scoring
 
**Spec sections to provide:** Section 2 (Signal 2 sub-metrics + output format), Section 3 (combination formula + thresholds), and the Architecture diagram.
 
**What to ask for:**
> "Using this spec, generate: (1) a `signals/stylometric.py` module with an `analyze(text)` function that computes the four sub-scores and returns `{ style_score, sub_scores }` as specified; (2) a `scoring.py` module with a `combine(llm_score, style_score, word_count)` function that applies the 60/40 weighted average, handles the short-text case (< 50 words), and returns `{ combined_score, result, short_text_warning }`."
 
**How to verify:**
- Run `analyze()` on at least 5 text samples of varying length and confirm sub-scores are all in [0, 1].
- Confirm `analyze()` on a 20-word sample doesn't crash (even if the score is unreliable).
- Run `combine()` with manually chosen `llm_score` / `style_score` pairs and confirm output matches expected thresholds from the table in Section 3.
- Confirm a 0.51 combined score produces `result: "uncertain"`, not `result: "ai"`.
---
 
M5 — Production layer (label generation, appeals, audit log)
 
**Spec sections to provide:** Section 4 (exact label variant strings), Section 5 (appeals workflow + SQLite schema), Section 3 (threshold mapping), and the Architecture diagram.
 
**What to ask for:**
> "Using this spec, generate: (1) a `labels.py` module with a `generate_label(combined_score)` function that returns the exact label string from one of the three variants, with `{score}` interpolated; (2) the `POST /appeal` endpoint and its validation logic; (3) the SQLite schema (`decisions` table + `appeals` table) and the `audit.py` module with `log_decision()` and `log_appeal()` functions; (4) the `GET /log` endpoint that returns all decisions with their linked appeals joined."
 
**How to verify:**
- Call `generate_label()` with scores 0.10, 0.50, and 0.85 and confirm each returns a different variant.
- POST an appeal for a valid `content_id` and confirm: the response contains `"status": "under_review"`, the appeal appears in `GET /log`, and the decision's status field is updated.
- POST an appeal for a nonexistent `content_id` and confirm a 404 is