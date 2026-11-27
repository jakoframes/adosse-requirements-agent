"""Проверка цитат кодом, а не моделью.

Модель может «додумать» цитату. Здесь каждая цитата ищется в исходном тексте:
сначала точное совпадение после нормализации (регистр, кавычки, пробелы,
разметка), затем нечёткое (rapidfuzz) — на случай переносов строк в PDF.
Если цитата не найдена, находка считается галлюцинацией и отбрасывается.
"""

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

_MAP = str.maketrans({
    "ё": "е", "«": '"', "»": '"', "“": '"', "”": '"', "„": '"', "’": "'", "‘": "'",
    "–": "-", "—": "-", "−": "-", " ": " ", " ": " ", " ": " ",
})


def _norm_char(ch: str) -> str:
    ch = ch.lower().translate(_MAP)
    if ch.isalnum() or ch in "₸%":
        return ch
    return " "


class NormText:
    """Нормализованный текст + карта позиций обратно в оригинал."""

    def __init__(self, original: str):
        self.original = original
        chars, index = [], []
        prev_space = True
        for i, ch in enumerate(original):
            n = _norm_char(ch)
            if n == " ":
                if prev_space:
                    continue
                prev_space = True
            else:
                prev_space = False
            chars.append(n)
            index.append(i)
        self.text = "".join(chars)
        self.index = index

    def to_original(self, start: int, end: int):
        if not self.index:
            return 0, 0
        start = max(0, min(start, len(self.index) - 1))
        end = max(start + 1, min(end, len(self.index)))
        return self.index[start], self.index[end - 1] + 1


def normalize(s: str) -> str:
    return NormText(s).text.strip()


@dataclass
class QuoteMatch:
    found: bool
    score: float
    start: int = -1      # позиция в оригинальном тексте
    end: int = -1
    exact_text: str = ""  # фрагмент документа, как он записан в исходнике


class QuoteVerifier:
    def __init__(self, document_text: str, threshold: float = 88.0):
        self.doc = NormText(document_text)
        self.threshold = threshold

    def find(self, quote: str) -> QuoteMatch:
        q = normalize(quote or "")
        if len(q) < 4:
            return QuoteMatch(False, 0.0)
        pos = self.doc.text.find(q)
        if pos >= 0:
            s, e = self.doc.to_original(pos, pos + len(q))
            return QuoteMatch(True, 100.0, s, e, self.doc.original[s:e])
        # нечёткий поиск: окно размером с цитату
        al = fuzz.partial_ratio_alignment(q, self.doc.text, score_cutoff=self.threshold)
        if al is None:
            return QuoteMatch(False, 0.0)
        # длина найденного фрагмента не должна сильно отличаться от цитаты
        span = al.dest_end - al.dest_start
        if span < 0.7 * len(q):
            return QuoteMatch(False, al.score)
        s, e = self.doc.to_original(al.dest_start, al.dest_end)
        return QuoteMatch(True, al.score, s, e, self.doc.original[s:e])


def clean_inline(s: str, limit: int = 0) -> str:
    """Одна строка без разметки — для таблиц и цитат в отчёте."""
    s = re.sub(r"[*`|#<>\[\]!]+", " ", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    if limit and len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s
