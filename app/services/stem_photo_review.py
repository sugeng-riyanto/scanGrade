"""Conservative extraction of literal formula candidates from an OCR draft.

This is not handwriting recognition or a solver. Context tells the teacher
where to inspect; it never supplies, fixes, assigns or scores an answer.
"""

import re

_RELATION = re.compile(r"[=≈≃≠≤≥]")
_ARROW = re.compile(r"(?:[→⇌⇄⟶]|->|<=>)")
_NOTATION = re.compile(r"[²³⁴⁵⁶⁷⁸⁹⁰₀-₉∫√∑]")
_TERM = re.compile(r"[^\W_]", re.UNICODE)
# Element-like tokens with an explicit count or coefficient. No dictionary
# or answer-key normalization. A lost reaction arrow must stay lost.
_CHEM = re.compile(r"(?<![\w])[0-9]*(?:[A-Z][a-z]?[0-9₀-₉]*)+(?![\w])")
_CHEM_SUBJECT = re.compile(r"\b(?:chemistry|kimia|化学|化學)\b", re.IGNORECASE)
_MAX_LINES = 8


def formula_lines(transcript, subject=""):
    """Return exact lines with visible evidence, never completing weak OCR."""
    if not isinstance(transcript, str):
        return []
    # \b is not suitable between adjacent Han characters.
    chemistry = bool(isinstance(subject, str) and
                     (_CHEM_SUBJECT.search(subject) or "化学" in subject or "化學" in subject))
    matched = []
    for number, line in enumerate(transcript[:12000].splitlines(), 1):
        if not 1 <= len(line.strip()) <= 240 or len(line) > 320:
            continue
        relation = _RELATION.search(line) or _ARROW.search(line)
        has_sides = bool(relation and _TERM.search(line[:relation.start()])
                         and _TERM.search(line[relation.end():]))
        has_notation = bool(_NOTATION.search(line) and _TERM.search(line))
        compound = chemistry and any(
            any(ch.isdecimal() or ch in "₀₁₂₃₄₅₆₇₈₉" for ch in m.group())
            for m in _CHEM.finditer(line))
        if has_sides or has_notation or compound:
            matched.append({"line": number, "text": line})
            if len(matched) == _MAX_LINES:
                break
    return matched
