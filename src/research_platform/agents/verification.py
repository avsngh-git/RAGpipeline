"""Deterministic checks that a written claim stays within the source lines it cites.

The checks catch invented numbers, names and scope words. They cannot catch a claim
that misreads its lines, so every claim is shown together with the lines (ADR-0036).
"""

from __future__ import annotations

import re

_STOPWORDS = frozenset(
    "a an the of in on at to for from by with and or but is are was were be been being "
    "this that these those it its as we our they their which who whom whose than then "
    "there here into over under can could may might will would should shall do does did "
    "has have had not no such also both each more most other some any all between using "
    "use used based via per".split()
)
# Words that strengthen or widen a statement; a claim may use one only if its lines do.
_SCOPE_WORDS = frozenset(
    "significantly substantially dramatically greatly consistently always never every "
    "only both all best highest lowest worst largest smallest".split()
)
_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*(?!\w)")
_THOUSANDS_SUFFIX = re.compile(r"(\d+(?:\.\d+)?)k\b")
# Names of methods and datasets: inner capitals (ColBERT, MiniLM) or three or more
# leading capitals (BEIR, MTEB).
_NAME = re.compile(r"\b(?:\w*[a-z0-9]\w*[A-Z]\w*|[A-Z]{3,}\w*)\b")
_MIN_OVERLAP = 0.5
_MIN_CONTENT_WORDS = 3


def failed_checks(text: str, source: str) -> tuple[str, ...]:
    """Names of the checks a claim fails against the text of the lines it cites.

    - The claim is a statement: it has at least three content words. A bare name or an
      echoed instruction from a passage is not an answer.
    - At least half of the claim's content words occur in the source.
    - Every number, scope word (such as "all" or "best") and method or dataset name
      in the claim occurs in the source.
    """
    source_words = set(normalize(source).split())
    scope_words = {word for word in normalize(text).split() if word in _SCOPE_WORDS}
    checks = {
        "is_a_statement": len(_content_words(text)) >= _MIN_CONTENT_WORDS,
        "words_from_source": content_overlap(text, source) >= _MIN_OVERLAP,
        "numbers_from_source": _numbers(text) <= _numbers(source),
        "scope_words_from_source": scope_words <= source_words,
        "names_from_source": _names_occur(text, source),
    }
    return tuple(name for name, passed in checks.items() if not passed)


def normalize(text: str) -> str:
    """Lowercase, rejoin hyphenated line breaks and reduce punctuation to spaces.

    Periods are kept only inside numbers so that 0.253 and 0.254 stay distinct.
    """
    text = re.sub(r"(\w)-\s+(\w)", r"\1\2", text.lower())
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s%.]", " ", text)).strip()


def content_overlap(text: str, source: str) -> float:
    """Fraction of the claim's content words that occur in the source."""
    words = _content_words(text)
    if not words:
        return 0.0
    return len(words & _content_words(source)) / len(words)


def _content_words(text: str) -> set[str]:
    return {
        word
        for word in normalize(text).split()
        if word not in _STOPWORDS and len(word) > 1
    }


def _numbers(text: str) -> set[str]:
    expanded = _THOUSANDS_SUFFIX.sub(
        lambda match: f"{float(match.group(1)) * 1000:g}", text
    )
    return {number.replace(",", "") for number in _NUMBER.findall(expanded)}


def _names_occur(text: str, source: str) -> bool:
    """Compare names without spaces, since papers write "Col BERT" and "ColBERT"."""
    flat = normalize(source).replace(" ", "")
    return all(normalize(name).replace(" ", "") in flat for name in _NAME.findall(text))
