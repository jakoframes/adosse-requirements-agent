"""Запуск агента проверки требований.

    python main.py <путь к документу> <путь к отчёту> [--interactive]

Пример:
    python main.py docs/requirements.pdf reports/report.md
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from agent import AGENT_NAME, AGENT_VERSION, ui
from agent.llm import LLMError, OfflineLLM, from_env
from agent.loader import load
from agent.pipeline import Pipeline
from agent.report import build

ROOT = Path(__file__).resolve().parent


def agent_version() -> str:
    """Версия агента = семантическая версия + git-коммит (или тег), определяется автоматически."""
    try:
        rev = subprocess.run(["git", "describe", "--tags", "--always", "--dirty"], cwd=ROOT,
                             capture_output=True, text=True, timeout=5).stdout.strip()
        if rev:
            return f"{AGENT_VERSION} (git {rev})"
    except Exception:
        pass
    return f"{AGENT_VERSION} (git недоступен)"


def main() -> int:
    ap = argparse.ArgumentParser(description="Статическая проверка документа с требованиями (ТЗ).")
    ap.add_argument("input", help="путь к документу: .pdf, .md, .txt, .docx")
    ap.add_argument("output", help="путь к файлу отчёта (.md)")
    ap.add_argument("--interactive", action="store_true",
                    help="задать аналитику уточняющие вопросы в консоли и учесть ответы в отчёте")
    ap.add_argument("--max-questions", type=int, default=6, help="сколько вопросов задать в интерактивном режиме")
    ap.add_argument("--mode", choices=["principles", "classic", "offline"], default="principles",
                    help="principles — отдельный агент на каждый пункт ISO 29148 / IEEE 830 (по умолчанию); "
                         "classic — быстрый режим, 2–4 вызова LLM; offline — без ключа API, только словарь и правила")
    ap.add_argument("--principles", default="all",
                    help="какие агенты-принципы запускать: all | iso | ieee | список ID через запятую "
                         "(например ISO-5.2.5c,IEEE-4.3.4); список — python main.py --list-agents")
    ap.add_argument("--workers", type=int, default=None,
                    help="сколько агентов-принципов работают одновременно (бесплатный тариф: 2–3)")
    if "--list-agents" in sys.argv:
        from agent.principles import PRINCIPLES
        for p in PRINCIPLES:
            print(f"{p.pid:12} {p.ref:22} {'набор' if p.scope == 'set' else 'требование':10} {p.name}")
        return 0
    args = ap.parse_args()

    load_dotenv(ROOT / ".env")
    version = agent_version()
    ui.banner(AGENT_NAME, f"Команда Adossé · версия {version}")

    try:
        llm = OfflineLLM() if args.mode == "offline" else from_env()
        ui.step(1, "Чтение документа", "загрузчик PDF/MD/TXT/DOCX")
        doc = load(args.input)
        ui.ok(f"«{doc.name}» — {len(doc.text):,} символов".replace(",", " ")
              + (f", {len(doc.pages)} стр. PDF" if doc.pages else ""))
        ui.info(f"Модель: {llm.model}")

        result = Pipeline(llm, interactive=args.interactive, max_questions=args.max_questions, mode=args.mode,
                          principle_spec=args.principles,
                          workers=args.workers or int(os.getenv("GEMINI_CONCURRENCY", "3"))).run(doc)

        ui.step(7, "Запись отчёта", "агент-Редактор")
        text = build(result, args.input, llm.model, version)
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        ui.ok(f"Отчёт сохранён: {out}")
    except (LLMError, FileNotFoundError, ValueError) as e:
        ui.bad(str(e))
        return 1
    except KeyboardInterrupt:
        ui.bad("Остановлено пользователем")
        return 130

    kept = [f for f in result.findings if f.status == "kept"]
    crit = sum(f.severity == "critical" for f in kept)
    ui.console.print()
    ui.summary_table([
        ("Требований", len(result.requirements)),
        ("Нарушений", f"{len(kept)} (критичных: {crit})"),
        ("Отброшено как ложные", result.stats["dropped_quote"] + result.stats["dropped_critic"]),
        ("Вызовов LLM", result.stats["llm_calls"]),
        ("Время", f"{result.stats['duration_s']} с"),
    ])
    verdict = "можно начинать разработку" if crit == 0 and (not result.critic or result.critic.can_start_development) \
        else "разработку начинать НЕЛЬЗЯ — сначала исправить критичные дефекты"
    ui.console.print(f"\n[bold]Итог:[/bold] {verdict}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
