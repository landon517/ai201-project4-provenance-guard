"""
signals/stylometric.py — Signal 2: Stylometric heuristics (pure Python).

Computes four structural statistics on the text and converts each into a
0-1 AI-likelihood score. These are averaged into a single style_score.

Metrics (from planning.md Section 2):
  1. sentence_variance   — low variance in sentence length -> AI-like
  2. ttr                 — low type-token ratio (vocab diversity) -> AI-like
  3. punctuation_density — low expressive punctuation -> AI-like
  4. avg_word_length     — longer average word length -> AI-like

Output contract:
    {
        "style_score": float,
        "sub_scores": {
            "sentence_variance":   float,
            "ttr":                 float,
            "punctuation_density": float,
            "avg_word_length":     float
        },
        "word_count": int
    }
"""

import re
import math


def _split_sentences(text):
    raw = re.split(r'(?<=[.!?])\s+', text.strip())
    return [s.strip() for s in raw if s.strip()]


def _tokenize_words(text):
    return re.findall(r"[a-zA-Z']+", text.lower())


def _score_sentence_variance(sentences):
    """
    Low sentence-length variance -> AI-like (high score).
    Uses coefficient of variation (std/mean) so it's scale-independent.
    CV=0 (perfectly uniform) -> 1.0; CV>=1.5 (very variable) -> 0.0
    Needs at least 3 sentences to be meaningful.
    """
    if len(sentences) < 3:
        return 0.5

    lengths = [len(s.split()) for s in sentences]
    mean = sum(lengths) / len(lengths)
    if mean == 0:
        return 0.5

    variance = sum((l - mean) ** 2 for l in lengths) / len(lengths)
    std = math.sqrt(variance)
    cv = std / mean

    ai_score = max(0.0, 1.0 - (cv / 1.5))
    return round(ai_score, 4)


def _score_ttr(words):
    """
    Type-token ratio: unique_words / total_words.
    Low TTR -> repetitive vocabulary -> AI-like (high score).

    Short texts (< 80 words) naturally have TTR near 1.0 because almost
    every word appears only once — not a meaningful signal there.
    Return 0.5 (neutral) for short samples.

    For longer texts, sliding-window TTR reduces length bias.
    Window TTR <= 0.55 -> score 1.0 (AI-like)
    Window TTR >= 0.80 -> score 0.0 (human-like)
    """
    if len(words) < 80:
        return 0.5

    WINDOW = 50
    ttrs = []
    for i in range(0, len(words) - WINDOW + 1, 10):
        window = words[i:i + WINDOW]
        ttrs.append(len(set(window)) / len(window))
    ttr = sum(ttrs) / len(ttrs)

    LOW, HIGH = 0.55, 0.80
    if ttr <= LOW:
        return 1.0
    if ttr >= HIGH:
        return 0.0
    return round(1.0 - ((ttr - LOW) / (HIGH - LOW)), 4)


def _score_punctuation_density(text, words):
    """
    Expressive punctuation ratio (non-period/comma chars per word).
    AI text uses punctuation conservatively; human text is more expressive.

    ratio <= 0.01 -> very conservative -> AI score 1.0
    ratio >= 0.15 -> very expressive   -> AI score 0.0
    """
    if not words:
        return 0.5

    expressive = re.findall(r'[!?;:()\[\]{}\-\u2013\u2014\u2026"\'/]', text)
    ratio = len(expressive) / len(words)

    LOW, HIGH = 0.01, 0.15
    if ratio <= LOW:
        return 1.0
    if ratio >= HIGH:
        return 0.0
    return round(1.0 - ((ratio - LOW) / (HIGH - LOW)), 4)


def _score_avg_word_length(words):
    """
    AI text tends to prefer longer, more formal words.
    avg <= 4.0 chars -> casual/short -> AI score 0.0
    avg >= 6.5 chars -> long/formal  -> AI score 1.0
    """
    if not words:
        return 0.5

    avg = sum(len(w) for w in words) / len(words)

    LOW, HIGH = 4.0, 6.5
    if avg <= LOW:
        return 0.0
    if avg >= HIGH:
        return 1.0
    return round((avg - LOW) / (HIGH - LOW), 4)


def analyze(text):
    """
    Run all four stylometric sub-scorers and return the averaged style_score.

    Returns:
        {
            "style_score": float,
            "sub_scores": { ... },
            "word_count":  int
        }
    """
    sentences  = _split_sentences(text)
    words      = _tokenize_words(text)
    word_count = len(words)

    sub_scores = {
        "sentence_variance":   _score_sentence_variance(sentences),
        "ttr":                 _score_ttr(words),
        "punctuation_density": _score_punctuation_density(text, words),
        "avg_word_length":     _score_avg_word_length(words),
    }

    style_score = sum(sub_scores.values()) / len(sub_scores)

    return {
        "style_score": round(style_score, 4),
        "sub_scores":  {k: round(v, 4) for k, v in sub_scores.items()},
        "word_count":  word_count,
    }