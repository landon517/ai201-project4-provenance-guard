"""
app.py — Provenance Guard Flask application (Milestone 5: complete).

Endpoints:
    POST /submit              — classify text, log decision, return result
    POST /appeal              — contest a classification
    GET  /log                 — audit log (decisions + appeals)
    GET  /status/<content_id> — check current status of a submission
"""

import uuid
import os
import time
from collections import defaultdict
from functools import wraps
from flask import Flask, request, jsonify

from audit import init_db, log_decision, log_appeal, get_log, get_decision
from signals.groq_classifier import classify as groq_classify
from signals.stylometric import analyze as style_analyze
from scoring import combine as score_combine

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Rate limiting (in-memory sliding window — no extra packages needed)
#
# TO SWAP TO FLASK-LIMITER:
#   pip install flask-limiter
#   from flask_limiter import Limiter
#   from flask_limiter.util import get_remote_address
#   limiter = Limiter(get_remote_address, app=app,
#                     default_limits=[], storage_uri="memory://")
#   Then replace @rate_limit() on /submit with:
#   @limiter.limit("10 per minute;100 per day")
#
# Limits chosen:
#   10/minute — a real user submitting one piece of creative work at a time
#               will never hit this. Prevents burst scripting.
#   100/day   — protects Groq free-tier API quota and prevents audit log
#               flooding from automated scraping.
# ---------------------------------------------------------------------------

RATE_LIMIT_PER_MINUTE = 10
RATE_LIMIT_PER_DAY    = 100


class _RateLimiter:
    def __init__(self):
        self._minute = defaultdict(list)
        self._day    = defaultdict(list)

    def is_allowed(self, key):
        now = time.time()
        self._minute[key] = [t for t in self._minute[key] if now - t < 60]
        self._day[key]    = [t for t in self._day[key]    if now - t < 86400]

        if len(self._minute[key]) >= RATE_LIMIT_PER_MINUTE:
            return False, f"Too many requests — limit is {RATE_LIMIT_PER_MINUTE} per minute."
        if len(self._day[key]) >= RATE_LIMIT_PER_DAY:
            return False, f"Daily limit reached — limit is {RATE_LIMIT_PER_DAY} per day."

        self._minute[key].append(now)
        self._day[key].append(now)
        return True, ""


_limiter = _RateLimiter()


def rate_limit():
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            key = request.remote_addr or "unknown"
            allowed, reason = _limiter.is_allowed(key)
            if not allowed:
                return jsonify({
                    "error": "Rate limit exceeded.",
                    "detail": reason,
                    "retry_after": "Please wait before submitting again.",
                }), 429
            return f(*args, **kwargs)
        return wrapper
    return decorator


# ---------------------------------------------------------------------------
# Database init
# ---------------------------------------------------------------------------

with app.app_context():
    init_db()


# ---------------------------------------------------------------------------
# Label generation — exact verbatim text from planning.md Section 4
# ---------------------------------------------------------------------------

THRESHOLD_AI    = 0.70
THRESHOLD_HUMAN = 0.30


def generate_label(combined_score):
    """
    Maps a 0-1 AI-likelihood score to (result, label_text).
    These are the three exact label variants from planning.md.
    """
    pct = round(combined_score * 100, 1)

    if combined_score >= THRESHOLD_AI:
        return "ai", (
            f"\u26a0\ufe0f AI-Generated Content\n"
            f"Our analysis suggests this content was likely created with AI assistance "
            f"(confidence: {pct}%). "
            f"This label is based on automated signals and may not be perfectly accurate. "
            f"The creator may appeal this classification if they believe it is incorrect."
        )
    elif combined_score <= THRESHOLD_HUMAN:
        return "human", (
            f"\u2705 Human-Created Content\n"
            f"Our analysis suggests this content was created by a human author "
            f"(confidence: {pct}%). "
            f"This label is based on automated signals and may not be perfectly accurate."
        )
    else:
        return "uncertain", (
            f"\u2753 Origin Unclear\n"
            f"Our automated signals returned mixed results and could not confidently "
            f"determine whether this content was human-written or AI-generated "
            f"(signal agreement: {pct}%). "
            f"This does not imply AI use. If you are the creator, you may submit an "
            f"appeal to provide context."
        )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/submit", methods=["POST"])
@rate_limit()
def submit():
    """
    POST /submit
    Body: { "text": "...", "creator_id": "..." }
    """
    data = request.get_json(silent=True)

    if not data:
        return jsonify({"error": "Request body must be JSON."}), 400

    text       = data.get("text", "").strip()
    creator_id = data.get("creator_id", "").strip()

    if not text:
        return jsonify({"error": "The 'text' field is required and cannot be empty."}), 400
    if not creator_id:
        return jsonify({"error": "The 'creator_id' field is required."}), 400
    if len(text) > 50_000:
        return jsonify({"error": "Text exceeds maximum length of 50,000 characters."}), 400

    # Signal 2: stylometric (pure Python, no network)
    style_result = style_analyze(text)
    style_score  = style_result["style_score"]
    word_count   = style_result["word_count"]

    # Signal 1: Groq LLM classifier
    try:
        groq_result = groq_classify(text)
    except EnvironmentError as e:
        return jsonify({"error": str(e)}), 500
    except ValueError as e:
        return jsonify({"error": f"Signal 1 parsing error: {str(e)}"}), 502
    except RuntimeError as e:
        return jsonify({"error": f"Signal 1 unavailable: {str(e)}"}), 502

    llm_score     = groq_result["llm_score"]
    llm_label     = groq_result["llm_label"]
    llm_rationale = groq_result["llm_rationale"]

    # Confidence scoring: combine both signals
    scoring        = score_combine(llm_score, style_score, word_count)
    combined_score = scoring["combined_score"]
    result, label_text = generate_label(combined_score)

    content_id = str(uuid.uuid4())

    log_decision(
        content_id         = content_id,
        creator_id         = creator_id,
        text               = text,
        word_count         = word_count,
        llm_score          = llm_score,
        llm_label          = llm_label,
        llm_rationale      = llm_rationale,
        style_score        = style_score,
        combined_score     = combined_score,
        result             = result,
        label_shown        = label_text,
        short_text_warning = scoring["short_text_warning"],
    )

    response_body = {
        "content_id": content_id,
        "result":     result,
        "confidence": combined_score,
        "label":      label_text,
        "status":     "classified",
        "signals": {
            "llm": {
                "score":     llm_score,
                "label":     llm_label,
                "rationale": llm_rationale,
            },
            "stylometric": {
                "score":      style_score,
                "sub_scores": style_result["sub_scores"],
            },
        },
        "scoring_detail": {
            "weights":             scoring["weights_used"],
            "short_text_warning":  scoring["short_text_warning"],
        },
    }

    return jsonify(response_body), 200


@app.route("/appeal", methods=["POST"])
def appeal():
    """
    POST /appeal
    Body: { "content_id": "...", "creator_reasoning": "..." }

    Logs the appeal, flips decision status to "under_review".
    Does not trigger automated re-classification.
    """
    data = request.get_json(silent=True)

    if not data:
        return jsonify({"error": "Request body must be JSON."}), 400

    content_id         = data.get("content_id", "").strip()
    creator_reasoning  = data.get("creator_reasoning", "").strip()

    if not content_id:
        return jsonify({"error": "The 'content_id' field is required."}), 400
    if not creator_reasoning:
        return jsonify({"error": "The 'creator_reasoning' field is required."}), 400
    if len(creator_reasoning) > 1000:
        return jsonify({"error": "creator_reasoning exceeds 1000 character limit."}), 400

    # Verify the content_id exists
    decision = get_decision(content_id)
    if not decision:
        return jsonify({
            "error": f"No submission found with content_id '{content_id}'."
        }), 404

    # Prevent duplicate appeals
    if decision["status"] == "under_review":
        return jsonify({
            "error": "An appeal for this content is already under review.",
            "content_id": content_id,
            "status": "under_review",
        }), 409

    appeal_id = str(uuid.uuid4())
    log_appeal(appeal_id, content_id, creator_reasoning)

    return jsonify({
        "appeal_id":    appeal_id,
        "content_id":   content_id,
        "status":       "under_review",
        "appeal_logged": True,
        "message": (
            "Your appeal has been received and logged. A human reviewer will "
            "examine your submission and reasoning. The classification has been "
            "marked as under review in the meantime."
        ),
    }), 200


@app.route("/status/<content_id>", methods=["GET"])
def status(content_id):
    """
    GET /status/<content_id>
    Returns the current status and classification of a submission.
    """
    decision = get_decision(content_id)
    if not decision:
        return jsonify({
            "error": f"No submission found with content_id '{content_id}'."
        }), 404

    return jsonify({
        "content_id":    decision["content_id"],
        "status":        decision["status"],
        "result":        decision["result"],
        "confidence":    decision["combined_score"],
        "label":         decision["label_shown"],
        "submitted_at":  decision["timestamp"],
        "word_count":    decision["word_count"],
    }), 200


@app.route("/log", methods=["GET"])
def log():
    """
    GET /log[?limit=N]
    Returns the most recent audit log entries (decisions + linked appeals).
    """
    limit   = request.args.get("limit", 50, type=int)
    limit   = max(1, min(limit, 200))
    entries = get_log(limit=limit)
    return jsonify({"count": len(entries), "entries": entries}), 200


# ---------------------------------------------------------------------------
# Error handlers
# ---------------------------------------------------------------------------

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "Endpoint not found."}), 404

@app.errorhandler(405)
def method_not_allowed(e):
    return jsonify({"error": "Method not allowed on this endpoint."}), 405


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    port  = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "1") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)