import re

# Very small sentiment scorer using word lists to avoid heavy deps
_POS = {'good','positive','bull','up','beat','beat expectations','gain','surge','surge','beat'}
_NEG = {'bad','negative','miss','missed','fall','drop','down','loss','lag'}


def score_text(text):
    if not text:
        return 0.5, 0.0
    t = text.lower()
    pos = sum(1 for w in _POS if w in t)
    neg = sum(1 for w in _NEG if w in t)
    total = pos + neg
    if total == 0:
        return 0.5, 0.0
    score = (pos - neg) / total
    # normalize to 0..1 where 0.5 is neutral
    normalized = max(0.0, min(1.0, 0.5 + score / 2.0))
    confidence = min(1.0, total / 5.0)
    return normalized, confidence
