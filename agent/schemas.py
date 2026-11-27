"""Схемы структурированных ответов модели (JSON) и внутренние структуры."""

from dataclasses import dataclass, field

from pydantic import BaseModel, Field


# ---------- ответы LLM ----------

class ExtractedRequirement(BaseModel):
    doc_id: str = Field(description="Идентификатор требования в документе (например «Ф-1», «Шаг 3»); пустая строка, если номера нет")
    section: str = Field(description="Раздел документа, где находится требование (заголовок)")
    kind: str = Field(description="Тип: functional, nonfunctional, data, integration, ui, api, acceptance, process, other")
    quote: str = Field(description="ДОСЛОВНАЯ цитата требования из документа, символ в символ")
    summary: str = Field(description="Краткая формулировка требования своими словами, до 15 слов")


class SplitResult(BaseModel):
    document_title: str
    requirements: list[ExtractedRequirement]


class Issue(BaseModel):
    criterion: str = Field(description="Код критерия из списка")
    severity: str = Field(description="critical | major | minor")
    quote: str = Field(description="Минимальный ДОСЛОВНЫЙ фрагмент документа, в котором виден дефект")
    problem: str = Field(description="Конкретно: в чём дефект и почему это нарушение критерия")
    suggestion: str = Field(description="Предлагаемая исправленная формулировка требования")
    questions: list[str] = Field(description="Конкретные вопросы аналитику, чтобы устранить дефект")


class RequirementReview(BaseModel):
    req_id: str
    issues: list[Issue]


class BatchReview(BaseModel):
    reviews: list[RequirementReview]


class SetIssue(BaseModel):
    type: str = Field(description="contradiction | gap | duplicate | terminology | traceability | other")
    criterion: str = Field(description="Код критерия набора из списка")
    severity: str = Field(description="critical | major | minor")
    req_ids: list[str] = Field(description="ID требований (R-…), которых касается проблема; пусто, если касается документа в целом")
    quotes: list[str] = Field(description="ДОСЛОВНЫЕ фрагменты документа (для противоречия — минимум два)")
    problem: str
    suggestion: str
    questions: list[str]


class SetReview(BaseModel):
    issues: list[SetIssue]


class PrincipleIssue(BaseModel):
    req_ids: list[str] = Field(description="ID требований (R-…); пусто, если нарушение касается документа в целом")
    quotes: list[str] = Field(description="ДОСЛОВНЫЕ фрагменты документа; для противоречия — минимум два")
    severity: str = Field(description="critical | major | minor")
    problem: str = Field(description="Что нарушено и почему это нарушение именно этого принципа; последствие")
    suggestion: str = Field(description="Готовая исправленная формулировка")
    questions: list[str] = Field(description="1–3 закрытых вопроса аналитику")


class PrincipleReview(BaseModel):
    issues: list[PrincipleIssue]


class CriticVerdict(BaseModel):
    finding_id: str
    keep: bool
    severity: str = Field(description="critical | major | minor — уточнённая критичность")
    reason: str = Field(description="Короткое обоснование решения")


class CriticResult(BaseModel):
    verdicts: list[CriticVerdict]
    can_start_development: bool
    verdict_text: str = Field(description="2–4 предложения: можно ли начинать разработку и тестирование и почему")
    fix_first: list[str] = Field(description="Что исправить в первую очередь: 3–7 пунктов со ссылками на ID находок/требований")


class AnswerUpdate(BaseModel):
    finding_id: str
    status: str = Field(description="resolved | partially | open")
    comment: str = Field(description="Как ответ аналитика меняет вывод")
    new_wording: str = Field(description="Исправленная формулировка требования с учётом ответа; пусто, если не применимо")


class AnswersResult(BaseModel):
    updates: list[AnswerUpdate]


# ---------- внутренние структуры ----------

@dataclass
class Requirement:
    rid: str
    doc_id: str
    section: str
    kind: str
    quote: str
    summary: str
    page: int | None = None
    quote_found: bool = True


@dataclass
class Finding:
    fid: str
    scope: str                 # "requirement" | "set"
    source: str                # "llm" | "rule"
    criterion: str
    severity: str
    req_ids: list
    quotes: list               # дословные фрагменты (уже сверенные с документом)
    problem: str
    suggestion: str
    questions: list
    type: str = ""             # для набора: contradiction / gap / ...
    pages: list = field(default_factory=list)
    status: str = "kept"       # kept | dropped_quote | dropped_critic
    drop_reason: str = ""
    answer: dict | None = None  # ответ аналитика в интерактивном режиме
    principles: list = field(default_factory=list)  # пункты стандартов (ref), которые нарушены
    agents: list = field(default_factory=list)      # ID агентов-принципов, нашедших дефект
    also: list = field(default_factory=list)        # [(пункты, текст)] склеенных находок о том же месте
