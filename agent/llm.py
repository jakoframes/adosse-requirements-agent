"""Обращение к LLM (Google Gemini) со структурированным JSON-ответом.

- ответ всегда валидируется Pydantic-схемой;
- лимиты бесплатного тарифа (429) и сбои сервера (5xx) обрабатываются
  повтором с паузой (берём retryDelay из ответа API, иначе экспоненциально);
- если основная модель недоступна, пробуем запасные из GEMINI_FALLBACK_MODELS.
"""

import json
import os
import re
import threading
import time

from pydantic import BaseModel, ValidationError

from . import ui

DEFAULT_MODEL = "gemini-3.8-flash"
DEFAULT_FALLBACKS = "gemini-3.7-flash,gemini-3.6-flash,gemini-3.5-flash,gemini-3.5-flash-lite,gemma-4-26b-a4b-it"


class LLMError(RuntimeError):
    pass


class GeminiLLM:
    def __init__(self, api_key: str, model: str | None = None, fallbacks: str | None = None,
                 max_retries: int = 6):
        from google import genai
        from google.genai import types

        self._types = types
        self.client = genai.Client(api_key=api_key)
        self.model = model or DEFAULT_MODEL
        self.fallbacks = [m.strip() for m in (fallbacks or DEFAULT_FALLBACKS).split(",") if m.strip()]
        self.max_retries = max_retries
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self._lock = threading.Lock()
        # ограничение токенов в минуту (бесплатный тариф Gemini); 0 — без ограничения
        self.tpm = int(os.getenv("GEMINI_TPM", "200000") or 0)
        self._window: list = []   # [(время, токены)] за последние 60 с

    def _throttle(self, tokens: int):
        if self.tpm <= 0:
            return
        while True:
            with self._lock:
                now = time.time()
                self._window = [(t, n) for t, n in self._window if now - t < 60]
                used = sum(n for _, n in self._window)
                if used + tokens <= self.tpm or not self._window:
                    self._window.append((now, tokens))
                    return
                wait = 60 - (now - self._window[0][0]) + 0.5
            ui.wait(f"лимит токенов в минуту ({self.tpm}): жду {wait:.0f} с", wait)

    # ------------------------------------------------------------------
    def generate(self, system: str, prompt: str, schema: type[BaseModel], label: str = "") -> BaseModel:
        types = self._types
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
        )
        attempt, bad_json = 0, 0
        est = (len(prompt) + len(system)) // 3  # грубая оценка токенов для кириллицы
        while True:
            attempt += 1
            used = self.model
            try:
                self._throttle(est)
                resp = self.client.models.generate_content(model=used, contents=prompt, config=config)
                um = getattr(resp, "usage_metadata", None)
                with self._lock:
                    self.calls += 1
                    if um:
                        self.input_tokens += um.prompt_token_count or 0
                        self.output_tokens += (um.candidates_token_count or 0) + (getattr(um, "thoughts_token_count", 0) or 0)
                parsed = getattr(resp, "parsed", None)
                if isinstance(parsed, schema):
                    return parsed
                text = resp.text or ""
                return schema.model_validate_json(_strip_fences(text))
            except ValidationError as e:
                bad_json += 1
                if bad_json > 2:
                    raise LLMError(f"Модель трижды вернула невалидный JSON ({label}): {e}") from e
                ui.warn(f"Ответ модели не прошёл проверку схемы, повторяю запрос ({label})")
                continue
            except Exception as e:  # ошибки API
                code = getattr(e, "code", None) or getattr(e, "status_code", None)
                msg = str(e)
                if code == 404 or "not found" in msg.lower() and "model" in msg.lower():
                    with self._lock:
                        if self.model != used:      # другой поток уже переключил модель
                            switched = True
                        elif self.fallbacks:
                            self.model = self.fallbacks.pop(0)
                            ui.warn(f"Модель {used} недоступна, переключаюсь на {self.model}")
                            switched = True
                        else:
                            switched = False
                    if switched:
                        attempt -= 1
                        continue
                    raise LLMError(f"Модель недоступна: {msg}") from e
                if code in (401, 403) or "API key" in msg:
                    raise LLMError("Ключ GEMINI_API_KEY не принят API. Проверьте ключ в файле .env.") from e
                retryable = code in (429, 500, 502, 503, 504) or "RESOURCE_EXHAUSTED" in msg or "UNAVAILABLE" in msg
                overloaded = code == 503 or "UNAVAILABLE" in msg
                quota = code == 429 or "RESOURCE_EXHAUSTED" in msg
                # дневная квота исчерпана (API просит ждать часами) — сразу на запасную модель
                daily = quota and (_retry_delay(msg) or 0) > 120
                if (overloaded and attempt >= 2) or daily:
                    # модель перегружена (high demand) — не ждём минутами, а переходим на запасную
                    with self._lock:
                        if self.model != used:
                            switched = True
                        elif self.fallbacks:
                            self.model = self.fallbacks.pop(0)
                            why = "исчерпала дневную квоту" if daily else "перегружена"
                            ui.warn(f"Модель {used} {why}, переключаюсь на {self.model}")
                            switched = True
                        else:
                            switched = False
                    if switched:
                        attempt = 0
                        continue
                if not retryable or attempt > self.max_retries:
                    raise LLMError(f"Ошибка LLM ({label}): {msg[:400]}") from e
                delay = _retry_delay(msg) or min(60, 5 * 2 ** (attempt - 1))
                why = "лимит бесплатного тарифа" if (code == 429 or "RESOURCE_EXHAUSTED" in msg) else "сервер перегружен"
                ui.wait(f"{why}: жду {delay:.0f} с и повторяю (попытка {attempt}/{self.max_retries})", delay)


def _retry_delay(msg: str):
    m = re.search(r"retry(?:Delay)?['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", msg, re.I)
    if m:
        return float(m.group(1)) + 1
    m = re.search(r"retry in (\d+(?:\.\d+)?)\s*s", msg, re.I)
    if m:
        return float(m.group(1)) + 1
    return None


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    # иногда модель добавляет текст до/после JSON
    start = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=0)
    return t[start:]


class OfflineLLM:
    """Заглушка для режима без ключа API: конвейер не вызывает модель, работают только правила."""
    model = "нет (режим без ИИ)"
    calls = input_tokens = output_tokens = 0

    def generate(self, *a, **k):
        raise LLMError("В режиме без ИИ модель не вызывается")


def from_env() -> GeminiLLM:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key or key.startswith("your_"):
        raise LLMError(
            "Не найден GEMINI_API_KEY. Скопируйте .env.example в .env и вставьте ключ "
            "из https://aistudio.google.com/apikey"
        )
    return GeminiLLM(key, os.getenv("GEMINI_MODEL") or None, os.getenv("GEMINI_FALLBACK_MODELS") or None)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1)
