"""Конвейер агента: Чтение → Нарезка → Правила (словарь) → Агенты-принципы (по одному на пункт
стандарта, параллельно) → Сверка цитат → Склейка дублей → Критик → [Уточнение у аналитика] → Отчёт.

Режим classic — прежний конвейер (пакетная проверка требований + проверка набора), 2–4 вызова LLM
вместо ~25; полезен при жёстких лимитах бесплатного тарифа.
"""

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from . import principles as P
from . import prompts, rules, ui
from .criteria import ALL, norm_criterion, norm_severity, SEVERITY_ORDER
from .llm import LLMError, dumps
from .loader import Document
from .quotes import QuoteVerifier, clean_inline, normalize
from .schemas import (AnswersResult, BatchReview, CriticResult, Finding, PrincipleReview, Requirement,
                      SetReview, SplitResult)

BATCH = 6  # требований в одном запросе к модели (режим classic)
CRITIC_BATCH = 30  # находок в одном запросе к Критику


@dataclass
class RunResult:
    document: Document
    requirements: list
    findings: list                       # все находки, включая отброшенные
    critic: CriticResult | None = None
    stats: dict = field(default_factory=dict)
    interactive: bool = False
    mode: str = "principles"
    agent_stats: list = field(default_factory=list)   # [{pid, name, ref, raw, kept, error}]


class Pipeline:
    def __init__(self, llm, interactive: bool = False, max_questions: int = 6, mode: str = "principles",
                 principle_spec: str | None = None, workers: int = 3):
        self.llm = llm
        self.interactive = interactive
        self.max_questions = max_questions
        self.mode = mode
        self.principles = P.select(principle_spec)
        self.workers = max(1, workers)
        self._fid = 0

    def _next_fid(self) -> str:
        self._fid += 1
        return f"N-{self._fid}"

    # ------------------------------------------------------------------
    def run(self, doc: Document) -> RunResult:
        t0 = time.time()
        verifier = QuoteVerifier(doc.text)

        # ШАГ 2. Нарезка
        offline = self.mode == "offline"
        if offline:
            ui.step(2, "Режим без ИИ: нарезка, агенты-принципы и Критик пропущены", "только словарь и правила")
            reqs = []
        else:
            ui.step(2, "Нарезка документа на отдельные требования", "агент-Разметчик, ИИ")
            split: SplitResult = self.llm.generate(prompts.BASE_SYSTEM,
                                                   prompts.SPLIT_PROMPT.format(doc_block=prompts.doc_block(doc.text)),
                                                   SplitResult, "нарезка")
            reqs = self._build_requirements(split, verifier, doc)
        ui.ok(f"Выделено требований: {len(reqs)}")
        not_found = [r.rid for r in reqs if not r.quote_found]
        if not_found:
            ui.warn(f"Цитаты не найдены дословно для: {', '.join(not_found)} (помечены в отчёте)")

        findings: list[Finding] = []

        # ШАГ 3. Правила без ИИ
        ui.step(3, "Детерминированные проверки без ИИ", "словарь размытых формулировок (ISO 29148 п. 5.2.7) + структурные правила")
        hits = rules.run(doc.text)
        for h in hits:
            findings.append(self._make_finding(scope=h.scope, source="rule", criterion=h.criterion, severity=h.severity,
                                               req_ids=[], quotes=h.quotes, problem=h.problem, suggestion=h.suggestion,
                                               questions=h.questions, type_=h.type, rule=h.rule,
                                               principles=[h.ref] if getattr(h, "ref", "") else None))
        ui.ok(f"Правила сработали: {len(hits)}")

        agent_stats = []
        if self.mode == "classic":
            self._classic(doc, reqs, findings)
        elif not offline:
            agent_stats = self._run_principles(doc, reqs, findings)

        # ШАГ 6. Сверка цитат, склейка дублей, Критик
        ui.step(6, "Критик: сверка цитат, склейка дублей и отсев ложных срабатываний", "код + агент-Критик, LLM")
        self._verify_quotes(findings, verifier, doc, reqs)
        dropped_q = sum(f.status == "dropped_quote" for f in findings)
        ui.ok(f"Цитаты сверены программой: отброшено как выдуманные — {dropped_q}")
        merged = merge_duplicates(findings)
        ui.ok(f"Склеено дублей (одна проблема — несколько принципов): {merged}")
        critic = None if offline else self._critic(doc, findings)
        dropped_c = sum(f.status == "dropped_critic" for f in findings)
        ui.ok(f"Критик отклонил ложных/дублирующих находок: {dropped_c}")
        kept = [f for f in findings if f.status == "kept"]
        ui.ok(f"Подтверждено находок: {len(kept)} "
              f"(критичных: {sum(f.severity == 'critical' for f in kept)})")

        for a in agent_stats:
            a["kept"] = sum(1 for f in kept if a["pid"] in f.agents)

        # Интерактивное уточнение у аналитика
        if self.interactive and kept and not offline:
            self._ask_analyst(doc, kept)

        stats = {
            "duration_s": round(time.time() - t0, 1),
            "llm_calls": self.llm.calls,
            "input_tokens": self.llm.input_tokens,
            "output_tokens": self.llm.output_tokens,
            "rule_hits": len(hits),
            "dropped_quote": dropped_q,
            "dropped_critic": dropped_c,
            "merged": merged,
            "agents_failed": sum(1 for a in agent_stats if a.get("error")),
        }
        return RunResult(doc, reqs, findings, critic, stats, self.interactive, self.mode, agent_stats)

    # ------------------------------------------------------------------
    def _run_principles(self, doc, reqs, findings) -> list:
        ui.step(4, f"Агенты-принципы: {len(self.principles)} агентов, по одному на пункт стандарта",
                f"ISO 29148 п. 5.2.5–5.2.7 и IEEE 830 п. 4.3, параллельно по {self.workers}")
        listing = "\n".join(f"{r.rid} (в документе: {r.doc_id or '—'}; раздел: {r.section}): «{clean_inline(r.quote, 120)}»"
                            for r in reqs)
        known = "\n".join(f"- [{clean_inline(f.quotes[0], 60) if f.quotes else 'документ'}] {clean_inline(f.problem, 140)}"
                          for f in findings) or "—"
        cands = rules.candidates(doc.text)
        cand_block = ("\nКАНДИДАТЫ СЛОВАРЯ (слабые маркеры: местоимения, отрицания, «все», «может», пассив, сравнения). "
                      "Для каждого реши по контексту, дефект ли это; законное употребление пропусти:\n"
                      + "\n".join(f"- «{h.word}» ({h.category}) в «{clean_inline(h.fragment, 120)}»"
                                  + (f" — осторожно: {clean_inline(h.fp_note, 100)}" if h.fp_note else "")
                                  for h in cands[:80]) + "\n") if cands else ""
        valid = {r.rid for r in reqs}
        block = prompts.doc_block(doc.text)

        def work(p: P.Principle):
            prompt = prompts.PRINCIPLE_PROMPT.format(doc_block=block, requirements=listing, known=known,
                                                     principle=P.prompt_block(p),
                                                     scope_text=prompts.SCOPE_TEXT[p.scope],
                                                     extra=cand_block if p.pid == "ISO-5.2.7" else "")
            return self.llm.generate(prompts.BASE_SYSTEM, prompt, PrincipleReview, p.pid)

        stats = {p.pid: {"pid": p.pid, "name": p.name, "ref": p.ref, "raw": 0, "kept": 0, "error": ""}
                 for p in self.principles}
        results = {}
        ex = ThreadPoolExecutor(max_workers=self.workers)
        try:
            futs = {ex.submit(work, p): p for p in self.principles}
            for fut in as_completed(futs):
                p = futs[fut]
                try:
                    results[p.pid] = fut.result()
                    stats[p.pid]["raw"] = len(results[p.pid].issues)
                    ui.ok(f"{p.ref} · {p.name}: находок {stats[p.pid]['raw']}")
                except LLMError as e:
                    if "GEMINI_API_KEY" in str(e):
                        raise
                    stats[p.pid]["error"] = clean_inline(str(e), 200)
                    ui.warn(f"{p.ref} · {p.name}: агент не ответил — {clean_inline(str(e), 120)}")
        finally:
            # Ctrl+C или неверный ключ: не ждём очередь из 23 агентов с паузами на лимиты
            ex.shutdown(wait=False, cancel_futures=True)

        # добавляем в порядке стандарта, чтобы ID находок были стабильны между запусками
        for p in self.principles:
            res = results.get(p.pid)
            if not res:
                continue
            for iss in res.issues:
                findings.append(self._make_finding(
                    scope=p.scope, source="llm", criterion=p.criterion, severity=iss.severity,
                    req_ids=[x.strip() for x in iss.req_ids if x.strip() in valid], quotes=iss.quotes,
                    problem=iss.problem, suggestion=iss.suggestion, questions=iss.questions,
                    type_=p.issue_type, principles=[p.ref], agents=[p.pid]))
        if stats and all(s["error"] for s in stats.values()):
            raise LLMError("Ни один агент-принцип не ответил. " + next(iter(stats.values()))["error"])
        return [stats[p.pid] for p in self.principles]

    def _classic(self, doc, reqs, findings):
        ui.step(4, "Проверка каждого требования (ISO 29148 п. 5.2.5, IEEE 830 п. 4.3)", "агент-Проверяющий, LLM")
        batches = [reqs[i:i + BATCH] for i in range(0, len(reqs), BATCH)]
        for bi, batch in enumerate(batches, 1):
            listing = "\n".join(f"{r.rid} (в документе: {r.doc_id or '—'}; раздел: {r.section}): «{r.quote}»" for r in batch)
            res: BatchReview = self.llm.generate(
                prompts.BASE_SYSTEM,
                prompts.REQ_CHECK_PROMPT.format(criteria=prompts.individual_criteria(), doc_block=prompts.doc_block(doc.text),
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

        ui.step(5, "Проверка набора требований целиком (ISO 29148 п. 5.2.6)", "агент-Системщик, LLM")
        known = "\n".join(f"- {f.req_ids or 'документ'}: {clean_inline(f.problem, 140)}" for f in findings)
        listing = "\n".join(f"{r.rid} ({r.doc_id or '—'}; {r.section}): {r.summary}" for r in reqs)
        sres: SetReview = self.llm.generate(
            prompts.BASE_SYSTEM,
            prompts.SET_CHECK_PROMPT.format(criteria=prompts.set_criteria(), doc_block=prompts.doc_block(doc.text),
                                            requirements=listing, known=known or "—"),
            SetReview, "проверка набора")
        valid = {r.rid for r in reqs}
        for iss in sres.issues:
            findings.append(self._make_finding(scope="set", source="llm", criterion=iss.criterion, severity=iss.severity,
                                               req_ids=[x for x in iss.req_ids if x in valid], quotes=iss.quotes,
                                               problem=iss.problem, suggestion=iss.suggestion, questions=iss.questions,
                                               type_=iss.type))
        ui.ok(f"Межтребовательных проблем: {len(sres.issues)}")

    # ------------------------------------------------------------------
    def _build_requirements(self, split: SplitResult, verifier: QuoteVerifier, doc: Document):
        reqs = []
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
                      questions, type_="", rule="", principles=None, agents=None):
        crit = norm_criterion(criterion)
        f = Finding(fid=self._next_fid(), scope=scope, source=source, criterion=crit,
                    severity=norm_severity(severity), req_ids=list(dict.fromkeys(req_ids)),
                    quotes=[q for q in quotes if q and q.strip()],
                    problem=(problem or "").strip(), suggestion=(suggestion or "").strip(),
                    questions=[q.strip() for q in questions if q and q.strip()], type=type_,
                    principles=list(principles) if principles else [ALL[crit][1]],
                    agents=list(agents or []))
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
            if f.status != "kept":
                continue
            verified, pages = [], []
            for q in f.quotes:
                m = verifier.find(q)
                if m.found:
                    verified.append(clean_inline(m.exact_text))
                    pages.append(doc.page_of(m.start))
                    # привязка находки к требованию по позиции цитаты
                    if not f.req_ids:
                        for s, e, rid in spans:
                            if s <= m.start < e or (m.start <= s and m.end >= e):
                                f.req_ids.append(rid)
                                break
            if not verified:
                f.status, f.drop_reason = "dropped_quote", "цитата не найдена в документе"
            else:
                f.quotes, f.pages = list(dict.fromkeys(verified)), pages
                # находка уровня требования без привязки к требованию — показываем в разделе набора
                if f.scope == "requirement" and not f.req_ids:
                    f.scope = "set"

    def _critic(self, doc, findings) -> CriticResult | None:
        live = [f for f in findings if f.status == "kept"]
        if not live:
            return None
        # пакеты по CRITIC_BATCH находок: длинный ответ не обрежется, а соседние по месту находки
        # (возможные дубли) попадают в один пакет
        ordered = sorted(live, key=lambda f: (sorted(f.req_ids) or ["~"], int(f.fid.split("-")[1])))
        parts = [ordered[i:i + CRITIC_BATCH] for i in range(0, len(ordered), CRITIC_BATCH)]
        block = prompts.doc_block(doc.text)
        results = []
        for n, part in enumerate(parts, 1):
            payload = [{"finding_id": f.fid, "источник": "правило" if f.source == "rule" else "ИИ",
                        "требования": f.req_ids or ["документ"], "пункты стандартов": f.principles,
                        "критичность": f.severity, "цитаты": f.quotes, "проблема": f.problem,
                        "предложение": clean_inline(f.suggestion, 200)} for f in part]
            try:
                results.append(self.llm.generate(
                    prompts.BASE_SYSTEM,
                    prompts.CRITIC_PROMPT.format(doc_block=block, findings=dumps(payload), part=f"{n} из {len(parts)}"),
                    CriticResult, f"критик {n}/{len(parts)}"))
            except LLMError as e:
                if "GEMINI_API_KEY" in str(e):
                    raise
                ui.warn(f"Критик (пакет {n}) не ответил — находки пакета оставлены без проверки: {clean_inline(str(e), 120)}")
        if not results:
            return None
        res = CriticResult(
            verdicts=[v for r in results for v in r.verdicts],
            can_start_development=all(r.can_start_development for r in results),
            verdict_text=" ".join(r.verdict_text for r in results[:2]),
            fix_first=list(dict.fromkeys(x for r in results for x in r.fix_first))[:7])
        by_id = {v.finding_id.strip(): v for v in res.verdicts}
        for f in live:
            v = by_id.get(f.fid)
            if v is None:
                continue  # нет вердикта — оставляем находку
            if not v.keep and f.type == "injection":
                continue  # внедрённые инструкции — детерминированная находка, Критик её не отменяет
            if not v.keep:
                f.status, f.drop_reason = "dropped_critic", clean_inline(v.reason, 300)
            else:
                f.severity = norm_severity(v.severity)
        # итог считаем ПОСЛЕ вердиктов: отклонённый критичный дефект не блокирует, повышенный до critical — блокирует
        res.can_start_development = res.can_start_development and \
            not any(f.status == "kept" and f.severity == "critical" for f in live)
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
                                               prompts.ANSWERS_PROMPT.format(doc_block=prompts.doc_block(doc.text), qa=dumps(qa)),
                                               AnswersResult, "учёт ответов")
        by_id = {f.fid: f for f in kept}
        answers = {x["finding_id"]: x for x in qa}
        for u in res.updates:
            f = by_id.get(u.finding_id.strip())
            if f and f.fid in answers:
                f.answer = {"question": answers[f.fid]["вопрос"], "answer": answers[f.fid]["ответ"],
                            "status": u.status, "comment": u.comment, "new_wording": u.new_wording}
        ui.ok(f"Ответы учтены: {len(res.updates)}")


# ----------------------------------------------------------------------
def _overlap(a: list, b: list) -> bool:
    """Есть ли пара цитат, где одна содержит другую (после нормализации)."""
    na = [normalize(x) for x in a if x]
    nb = [normalize(x) for x in b if x]
    return any(x and y and (x in y or y in x) for x in na for y in nb)


def merge_duplicates(findings: list) -> int:
    """Склеивает находки разных агентов об одном и том же месте документа.

    Одна и та же фраза («быстро») нарушает несколько принципов сразу: однозначность (ISO 5.2.5 c),
    проверяемость (ISO 5.2.5 g), IEEE 830 4.3.2 и 4.3.6, языковые критерии 5.2.7. Аналитику не нужно
    читать пять одинаковых замечаний: остаётся одна находка с перечнем всех нарушенных пунктов.
    Склеиваются находки об одних и тех же требованиях (наборы ID пересекаются или оба пусты) с
    пересекающимися цитатами. Текст поглощённой находки не теряется: он сохраняется в main.also и
    выводится в отчёте под основной находкой. Две находки словаря о РАЗНЫХ словах не склеиваются —
    у каждой свой вопрос аналитику. Возвращает число поглощённых находок.
    """
    live = [f for f in findings if f.status == "kept"]
    # главная находка — самая серьёзная; при равенстве ИИ (богаче текст), затем более ранняя
    live.sort(key=lambda f: (SEVERITY_ORDER[f.severity], f.source == "rule", int(f.fid.split("-")[1])))
    groups: list = []
    absorbed = 0
    orig = {id(f): set(f.req_ids) for f in live}  # место главной находки не «растёт» при склейках
    for f in live:
        target = None
        for g in groups:
            # противоречие никогда не склеивается с находками другого типа: у него две цитаты
            if (f.type == "contradiction") != (g.type == "contradiction"):
                continue
            if f.source == "rule" and g.source == "rule" and normalize(f.problem) != normalize(g.problem):
                continue
            # разные виды дефекта не склеиваются: пропуск ≠ формулировка; два разных пропуска у одного заголовка —
            # тоже разные находки (доступность, логирование, аудит)
            if (f.type or "") != (g.type or "") or (f.type == "gap" and normalize(g.problem)[:80] != normalize(f.problem)[:80]):
                continue
            same_place = (orig[id(g)] & orig[id(f)]) or (not orig[id(g)] and not orig[id(f)])
            if same_place and _overlap(g.quotes, f.quotes):
                target = g
                break
        if target is None:
            groups.append(f)
            continue
        if normalize(f.problem) != normalize(target.problem) and \
                all(normalize(f.problem) != normalize(p) for _, p in target.also):
            target.also.append(("; ".join(f.principles), f.problem))
        target.req_ids = list(dict.fromkeys(target.req_ids + f.req_ids))
        target.principles = list(dict.fromkeys(target.principles + f.principles))
        target.agents = list(dict.fromkeys(target.agents + f.agents))
        for q in f.questions:
            if len(target.questions) < 5 and all(normalize(q)[:60] != normalize(x)[:60] for x in target.questions):
                target.questions.append(q)
        if f.source != target.source:
            target.source = "rule+llm"
        f.status, f.drop_reason = "merged", f"объединено с {target.fid}"
        absorbed += 1
    return absorbed
