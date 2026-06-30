"""
scoring.py — Combines Signal 1 (LLM) and Signal 2 (stylometric) into a
single calibrated confidence score.

Formula (from planning.md Section 2):
    combined_score = (llm_score * 0.60) + (style_score * 0.40)

Short-text adjustment (< 50 words):
    combined_score = (llm_score * 0.90) + (style_score * 0.10)
    Stylometry is unreliable on very short samples, so we down-weight it.

Thresholds (from planning.md Section 3):
    >= 0.70  → result: "ai"
    <= 0.30  → result: "human"
    between  → result: "uncertain"
"""

LLM_WEIGHT_NORMAL     = 0.60
STYLE_WEIGHT_NORMAL   = 0.40

LLM_WEIGHT_SHORT      = 0.90
STYLE_WEIGHT_SHORT    = 0.10

SHORT_TEXT_THRESHOLD  = 50   # words

THRESHOLD_AI          = 0.70
THRESHOLD_HUMAN       = 0.30


def combine(llm_score: float, style_score: float, word_count: int) -> dict:
    """
    Combine the two signal scores into a single confidence score.

    Args:
        llm_score:   0–1 AI-likelihood from Groq classifier
        style_score: 0–1 AI-likelihood from stylometric analyzer
        word_count:  number of words in the original text

    Returns:
        {
            "combined_score":      float,   # 0–1 AI-likelihood
            "result":              str,     # "ai" | "human" | "uncertain"
            "short_text_warning":  bool,
            "weights_used": {
                "llm":   float,
                "style": float
            }
        }
    """
    short = word_count < SHORT_TEXT_THRESHOLD

    if short:
        llm_w   = LLM_WEIGHT_SHORT
        style_w = STYLE_WEIGHT_SHORT
    else:
        llm_w   = LLM_WEIGHT_NORMAL
        style_w = STYLE_WEIGHT_NORMAL

    combined = (llm_score * llm_w) + (style_score * style_w)
    combined = round(max(0.0, min(1.0, combined)), 4)  # clamp to [0, 1]

    if combined >= THRESHOLD_AI:
        result = "ai"
    elif combined <= THRESHOLD_HUMAN:
        result = "human"
    else:
        result = "uncertain"

    return {
        "combined_score":     combined,
        "result":             result,
        "short_text_warning": short,
        "weights_used": {
            "llm":   llm_w,
            "style": style_w,
        },
    }