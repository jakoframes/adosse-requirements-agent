"""Критерии качества требований: ISO/IEC/IEEE 29148:2018 и IEEE Std 830-1998.

Один справочник используется и в промптах, и в отчёте, чтобы коды критериев
везде означали одно и то же.
"""

# code -> (название по-русски, ссылка на стандарт, краткое определение)
INDIVIDUAL = {
    "NECESSARY": ("Необходимость", "ISO 29148 п. 5.2.5 a",
                  "требование нужно: без него теряется возможность или свойство системы; не дублирует другое"),
    "APPROPRIATE": ("Уместность (нет лишних проектных решений)", "ISO 29148 п. 5.2.5 b",
                    "уровень детализации соответствует уровню документа; требование говорит ЧТО нужно, а не КАК реализовать, если способ не обязателен"),
    "UNAMBIGUOUS": ("Однозначность", "ISO 29148 п. 5.2.5 c, п. 5.2.7; IEEE 830 п. 4.3.2",
                    "допускается ровно одно толкование; нет размытых слов, неопределённых терминов, двусмысленных ссылок"),
    "COMPLETE": ("Полнота", "ISO 29148 п. 5.2.5 d; IEEE 830 п. 4.3.3",
                 "достаточно информации, чтобы реализовать и проверить: заданы условия, значения, единицы, реакция на ошибки и граничные случаи"),
    "SINGULAR": ("Единичность", "ISO 29148 п. 5.2.5 e",
                 "одно требование описывает одну возможность; нет нескольких требований, склеенных в одно"),
    "FEASIBLE": ("Осуществимость", "ISO 29148 п. 5.2.5 f",
                 "реализуемо в рамках известных ограничений (технологии, время, интеграции)"),
    "VERIFIABLE": ("Проверяемость", "ISO 29148 п. 5.2.5 g; IEEE 830 п. 4.3.6",
                   "выполнение можно доказать тестом, анализом, инспекцией или демонстрацией; измеримость повышает проверяемость"),
    "CORRECT": ("Корректность", "ISO 29148 п. 5.2.5 h; IEEE 830 п. 4.3.1",
                "точно отражает потребность; факты, числа, коды и примеры верны и согласуются с остальным текстом"),
    "CONFORMING": ("Соответствие шаблону", "ISO 29148 п. 5.2.5 i",
                   "оформлено по принятому шаблону и стилю: есть идентификатор, единый формат, термины как в глоссарии"),
}

SET = {
    "SET_COMPLETE": ("Полнота набора", "ISO 29148 п. 5.2.6 a; IEEE 830 п. 4.3.3",
                     "набор покрывает все нужные сценарии, ошибки, роли, данные, интерфейсы; нет пустых разделов и TBD"),
    "SET_CONSISTENT": ("Непротиворечивость набора", "ISO 29148 п. 5.2.6 b; IEEE 830 п. 4.3.4",
                       "требования не противоречат друг другу; термины, единицы и значения едины во всём документе"),
    "SET_FEASIBLE": ("Осуществимость набора", "ISO 29148 п. 5.2.6 c",
                     "весь набор реализуем вместе в рамках ограничений"),
    "SET_COMPREHENSIBLE": ("Понятность набора", "ISO 29148 п. 5.2.6 d",
                           "ясно, что ожидается от системы и как требования связаны между собой"),
    "SET_VALIDATABLE": ("Возможность валидации", "ISO 29148 п. 5.2.6 e",
                        "можно подтвердить, что набор удовлетворит потребности заказчика (критерии приёмки, согласование)"),
    "RANKED": ("Ранжирование по важности/стабильности", "IEEE 830 п. 4.3.5",
               "для требований указан приоритет и/или стабильность"),
    "MODIFIABLE": ("Модифицируемость", "IEEE 830 п. 4.3.7",
                   "оглавление, указатель и перекрёстные ссылки, нет избыточности, каждое требование записано отдельно — документ легко менять без рассинхронизации"),
    "TRACEABLE": ("Трассируемость", "IEEE 830 п. 4.3.8",
                  "у требований есть идентификаторы и связь с источником/целью и с тестами"),
}

ALL = {**INDIVIDUAL, **SET}

SEVERITY = {
    "critical": "Критично",
    "major": "Существенно",
    "minor": "Незначительно",
}
SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2}


def norm_criterion(code: str) -> str:
    code = (code or "").strip().upper().replace(" ", "_").replace("-", "_")
    if code in ALL:
        return code
    # мягкое сопоставление на случай, если модель вернула вариант названия
    aliases = {
        "AMBIGUOUS": "UNAMBIGUOUS", "AMBIGUITY": "UNAMBIGUOUS", "VERIFIABILITY": "VERIFIABLE",
        "TESTABLE": "VERIFIABLE", "CONSISTENT": "SET_CONSISTENT", "CONSISTENCY": "SET_CONSISTENT",
        "COMPLETENESS": "COMPLETE", "CORRECTNESS": "CORRECT", "NECESSITY": "NECESSARY",
        "DESIGN": "APPROPRIATE", "SINGULARITY": "SINGULAR", "FEASIBILITY": "FEASIBLE",
        "COMPREHENSIBLE": "SET_COMPREHENSIBLE", "VALIDATABLE": "SET_VALIDATABLE",
        "TRACEABILITY": "TRACEABLE", "MODIFIABILITY": "MODIFIABLE", "RANKING": "RANKED", "PRIORITY": "RANKED",
        "CONFORMANCE": "CONFORMING", "APPROPRIATENESS": "APPROPRIATE", "REDUNDANT": "MODIFIABLE",
    }
    return aliases.get(code, "CORRECT")


def norm_severity(sev: str) -> str:
    sev = (sev or "").strip().lower()
    if sev in SEVERITY:
        return sev
    if sev.startswith("крит") or sev in ("high", "blocker"):
        return "critical"
    if sev.startswith("незн") or sev == "low":
        return "minor"
    return "major"


def criteria_prompt_block(kind: str = "all") -> str:
    src = {"individual": INDIVIDUAL, "set": SET}.get(kind, ALL)
    return "\n".join(f"- {code} — {name} ({ref}): {desc}" for code, (name, ref, desc) in src.items())


def label(code: str) -> str:
    name, ref, _ = ALL.get(code, ("Иное", "", ""))
    return f"{name} ({ref})" if ref else name
