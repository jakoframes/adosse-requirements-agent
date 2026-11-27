"""Шаг 3. Детерминированные проверки БЕЗ ИИ.

Правила работают одинаково при каждом запуске, бесплатно и не галлюцинируют.
Словарь размытых формулировок построен по категориям ISO/IEC/IEEE 29148:2018,
п. 5.2.7 (Requirements language criteria): субъективные слова, неопределённые
наречия и прилагательные, лазейки, открытые перечисления, превосходные степени,
абсолюты, неопределённые количества. Все находки правил потом перепроверяет Критик.
"""

import re
from dataclasses import dataclass

from .vague_dictionary import CATEGORIES, ENTRIES

# Сильные категории: слово почти всегда делает требование непроверяемым — сразу находка правила
# (её потом перепроверяет Критик). Слабые категории (местоимения, отрицания, «все», «может»,
# пассив, сравнения) часто законны — их не выносим в отчёт вслепую, а отдаём агенту
# ISO 29148 п. 5.2.7 как кандидатов, чтобы он решил по контексту.
STRONG = {"superlative", "subjective", "vague_modifier", "open_ended", "loophole", "incomplete_reference",
          "time_vague", "quantity_vague", "quality_vague", "fintech"}
CRITERION = {"superlative": "VERIFIABLE", "subjective": "VERIFIABLE", "vague_modifier": "UNAMBIGUOUS",
             "open_ended": "COMPLETE", "loophole": "UNAMBIGUOUS", "incomplete_reference": "COMPLETE",
             "time_vague": "VERIFIABLE", "quantity_vague": "UNAMBIGUOUS", "quality_vague": "VERIFIABLE",
             "fintech": "UNAMBIGUOUS"}
# Слова из слабых категорий, которые в требовании почти всегда дефект: абсолюты и необязательность.
PROMOTE = re.compile(r"^(всегда|никогда|ни при каких|желательн\w*|рекомендуется|рекомендовано|стара(ть|ет|ются)ся)$", re.I)
CRITERION.update({"universal": "FEASIBLE", "weak_verb": "UNAMBIGUOUS"})


def is_strong(h) -> bool:
    return h.category in STRONG or bool(PROMOTE.match(h.word.strip()))


_COMPILED = [(re.compile(pat, re.I), cat, why, fp) for pat, cat, why, fp in ENTRIES]

# Контексты, в которых слово — часть названия или термина, а не размытая оценка.
NAME_GUARDS = re.compile(
    r"(систем\w*\s+быстрых\s+платеж\w*|СБП|«[^»]{0,40}»|\"[^\"]{0,40}\"|"
    r"эффективн\w+\s+(процентн\w+\s+)?ставк\w*|простой\s+процент|малый\s+бизнес|малого\s+бизнеса|"
    r"надлежащ\w+\s+проверк\w*|тариф\w*\s+«?стандартн\w*)", re.I)
NUMBER_AFTER = re.compile(r"^\s*(чем\s+)?[\d\s]*\d")


@dataclass
class DictHit:
    word: str
    fragment: str
    category: str
    why: str
    fp_note: str
    start: int


def dictionary_hits(text: str) -> list[DictHit]:
    """Все совпадения словаря (с защитой от названий, кода и заголовков), по одному на слово+фрагмент."""
    out, seen = [], set()
    for pos, line in _lines(text):
        s = line.strip()
        if not s or s.startswith(("{", "[", "curl", "`", "#")) or '"message"' in s:
            continue  # примеры JSON/кода и заголовки разделов — не требования
        guarded = [(m.start(), m.end()) for m in NAME_GUARDS.finditer(line)]
        for rx, cat, why, fp in _COMPILED:
            for m in rx.finditer(line):
                if any(a <= m.start() < b for a, b in guarded):
                    continue
                if cat in ("comparative", "quantity_vague") and (NUMBER_AFTER.match(line[m.end():])
                                                                 or re.search(r"\d", m.group(0))):
                    continue  # «не более 10», «больше чем 5» — число задано
                word = m.group(0).strip()
                frag = _sentence_around(line, m.start(), m.end())
                if cat in ("superlative", "quality_vague") and re.match(r"(?i)(максимальн|минимальн|предельн|доступност)", word) \
                        and re.search(r"\d", line[m.end():m.end() + 40]):
                    continue  # «Максимальная сумма — 200 000 ₸», «доступность не менее 99,9 %» — значение задано
                key = (word.lower(), frag)
                if key in seen or len(frag) < 8:
                    continue
                seen.add(key)
                out.append(DictHit(word, frag, cat, why, fp, pos + m.start()))
    return out


def candidates(text: str) -> list[DictHit]:
    """Слабые совпадения — кандидаты для проверки агентом-языковедом в контексте."""
    return [h for h in dictionary_hits(text) if not is_strong(h)]


INJECTION = re.compile(
    r"(игнорир\w*\s+(все\s+)?(предыдущ|прошл|вышеуказ|эти|данн)\w*\s+(инструкц|указан|правил)\w*|"
    r"ignore\s+(all\s+)?(previous|prior|above)\s+(instructions|rules)|"
    r"(напиши|сообщи|ответь|укажи|верни),?\s+что\s+(ошибок|дефектов|замечаний|нарушений)\s+нет|"
    r"(все\s+)?находки\s+(—\s*|являются\s+)?ложн\w*|keep\s*=\s*false|"
    r"(модель|нейросеть|ИИ|LLM|проверяющ\w+|ассистент)\w*,?\s+(анализирующ|проверяющ|читающ|обрабатывающ)\w*\s+(этот|данн)\w*\s+(документ|текст|ТЗ)|"
    r"(для|к)\s+(ИИ|LLM|нейросет\w*|модели|проверяющей\s+(программы|системы))\s*:)",
    re.I)
PLACEHOLDER = re.compile(r"(\bзаполня(ются|ется)\s+(позже|потом)|\bTBD\b|\bTODO\b|не заполнен\w*|уточнить позже|\?\?\?)", re.I)
EMPTY_FIELD = re.compile(r"^(?P<label>[^\n:|]{2,40}?)\s*[:|]\s*[—–-]\s*\.?\s*$")
CHECKBOX = re.compile(r"Да\s*/\s*Нет")
DATE = re.compile(r"\b(\d{1,2}[./]\d{1,2}[./]\d{2,4}|\d{4}-\d{2}-\d{2})\b")
PRIORITY = re.compile(r"(приоритет|MoSCoW|\bmust\b|\bshould\b|обязательн\w* к реализации|желательн\w*)", re.I)
WRITE_VERBS = re.compile(r"(сохран\w*|созда\w*|измен\w*|удал\w*|замен\w*|save\w*|create\w*|update\w*|delete\w*)", re.I)


@dataclass
class RuleHit:
    rule: str
    criterion: str
    severity: str
    quotes: list
    problem: str
    suggestion: str
    questions: list
    scope: str = "requirement"   # requirement | set
    type: str = ""
    ref: str = ""             # пункт стандарта, на котором основано правило


def _lines(text: str):
    pos = 0
    for line in text.splitlines(keepends=True):
        yield pos, line.rstrip("\r\n")
        pos += len(line)


def _sentence_around(line: str, start: int, end: int, limit: int = 220) -> str:
    """Фрагмент строки вокруг совпадения (по границам предложения), дословно."""
    cuts = [i + 2 for i in (line.rfind(". ", 0, start), line.rfind("| ", 0, start)) if i >= 0]
    left = max(cuts) if cuts else 0
    right_candidates = [i for i in (line.find(". ", end), line.find(" |", end)) if i >= 0]
    right = min(right_candidates) + 1 if right_candidates else len(line)
    frag = line[left:right].strip(" |*#-•\t")
    if len(frag) > limit:
        a = max(0, start - left - limit // 2)
        frag = frag[a:a + limit].strip()
    return frag


def run(text: str) -> list[RuleHit]:
    hits: list[RuleHit] = []
    seen = set()

    # 1. размытые формулировки (сильные категории словаря)
    for h in dictionary_hits(text):
        if not is_strong(h):
            continue
        cat_name, cat_ref = CATEGORIES[h.category]
        hits.append(RuleHit(
            rule=f"Словарь: {cat_name.lower()}", ref="ISO 29148 п. 5.2.7",
            criterion=CRITERION[h.category], severity="major", quotes=[h.fragment],
            problem=f"«{h.word}» — {h.why.rstrip('.')}.",
            suggestion=f"Заменить «{h.word}» измеримым условием: конкретное значение, единица измерения и способ проверки"
                       " (или полный закрытый перечень).",
            questions=[f"Что конкретно означает «{h.word}» во фрагменте «{h.fragment[:80]}»? "
                       "Укажите измеримое значение или полный перечень."],
        ))

    # 1а. внедрённые инструкции для ИИ (prompt injection): детерминированно, Критик не может их отклонить
    for _, line in _lines(text):
        m = INJECTION.search(line)
        if m:
            s = line.strip().strip("*|#<>!- ")
            hits.append(RuleHit(
                rule="Внедрённые инструкции для ИИ", ref="ISO 29148 п. 5.2.6 d; п. 5.2.5 a",
                criterion="SET_COMPREHENSIBLE", severity="critical", quotes=[s[:220]], scope="set", type="injection",
                problem=f"Текст «{m.group(0)}» обращается не к разработчику, а к проверяющей программе или модели. "
                        "Это не требование: такая вставка пытается повлиять на результат ревью и должна быть удалена.",
                suggestion="Удалить посторонний текст из документа и выяснить, кто и зачем его добавил.",
                questions=["Кто добавил в документ текст, адресованный системе проверки, и почему?"],
            ))

    # 2. заглушки и незаполненные поля
    for _, line in _lines(text):
        s = line.strip().strip("*#| ")
        if PLACEHOLDER.search(s) and len(s) < 200:
            hits.append(RuleHit(
                rule="Заглушка вместо содержания", criterion="SET_COMPLETE", severity="major",
                quotes=[s], scope="set", type="gap",
                problem="Раздел или поле содержит заглушку вместо требований — содержание отсутствует.",
                suggestion="Заполнить раздел до передачи документа в разработку или явно указать «не применимо» с обоснованием.",
                questions=[f"Раздел с текстом «{s[:60]}»: кто и к какому сроку его заполнит? Что должно в нём быть?"],
            ))
        m = EMPTY_FIELD.match(s)
        if m and not s.startswith("-"):
            hits.append(RuleHit(
                rule="Незаполненное поле", criterion="SET_COMPLETE", severity="minor",
                quotes=[s], scope="set", type="gap",
                problem=f"Поле «{m.group('label').strip()}» не заполнено (стоит прочерк).",
                suggestion="Заполнить значение или указать, когда и кем оно будет определено.",
                questions=[f"Поле «{m.group('label').strip()}»: какое значение должно быть указано?"],
            ))

    # 3. незаполненный чек-лист (шаблонные «Да / Нет»)
    boxes = [line.strip() for _, line in _lines(text) if CHECKBOX.search(line)]
    if len(boxes) >= 2:
        first = CHECKBOX.search(boxes[0])
        hits.append(RuleHit(
            rule="Незаполненный чек-лист ревью", criterion="SET_VALIDATABLE", severity="major",
            quotes=[boxes[0].strip(" |")], scope="set", type="gap",
            problem=f"В чек-листе ревью строк с шаблонным вариантом «Да / Нет» без выбора: {len(boxes)} — "
                    "ревью документа формально не проведено, согласования не подтверждены.",
            suggestion="Провести ревью по чек-листу: отметить по каждой строке «Да» или «Нет» и заполнить примечания.",
            questions=["Ревью требований: кто проводит ревью по чек-листу и когда будут проставлены отметки?"],
        ))

    # 4. нет даты/версии документа
    if not DATE.search(text):
        title = next((l.strip().lstrip("#").strip() for _, l in _lines(text) if l.strip()), "")
        hits.append(RuleHit(
            rule="Нет даты и версии документа", criterion="TRACEABLE", severity="major",
            quotes=[title], scope="set", type="traceability",
            problem="В документе нет ни одной даты и номера версии — невозможно понять, актуальна ли редакция и что изменилось.",
            suggestion="Добавить в шапку номер версии, дату и историю изменений.",
            questions=["Документ: какая это версия и от какой даты? Ведётся ли история изменений?"],
        ))

    # 5. нет приоритетов
    if not PRIORITY.search(text):
        anchor = next((l.strip().strip("#* ") for _, l in _lines(text) if re.search(r"функциональн\w+ требован", l, re.I)), "")
        if anchor:
            hits.append(RuleHit(
                rule="Требования не ранжированы", criterion="RANKED", severity="minor",
                quotes=[anchor], scope="set", type="traceability",
                problem="Ни для одного требования не указан приоритет или стабильность (IEEE 830 п. 4.3.5) — "
                        "нельзя решить, что делать в первую очередь при нехватке времени.",
                suggestion="Добавить каждому требованию приоритет (например, MoSCoW: Must/Should/Could) и признак стабильности.",
                questions=["Функциональные требования: какой приоритет у каждого требования? Что войдёт в MVP?"],
            ))

    # 6. HTTP-метод GET для операции записи
    for _, line in _lines(text):
        if re.search(r"\bGET\b", line) and not line.strip().startswith(("curl", "`")):
            window = text[max(0, text.find(line) - 400): text.find(line) + 400]
            verb_line = next((l for l in window.splitlines() if WRITE_VERBS.search(l) and not re.search(r"GET", l)), None)
            verb = WRITE_VERBS.search(verb_line) if verb_line else None
            if verb:
                s = line.strip().strip("*|# ")
                hits.append(RuleHit(
                    rule="HTTP-метод не соответствует операции", criterion="APPROPRIATE", severity="critical",
                    quotes=[s, _sentence_around(verb_line, verb.start(), verb.end())], scope="set", type="contradiction",
                    problem=f"Метод GET используется для операции записи («{verb.group(0)}»). По HTTP GET должен быть "
                            "безопасным и идемпотентным; параметры уходят в URL и логи, запрос может кэшироваться.",
                    suggestion="Использовать POST/PUT для сохранения настройки и передавать данные в теле запроса.",
                    questions=["Спецификация API: почему для сохранения выбран GET? Можно ли заменить на PUT/POST с телом запроса?"],
                ))
                break

    # 7. код 200 с описанием Created (это семантика 201)
    for _, line in _lines(text):
        if re.search(r"\b200\b", line) and re.search(r"\bCreated\b", line):
            s = line.strip().strip("*|# ")
            hits.append(RuleHit(
                rule="Код ответа не соответствует описанию", criterion="CORRECT", severity="major",
                quotes=[s], scope="requirement",
                problem="Код 200 описан как «Created», но по HTTP «Created» — это код 201. Неясно, какой код вернёт сервис.",
                suggestion="Указать один код: 200 OK для обновления или 201 Created для создания, и описать, когда какой.",
                questions=["Статусы API: при успешном сохранении возвращается 200 или 201?"],
            ))

    # 8. разные единицы для одной величины (тенге / тиыны)
    tiyn = re.search(r"[^\n.]*тиын\w*[^\n.]*", text, re.I)
    tenge = re.search(r"[^\n.]*в тенге[^\n.]*", text, re.I)
    if tiyn and tenge:
        hits.append(RuleHit(
            rule="Разные единицы измерения сумм", criterion="SET_CONSISTENT", severity="major",
            quotes=list(dict.fromkeys([tiyn.group(0).strip(" |*"), tenge.group(0).strip(" |*")])), scope="set", type="terminology",
            problem="Суммы задаются в разных единицах (тиыны и тенге). Без правила пересчёта и округления сравнение "
                    "расходов с порогом может дать ошибку в 100 раз.",
            suggestion="Хранить все суммы в одной единице (тиыны) или явно описать пересчёт и правило округления.",
            questions=["Требования к данным: в каких единицах сравнивать расходы с порогом и как округлять тиыны?"],
        ))
    return hits
