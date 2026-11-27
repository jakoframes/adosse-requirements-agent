"""Подставная LLM для офлайн-проверки конвейера без ключа API.

Отвечает правдоподобными объектами нужной схемы: нарезает требования по строкам документа,
каждый агент-принцип возвращает находку с настоящей цитатой (и одну выдуманную — её
должна отбросить сверка цитат), Критик оставляет всё, кроме одной находки.
"""

import re
import threading

from agent import schemas as S

REQ_LINE = re.compile(r"(должн\w*|Ф-\d+|обязан\w*|необходимо)", re.I)


class MockLLM:
    model = "mock-llm"

    def __init__(self):
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self._lock = threading.Lock()
        self.labels = []

    def generate(self, system, prompt, schema, label=""):
        with self._lock:
            self.calls += 1
            self.input_tokens += len(prompt) // 4
            self.labels.append(label)
        doc = _between(prompt, "<ДОКУМЕНТ_ADOSSE>\n", "\n</ДОКУМЕНТ_ADOSSE>")
        if schema is S.SplitResult:
            reqs = []
            for line in doc.splitlines():
                s = line.strip().strip("|").strip()
                if len(s) > 15 and REQ_LINE.search(s) and "|" not in s:
                    reqs.append(S.ExtractedRequirement(doc_id="", section="Раздел", kind="functional",
                                                       quote=s[:200], summary=s[:60]))
            return S.SplitResult(document_title="mock", requirements=reqs)
        if schema is S.PrincipleReview:
            rid = (re.findall(r"^(R-\d+) ", prompt, re.M) or [""])[0]
            line = next((l.strip() for l in doc.splitlines() if REQ_LINE.search(l) and len(l.strip()) > 20), "")
            frag = line[:40]
            issues = [S.PrincipleIssue(req_ids=[rid] if rid else [], quotes=[frag], severity="major",
                                       problem=f"[{label}] пример нарушения", suggestion="исправить",
                                       questions=[f"{rid}: уточнить?"])] if frag else []
            if label.endswith("5.2.5h"):
                issues.append(S.PrincipleIssue(req_ids=[], quotes=["этой фразы нет в документе"], severity="critical",
                                               problem="выдуманная цитата", suggestion="", questions=[]))
            return S.PrincipleReview(issues=issues)
        if schema is S.BatchReview:
            ids = re.findall(r"^(R-\d+) ", prompt, re.M)
            return S.BatchReview(reviews=[S.RequirementReview(req_id=i, issues=[]) for i in ids])
        if schema is S.SetReview:
            return S.SetReview(issues=[])
        if schema is S.CriticResult:
            ids = re.findall(r'"finding_id": "(N-\d+)"', prompt)
            verdicts = [S.CriticVerdict(finding_id=i, keep=(k != len(ids) - 1), severity="major", reason="mock")
                        for k, i in enumerate(ids)]
            return S.CriticResult(verdicts=verdicts, can_start_development=False,
                                  verdict_text="mock", fix_first=["mock"])
        if schema is S.AnswersResult:
            return S.AnswersResult(updates=[])
        raise AssertionError(f"неизвестная схема {schema}")


def _between(text, a, b):
    i = text.find(a)
    if i < 0:
        return ""
    j = text.find(b, i + len(a))
    return text[i + len(a): j if j >= 0 else None]
