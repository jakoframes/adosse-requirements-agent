"""Шаг 7. Отчёт на русском языке в Markdown."""

import re
from collections import Counter, OrderedDict
from datetime import datetime

from . import AGENT_NAME
from .criteria import ALL, SEVERITY, SEVERITY_ORDER, label
from .quotes import clean_inline, normalize

SEV_ICON = {"critical": "🔴", "major": "🟠", "minor": "🟡"}
SOURCE = {"rule": "правило (без ИИ)", "llm": "ИИ", "rule+llm": "правило + ИИ"}
TYPE_TITLES = OrderedDict([
    ("contradiction", "Противоречия между требованиями"),
    ("gap", "Пропуски и незаполненные разделы"),
    ("duplicate", "Дубли и повторы"),
    ("terminology", "Терминология и единицы измерения"),
    ("traceability", "Трассируемость, версия и приоритеты"),
    ("other", "Прочее"),
])


def _esc(s: str) -> str:
    return clean_inline(s).replace("|", "\\|")


def _sort(fs):
    return sorted(fs, key=lambda f: (SEVERITY_ORDER[f.severity], int(f.fid.split("-")[1])))


def _where(f, reqs_by_id, page_known: bool) -> str:
    parts = []
    for rid in f.req_ids:
        r = reqs_by_id.get(rid)
        if r:
            parts.append(f"{rid}" + (f" ({r.doc_id})" if r.doc_id else "") + f", раздел «{r.section}»")
    if not parts:
        parts.append("документ в целом")
    pages = sorted({p for p in f.pages if p})
    if page_known and pages:
        parts.append("стр. " + ", ".join(map(str, pages)))
    return "; ".join(parts)


def _finding_block(f, reqs_by_id, page_known) -> list:
    src = SOURCE.get(f.source, f.source)
    out = [f"**{f.fid}** · {SEV_ICON[f.severity]} {SEVERITY[f.severity]} · **{ALL[f.criterion][0]}** · источник: {src}", ""]
    out.append(f"- **Место:** {_where(f, reqs_by_id, page_known)}")
    if f.principles:
        refs = f.principles if len(f.principles) <= 6 else f.principles[:6] + [f"и ещё {len(f.principles) - 6}"]
        out.append(f"- **Нарушенные пункты стандартов:** {'; '.join(refs)}")
    for q in f.quotes:
        out.append(f"- **Цитата:** «{clean_inline(q)}»")
    out.append(f"- **Почему это дефект:** {clean_inline(f.problem)}")
    for refs, text in f.also[:3]:
        out.append(f"  - *Также ({_esc(refs)}):* {clean_inline(text, 400)}")
    if len(f.also) > 3:
        out.append(f"  - *Ещё {len(f.also) - 3} замечания о том же месте — см. приложение В.*")
    if f.suggestion:
        out.append(f"- **Предлагаемая формулировка:** {clean_inline(f.suggestion)}")
    if f.questions:
        out.append(f"- **Вопрос аналитику:** " + " ".join(clean_inline(q) for q in f.questions))
    if f.answer:
        st = {"resolved": "снят", "partially": "снят частично", "open": "не снят"}.get(f.answer["status"], f.answer["status"])
        out.append(f"- **Ответ аналитика:** «{clean_inline(f.answer['answer'])}» → дефект {st}. {clean_inline(f.answer['comment'])}")
        if f.answer.get("new_wording"):
            out.append(f"- **Формулировка с учётом ответа:** {clean_inline(f.answer['new_wording'])}")
    out.append("")
    return out


def build(result, input_path: str, model: str, version: str) -> str:
    doc, reqs = result.document, result.requirements
    reqs_by_id = {r.rid: r for r in reqs}
    kept = [f for f in result.findings if f.status == "kept"]
    dropped = [f for f in result.findings if f.status not in ("kept", "merged")]
    merged = [f for f in result.findings if f.status == "merged"]
    principles_mode = getattr(result, "mode", "classic") == "principles"
    page_known = bool(doc.pages)
    st = result.stats
    L = []

    # ---------- заголовок ----------
    L += [f"# Отчёт о статической проверке требований", "",
          f"> Документ: **{_esc(doc.name)}**  ", f"> Сформирован автоматически агентом {AGENT_NAME}.", ""]

    # ---------- коротко: итог для того, кто читает только первый экран ----------
    sev0 = Counter(f.severity for f in kept)
    c0 = result.critic
    start_ok = (c0.can_start_development if c0 else True) and sev0["critical"] == 0
    n_q = len({clean_inline(q) for f in kept for q in f.questions})
    L += ["## Коротко", "",
          ("✅ **Документ можно передавать в разработку** (с учётом замечаний)." if start_ok else
           "❌ **Начинать разработку и тестирование по документу в текущем виде нельзя.**"), "",
          f"Требований: **{len(reqs)}** · нарушений: **{len(kept)}** "
          f"(🔴 {sev0['critical']} / 🟠 {sev0['major']} / 🟡 {sev0['minor']}) · вопросов аналитику: **{n_q}**", ""]
    top = _sort([f for f in kept if f.severity == "critical"])[:7]
    if top:
        L += ["**Исправить в первую очередь:**", ""]
        for f in top:
            L.append(f"- **{f.fid}** — {clean_inline(f.problem, 160)} *(цитата: «{clean_inline(f.quotes[0], 70) if f.quotes else '—'}»)*")
        L.append("")
    if getattr(result, "mode", "") == "offline":
        L += ["⚠️ **Режим без ИИ:** проверены только словарь размытых формулировок и структурные правила. "
              "Это не полный вердикт: агенты-принципы ISO 29148 / IEEE 830 и Критик не запускались.", ""]
    L += ["Подробности — в разделах ниже; полный итог Критика — в разделе 7.", ""]

    # ---------- 1. паспорт ----------
    L += ["## 1. Паспорт прогона", "", "| Параметр | Значение |", "| :--- | :--- |",
          f"| Название документа | {_esc(doc.name)} |",
          f"| Входной файл | `{input_path}` ({doc.path.suffix.lstrip('.').upper()}"
          + (f", {len(doc.pages)} стр." if page_known else "") + ") |",
          f"| Дата и время прогона | {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M UTC%z')} |",
          f"| Модель | `{model}` |",
          f"| Версия агента | `{version}` |",
          f"| Вызовов ИИ / токенов вход / выход | {st.get('llm_calls')} / {st.get('input_tokens')} / {st.get('output_tokens')} |",
          f"| Длительность | {st.get('duration_s')} с |",
          f"| Режим | {'интерактивный (с вопросами аналитику)' if result.interactive else 'пакетный'}; "
          f"{ {'principles': 'агенты-принципы', 'classic': 'классический', 'offline': 'без ИИ (только правила)'}.get(getattr(result, 'mode', ''), '') } |",
          ""]
    if getattr(result, "mode", "") == "offline":
        L += ["Конвейер (режим без ИИ): Чтение → Словарь и правила без ИИ → Сверка цитат кодом → Отчёт.", ""]
    elif principles_mode:
        L += ["Конвейер: Чтение → Нарезка (ИИ) → Словарь и правила без ИИ → "
              f"{len(result.agent_stats)} агентов-принципов (по одному на пункт ISO/IEC/IEEE 29148:2018 и IEEE Std 830-1998) → "
              "Сверка цитат кодом → Склейка дублей → Критик (ИИ) → Отчёт.", ""]
    else:
        L += ["Конвейер: Чтение → Нарезка (ИИ) → Правила без ИИ → Проверка каждого требования (ИИ) → "
              "Проверка набора (ИИ) → Критик (сверка цитат кодом + ИИ) → Отчёт.", ""]

    # ---------- 2. нарезка ----------
    L += ["## 2. Как агент нарезал требования", "",
          "Идентификаторы R-… присвоены агентом; если в документе был свой номер, он указан во втором столбце. "
          "Полная дословная цитата каждого требования приведена в разделе 3.", "",
          "| ID в отчёте | ID в документе | Раздел | Краткая формулировка |" + (" Стр. |" if page_known else ""),
          "| :--- | :--- | :--- | :--- |" + (" :---: |" if page_known else "")]
    for r in reqs:
        row = f"| {r.rid} | {_esc(r.doc_id) or '—'} | {_esc(r.section)} | {_esc(r.summary)} |"
        if page_known:
            row += f" {r.page or '—'} |"
        L.append(row)
    L.append("")

    # ---------- 3. каждое требование ----------
    L += ["## 3. Проверка каждого требования", "",
          "Критерии: ISO/IEC/IEEE 29148:2018 п. 5.2.5 и IEEE Std 830-1998 п. 4.3 (см. приложение А).", ""]
    for r in reqs:
        own = _sort([f for f in kept if f.scope == "requirement" and r.rid in f.req_ids])
        also = [f.fid for f in _sort([f for f in kept if f.scope == "set" and r.rid in f.req_ids])]
        head = f"### {r.rid}" + (f" · {r.doc_id}" if r.doc_id else "") + f" — {clean_inline(r.summary)}"
        L += [head, "", f"> «{clean_inline(r.quote)}»  ", f"> Раздел: {r.section}" + (f", стр. {r.page}" if r.page else ""), ""]
        if not r.quote_found:
            L += ["⚠️ Цитата требования не найдена в документе дословно (возможен перенос строк в PDF).", ""]
        if not own:
            L.append("✅ Нарушений критериев отдельного требования не выявлено." if not also else
                     "✅ Отдельных нарушений нет.")
        else:
            L.append(f"❌ Нарушений: {len(own)}")
            L.append("")
            for f in own:
                L += _finding_block(f, reqs_by_id, page_known)
        if also:
            L.append(f"↪ Связано с проблемами набора: {', '.join(also)} (см. раздел 4).")
        L.append("")

    # ---------- 4. набор ----------
    L += ["## 4. Проверка всего набора требований", "",
          "Критерии: ISO/IEC/IEEE 29148:2018 п. 5.2.6; IEEE Std 830-1998 п. 4.3.4–4.3.8.", ""]
    set_f = [f for f in kept if f.scope == "set"]
    if not set_f:
        L += ["Проблем уровня набора не выявлено.", ""]
    for t, title in TYPE_TITLES.items():
        group = _sort([f for f in set_f if (f.type if f.type in TYPE_TITLES else "other") == t])
        if not group:
            continue
        L += [f"### 4.{list(TYPE_TITLES).index(t) + 1}. {title} ({len(group)})", ""]
        for f in group:
            L += _finding_block(f, reqs_by_id, page_known)

    # ---------- 5. вопросы ----------
    L += ["## 5. Вопросы для уточнения к аналитику", "",
          "Вопросы упорядочены по критичности дефекта. Ответы на них нужны до начала разработки.", ""]
    seen, n = set(), 0
    for sev in ("critical", "major", "minor"):
        group = _sort([f for f in kept if f.severity == sev and f.questions])
        lines = []
        for f in group:
            for q in f.questions:
                key = normalize(q)
                if key in seen:
                    continue
                seen.add(key)
                n += 1
                where = ", ".join(f.req_ids) or "документ"
                ctx = f" *(цитата: «{clean_inline(f.quotes[0], 80)}»; {f.principles[0] if f.principles else ''})*" if f.quotes else ""
                line = f"{n}. **[{where} · {f.fid}]** {clean_inline(q)}{ctx}"
                if f.answer and clean_inline(q) == clean_inline(f.answer["question"]):
                    line += f"  \n   ↳ *Ответ аналитика:* «{clean_inline(f.answer['answer'])}»"
                lines.append(line)
        if lines:
            L += [f"### {SEV_ICON[sev]} {SEVERITY[sev]} ({len(lines)})", ""] + lines + [""]

    # ---------- 6. сводка ----------
    crit = _sort([f for f in kept if f.severity == "critical"])
    req_with = {rid for f in kept for rid in f.req_ids}
    sev_c = Counter(f.severity for f in kept)
    L += ["## 6. Сводка", "", "| Показатель | Значение |", "| :--- | ---: |",
          f"| Требований выделено | {len(reqs)} |",
          f"| Требований с нарушениями | {len(req_with)} |",
          f"| Подтверждённых нарушений всего | {len(kept)} |",
          f"| — критичных 🔴 | {sev_c['critical']} |",
          f"| — существенных 🟠 | {sev_c['major']} |",
          f"| — незначительных 🟡 | {sev_c['minor']} |",
          f"| Найдено правилами без ИИ / ИИ / обоими | {sum(f.source == 'rule' for f in kept)} / "
          f"{sum(f.source == 'llm' for f in kept)} / {sum(f.source == 'rule+llm' for f in kept)} |",
          f"| Отброшено при сверке цитат / Критиком | {st.get('dropped_quote', 0)} / {st.get('dropped_critic', 0)} |",
          f"| Склеено дублей (одна проблема — несколько пунктов) | {st.get('merged', 0)} |",
          f"| Вопросов аналитику | {n} |", ""]
    by_ref = Counter(ref.strip() for f in kept
                     for ref in (f.principles or ALL[f.criterion][1].split(";")) for ref in ref.split(";") if ref.strip())
    L += ["**Нарушения по пунктам стандартов** (одна находка может нарушать несколько пунктов)", "",
          "| Пункт стандарта | Нарушений |", "| :--- | ---: |"]
    for ref, cnt in sorted(by_ref.items(), key=lambda x: (not x[0].startswith("ISO"), x[0])):
        L.append(f"| {_esc(ref)} | {cnt} |")
    if principles_mode and result.agent_stats:
        L += ["", "**Работа агентов-принципов**", "",
              "«Нашёл» — сколько дефектов агент выдал; «Подтверждено» — сколько вошло в отчёт (сам или склеенным в общую "
              "находку). Разница — дубли и находки, отсеянные сверкой цитат и Критиком.", "",
              "| Агент | Пункт | Нашёл | Подтверждено после проверки |", "| :--- | :--- | ---: | ---: |"]
        for a in result.agent_stats:
            got = "ошибка: " + _esc(a["error"]) if a.get("error") else str(a["raw"])
            L.append(f"| {_esc(a['name'])} | {_esc(a['ref'])} | {got} | {a['kept']} |")
    L += ["", "**Критичные дефекты (непроверяемые, противоречивые, неполные формулировки)**", ""]
    if not crit:
        L.append("Критичных дефектов не выявлено.")
    for f in crit:
        where = ", ".join(f"{rid}" + (f" ({reqs_by_id[rid].doc_id})" if reqs_by_id.get(rid) and reqs_by_id[rid].doc_id else "")
                          for rid in f.req_ids) or "документ"
        L.append(f"- **{f.fid}** [{where}] {ALL[f.criterion][0]}: {clean_inline(f.problem, 220)}")
    L.append("")

    # ---------- 7. итог ----------
    c = result.critic
    can_start = (c.can_start_development if c else True) and sev_c["critical"] == 0
    L += ["## 7. Итог", ""]
    if can_start:
        L.append("✅ **Документ можно передавать в разработку и тестирование** (с учётом замечаний ниже).")
    else:
        L.append("❌ **Начинать разработку и тестирование по документу в текущем виде нельзя.**")
    L.append("")
    if c:
        L += [clean_inline(c.verdict_text), "", "**Что исправить в первую очередь:**", ""]
        L += [f"{i}. {clean_inline(x)}" for i, x in enumerate(c.fix_first, 1)]
        L.append("")

    # ---------- приложения ----------
    L += ["## Приложение А. Методика", ""]
    if principles_mode:
        from .principles import PRINCIPLES
        L += ["Каждый пункт стандартов проверял отдельный агент со своим набором вопросов:", ""]
        for p in PRINCIPLES:
            L.append(f"- **{p.ref} — {p.name}** ({'набор' if p.scope == 'set' else 'каждое требование'}): {p.definition}")
    else:
        L += ["Каждое требование проверялось по критериям отдельного требования, набор — по критериям набора:", ""]
        for code, (name, ref, desc) in ALL.items():
            L.append(f"- **{name}** ({ref}) — {desc}.")
    L += ["", "Правила без ИИ: словарь размытых формулировок по категориям ISO 29148 п. 5.2.7, поиск заглушек и "
          "незаполненных полей, незаполненного чек-листа, отсутствия версии/даты и приоритетов, несоответствия HTTP-метода "
          "и кодов ответа, разных единиц сумм.",
          "Защита от галлюцинаций: каждая цитата ищется программой в исходном тексте (точное и нечёткое сравнение); "
          "находки с ненайденной цитатой отбрасываются. Затем агент-Критик отсеивает ложные срабатывания и дубли.", ""]
    if dropped:
        L += ["## Приложение Б. Отброшенные находки (прозрачность Критика)", "",
              "| ID | Источник | Причина | Суть |", "| :--- | :--- | :--- | :--- |"]
        for f in dropped:
            src = SOURCE.get(f.source, f.source)
            L.append(f"| {f.fid} | {src} | {_esc(f.drop_reason)} | {_esc(clean_inline(f.problem, 160))} |")
        L.append("")
    if merged:
        L += ["## Приложение В. Склеенные дубли", "",
              "Эти находки описывают то же место, что и основная находка; их пункты стандартов перенесены в неё.", "",
              "| ID | Объединено с | Пункты | Суть |", "| :--- | :--- | :--- | :--- |"]
        for f in merged:
            L.append(f"| {f.fid} | {_esc(f.drop_reason.replace('объединено с ', ''))} | {_esc('; '.join(f.principles))} | "
                     f"{_esc(clean_inline(f.problem, 140))} |")
        L.append("")
    return "\n".join(L)
