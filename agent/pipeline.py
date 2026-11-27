"""Конвейер агента: Чтение → Нарезка → Правила → Проверка требований →
Проверка набора → Критик (+ сверка цитат) → [Уточнение у аналитика] → Отчёт."""

import time
from dataclasses import dataclass, field

from . import prompts, rules, ui
from .criteria import norm_criterion, norm_severity, SEVERITY_ORDER
from .llm import GeminiLLM, dumps
from .loader import Document
from .quotes import QuoteVerifier, clean_inline
from .schemas import (AnswersResult, BatchReview, CriticResult, Finding, Requirement,
                      SetReview, SplitResult)

BATCH = 6  # требований в одном запросе к модели


@dataclass
class RunResult:
    document: Document
    requirements: list
    findings: list                       # все находки, включая отброшенные
    critic: CriticResult | None = None
    stats: dict = field(default_factory=dict)
    interactive: bool = False


class Pipeline:
    def __init__(self, llm: GeminiLLM, interactive: bool = False, max_questions: int = 6):
        self.llm = llm
        self.interactive = interactive
        self.max_questions = max_questions
        self._fid = 0

    def _next_fid(self) -> str:
        self._fid += 1
        return f"N-{self._fid}"

    # ------------------------------------------------------------------
    def run(self, doc: Document) -> RunResult:
        t0 = time.time()
        verifier = QuoteVerifier(doc.text)

        # ШАГ 2. Нарезка
        ui.step(2, "Нарезка документа на отдельные требования", "агент-Разметчик, LLM")
        split: SplitResult = self.llm.generate(prompts.BASE_SYSTEM, prompts.SPLIT_PROMPT.format(document=doc.text),
                                               SplitResult, "нарезка")
        reqs = self._build_requirements(split, verifier, doc)
        ui.ok(f"Выделено требований: {len(reqs)}")
        not_found = [r.rid for r in reqs if not r.quote_found]
        if not_found:
            ui.warn(f"Цитаты не найдены дословно для: {', '.join(not_found)} (помечены в отчёте)")

        findings: list[Finding] = []

        # ШАГ 3. Правила без ИИ
        ui.step(3, "Детерминированные проверки без ИИ", "словарь ISO 29148 п. 5.2.7 + структурные правила")
        hits = rules.run(doc.text)
        for h in hits:
            findings.append(self._make_finding(scope=h.scope, source="rule", criterion=h.criterion, severity=h.severity,
                                               req_ids=[], quotes=h.quotes, problem=h.problem, suggestion=h.suggestion,
                                               questions=h.questions, type_=h.type, rule=h.rule))
        ui.ok(f"Правила сработали: {len(hits)}")

        # ШАГ 4. Проверка каждого требования
        ui.step(4, "Проверка каждого требования (ISO 29148 п. 5.2.5, IEEE 830 п. 4.3)", "агент-Проверяющий, LLM")
        batches = [reqs[i:i + BATCH] for i in range(0, len(reqs), BATCH)]
        for bi, batch in enumerate(batches, 1):
            listing = "\n".join(f"{r.rid} (в документе: {r.doc_id or '—'}; раздел: {r.section}): «{r.quote}»" for r in batch)
            res: BatchReview = self.llm.generate(
                prompts.BASE_SYSTEM,
                prompts.REQ_CHECK_PROMPT.format(criteria=prompts.individual_criteria(), document=doc.text,
                                                requirements=listing),
                BatchReview, f"проверка пакета {bi}")
            n = 0
            valid_ids = {r.rid for r in batch}
            for rv in res.reviews:
                rid = rv.req_id.strip()
                if rid not in valid_ids:
                    continue
                for iss in rv.issues:
                    findings.append(self._make_finding(scope="requirement", source="llm", criterion=iss.criterion,
                                                       severity=iss.severity, req_ids=[rid], quotes=[iss.quote],
                                                       problem=iss.problem, suggestion=iss.suggestion,
                                                       questions=iss.questions))
                    n += 1
            ui.ok(f"Пакет {bi}/{len(batches)} ({batch[0].rid}…{batch[-1].rid}): находок {n}")

        # ШАГ 5. Проверка набора
        ui.step(5, "Проверка набора требований целиком (ISO 29148 п. 5.2.6)", "агент-Системщик, LLM")
        known = "\n".join(f"- {f.req_ids or 'документ'}: {clean_inline(f.problem, 140)}" for f in findings)
        listing = "\n".join(f"{r.rid} ({r.doc_id or '—'}; {r.section}): {r.summary}" for r in reqs)
        sres: SetReview = self.llm.generate(
            prompts.BASE_SYSTEM,
            prompts.SET_CHECK_PROMPT.format(criteria=prompts.set_criteria(), document=doc.text,
                                            requirements=listing, known=known or "—"),
            SetReview, "проверка набора")
        valid = {r.rid for r in reqs}
        for iss in sres.issues:
            findings.append(self._make_finding(scope="set", source="llm", criterion=iss.criterion, severity=iss.severity,
                                               req_ids=[x for x in iss.req_ids if x in valid], quotes=iss.quotes,
                                               problem=iss.problem, suggestion=iss.suggestion, questions=iss.questions,
                                               type_=iss.type))
        ui.ok(f"Межтребовательных проблем: {len(sres.issues)}")

        # ШАГ 6. Критик: сначала код сверяет цитаты, затем LLM убирает ложные срабатывания
        ui.step(6, "Критик: сверка цитат с документом и отсев ложных срабатываний", "код + агент-Критик, LLM")
        self._verify_quotes(findings, verifier, doc, reqs)
        dropped_q = sum(f.status == "dropped_quote" for f in findings)
        ui.ok(f"Цитаты сверены программой: отброшено как выдуманные — {dropped_q}")
        critic = self._critic(doc, findings)
        dropped_c = sum(f.status == "dropped_critic" for f in findings)
        ui.ok(f"Критик отклонил ложных/дублирующих находок: {dropped_c}")
        kept = [f for f in findings if f.status == "kept"]
        ui.ok(f"Подтверждено находок: {len(kept)} "
              f"(критичных: {sum(f.severity == 'critical' for f in kept)})")

        # Интерактивное уточнение у аналитика
        if self.interactive and kept:
            self._ask_analyst(doc, kept)

        stats = {
            "duration_s": round(time.time() - t0, 1),
            "llm_calls": self.llm.calls,
            "input_tokens": self.llm.input_tokens,
            "output_tokens": self.llm.output_tokens,
            "rule_hits": len(hits),
            "dropped_quote": dropped_q,
            "dropped_critic": dropped_c,
        }
        return RunResult(doc, reqs, findings, critic, stats, self.interactive)

    # ------------------------------------------------------------------
    def _build_requirements(self, split: SplitResult, verifier: QuoteVerifier, doc: Document):
        reqs, auto = [], 0
        for i, er in enumerate(split.requirements, 1):
            m = verifier.find(er.quote)
            quote = m.exact_text if m.found else er.quote
            reqs.append(Requirement(
                rid=f"R-{i}", doc_id=(er.doc_id or "").strip(), section=clean_inline(er.section, 80),
                kind=er.kind, quote=clean_inline(quote), summary=clean_inline(er.summary, 120),
                page=doc.page_of(m.start) if m.found else None, quote_found=m.found,
            ))
        return reqs

    def _make_finding(self, *, scope, source, criterion, severity, req_ids, quotes, problem, suggestion,
                      questions, type_="", rule=""):
        f = Finding(fid=self._next_fid(), scope=scope, source=source, criterion=norm_criterion(criterion),
                    severity=norm_severity(severity), req_ids=list(req_ids), quotes=[q for q in quotes if q and q.strip()],
                    problem=problem.strip(), suggestion=suggestion.strip(),
                    questions=[q.strip() for q in questions if q and q.strip()], type=type_)
        if rule:
            f.problem = f"[Правило: {rule}] {f.problem}"
        return f

    def _verify_quotes(self, findings, verifier: QuoteVerifier, doc: Document, reqs):
        spans = []
        for r in reqs:
            m = verifier.find(r.quote)
            if m.found:
                spans.append((m.start, m.end, r.rid))
        for f in findings:
            verified, pages = [], []
            for q in f.quotes:
                m = verifier.find(q)
                if m.found:
                    verified.append(clean_inline(m.exact_text))
                    pages.append(doc.page_of(m.start))
                    # привязка находки правила к требованию по позиции цитаты
                    if f.source == "rule" and not f.req_ids:
                        for s, e, rid in spans:
                            if s <= m.start < e or (m.start <= s and m.end >= e):
                                f.req_ids.append(rid)
                                break
            if not verified:
                f.status, f.drop_reason = "dropped_quote", "цитата не найдена в документе"
            else:
                f.quotes, f.pages = verified, pages
                # для находки правила к одному требованию — переводим в раздел требований
                if f.source == "rule" and f.scope == "requirement" and not f.req_ids:
                    f.scope = "set"

    def _critic(self, doc, findings) -> CriticResult | None:
        live = [f for f in findings if f.status == "kept"]
        if not live:
            return None
        payload = [{"finding_id": f.fid, "источник": "правило" if f.source == "rule" else "ИИ",
                    "требования": f.req_ids or ["документ"], "критерий": f.criterion,
                    "критичность": f.severity, "цитаты": f.quotes, "проблема": f.problem} for f in live]
        res: CriticResult = self.llm.generate(prompts.BASE_SYSTEM,
                                              prompts.CRITIC_PROMPT.format(document=doc.text, findings=dumps(payload)),
                                              CriticResult, "критик")
        by_id = {v.finding_id.strip(): v for v in res.verdicts}
        for f in live:
            v = by_id.get(f.fid)
            if v is None:
                continue  # нет вердикта — оставляем находку
            if not v.keep:
                f.status, f.drop_reason = "dropped_critic", clean_inline(v.reason, 300)
            else:
                f.severity = norm_severity(v.severity)
        return res

    def _ask_analyst(self, doc, kept):
        from rich.prompt import Prompt
        ui.step(6, "Уточнение у аналитика (интерактивный режим)", "агент задаёт вопросы человеку")
        ui.info("Отвечайте коротко. Enter — пропустить вопрос.")
        ranked = sorted([f for f in kept if f.questions], key=lambda f: (SEVERITY_ORDER[f.severity], f.fid))
        asked = ranked[: self.max_questions]
        qa = []
        for f in asked:
            q = f.questions[0]
            ui.console.print(f"\n   [bold magenta]❓ {f.fid}[/bold magenta] {q}")
            ans = Prompt.ask("   Ответ", default="", show_default=False).strip()
            if ans:
                qa.append({"finding_id": f.fid, "проблема": f.problem, "цитаты": f.quotes, "вопрос": q, "ответ": ans})
        if not qa:
            ui.info("Ответов нет — вопросы останутся открытыми в отчёте.")
            return
        res: AnswersResult = self.llm.generate(prompts.BASE_SYSTEM,
                                               prompts.ANSWERS_PROMPT.format(document=doc.text, qa=dumps(qa)),
                                               AnswersResult, "учёт ответов")
        by_id = {f.fid: f for f in kept}
        answers = {x["finding_id"]: x for x in qa}
        for u in res.updates:
            f = by_id.get(u.finding_id.strip())
            if f and f.fid in answers:
                f.answer = {"question": answers[f.fid]["вопрос"], "answer": answers[f.fid]["ответ"],
                            "status": u.status, "comment": u.comment, "new_wording": u.new_wording}
        ui.ok(f"Ответы учтены: {len(res.updates)}")
