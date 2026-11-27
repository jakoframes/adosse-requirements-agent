"""Прогон 50 трудных кейсов (tests/cases.json).

    python tests/run_cases.py --rules                 # без ключа: только словарь и правила
    python tests/run_cases.py                          # с ключом: весь конвейер на всех кейсах
    python tests/run_cases.py --cases C01,C07 --mode classic
    python tests/run_cases.py --resume                 # пропустить кейсы, уже сохранённые в results

Кейс пройден, если: найдено КАЖДОЕ из must_find (подтверждённая находка, цитата которой пересекается
с ожидаемой) и НЕ отмечено ни одно место из must_not_flag. Строгий зачёт дополнительно требует, чтобы
находку дал один из ожидаемых агентов. Результаты: tests/results/<id>.json и tests/results/summary.md.
"""

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from agent import principles as P  # noqa: E402
from agent import rules  # noqa: E402
from agent.quotes import normalize  # noqa: E402

CASES = ROOT / "tests" / "cases.json"
OUT = ROOT / "tests" / "results"
REF2PID = {p.ref: p.pid for p in P.PRINCIPLES}


def overlaps(a: str, b: str) -> bool:
    x, y = normalize(a), normalize(b)
    return bool(x and y and (x in y or y in x))


# ---------------------------------------------------------------- правила
def check_rules(case) -> dict:
    exp = case.get("rule_expect") or {}
    hits = rules.run(case["document"])
    words = [h.problem.split("»")[0].lstrip("«").lower() for h in hits if h.problem.startswith("«")]
    # слабые маркеры не попадают в отчёт сами, но передаются агенту 5.2.7 — это тоже «поймано»
    cands = [h.word.lower() for h in rules.candidates(case["document"])]
    missed = [w for w in exp.get("vague_words", [])
              if not any(w.lower() in x or x in w.lower() for x in words + cands)]
    false = [w for w in exp.get("vague_not", []) if any(w.lower() == x for x in words)]
    return {"id": case["id"], "ok": not missed and not false, "missed": missed, "false": false, "flagged": words}


# ---------------------------------------------------------------- весь конвейер
def check_full(case, mode: str, workers: int) -> dict:
    from agent.llm import from_env
    from agent.loader import load
    from agent.pipeline import Pipeline

    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / f"{case['id']}.md"
        path.write_text(case["document"], encoding="utf-8")
        llm = from_env()
        res = Pipeline(llm, mode=mode, workers=workers).run(load(str(path)))
    kept = [f for f in res.findings if f.status == "kept"]
    found, strict_ok, missed = [], True, []
    for m in case.get("must_find", []):
        hit = [f for f in kept if any(overlaps(q, m["quote"]) for q in f.quotes)]
        if not hit:
            missed.append(m["quote"])
            continue
        agents = {a for f in hit for a in f.agents} | {REF2PID.get(r, "") for f in hit for r in f.principles}
        good = bool(agents & set(m.get("agents", []))) or not m.get("agents")
        strict_ok &= good
        found.append({"quote": m["quote"], "by": sorted(a for a in agents if a), "expected_agent": good})
    false = []
    for t in case.get("must_not_flag", []):
        bad = [f for f in kept if any(overlaps(q, t["quote"]) for q in f.quotes)
               and not any(any(overlaps(q, m["quote"]) for q in f.quotes) for m in case.get("must_find", []))]
        if bad:
            false.append({"quote": t["quote"], "findings": [f"{f.fid}: {f.problem[:160]}" for f in bad]})
    return {"id": case["id"], "title": case["title"], "ok": not missed and not false, "strict_ok": strict_ok and not missed
            and not false, "missed": missed, "false_positives": false, "found": found, "kept": len(kept),
            "calls": res.stats["llm_calls"], "agent_errors": res.stats.get("agents_failed", 0),
            "findings": [{"fid": f.fid, "sev": f.severity, "principles": f.principles, "quotes": f.quotes,
                          "problem": f.problem} for f in kept]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", action="store_true", help="только детерминированные правила (без ключа)")
    ap.add_argument("--cases", help="ID кейсов через запятую")
    ap.add_argument("--mode", default="principles", choices=["principles", "classic"])
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()
    load_dotenv(ROOT / ".env")
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    if args.cases:
        want = set(args.cases.split(","))
        cases = [c for c in cases if c["id"] in want]

    if args.rules:
        results = [check_rules(c) for c in cases if c.get("rule_expect")]
        for r in results:
            if not r["ok"]:
                print(f"FAIL {r['id']}: пропущено {r['missed']} ложно {r['false']}")
        print(f"\nПравила: {sum(r['ok'] for r in results)}/{len(results)} кейсов пройдено")
        return 0 if all(r["ok"] for r in results) else 1

    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    for c in cases:
        out = OUT / f"{c['id']}.json"
        if args.resume and out.exists():
            results.append(json.loads(out.read_text(encoding="utf-8")))
            continue
        t0 = time.time()
        try:
            r = check_full(c, args.mode, args.workers)
        except Exception as e:  # кейс не должен ронять весь прогон
            r = {"id": c["id"], "title": c["title"], "ok": False, "strict_ok": False, "error": str(e)[:400],
                 "missed": [m["quote"] for m in c.get("must_find", [])], "false_positives": []}
        r["seconds"] = round(time.time() - t0, 1)
        out.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        results.append(r)
        print(f"{'PASS' if r['ok'] else 'FAIL'} {c['id']} {c['title']} · пропущено {len(r['missed'])} · "
              f"ложных {len(r['false_positives'])}" + (f" · ОШИБКА {r['error'][:100]}" if r.get("error") else ""))

    total_need = sum(len(c.get("must_find", [])) for c in cases)
    total_miss = sum(len(r["missed"]) for r in results)
    lines = ["# Прогон трудных кейсов", "",
             f"- Пройдено: **{sum(r['ok'] for r in results)}/{len(results)}** (строго, нужным агентом: "
             f"{sum(r.get('strict_ok', False) for r in results)})",
             f"- Найдено обязательных дефектов: {total_need - total_miss}/{total_need}",
             f"- Ложных срабатываний на ловушках: {sum(len(r['false_positives']) for r in results)}", "",
             "| Кейс | Итог | Пропущено | Ложные |", "| :--- | :---: | :--- | :--- |"]
    for r in results:
        lines.append(f"| {r['id']} {r['title']} | {'✅' if r['ok'] else '❌'} | {'; '.join(r['missed'])[:150]} | "
                     f"{'; '.join(x['quote'] for x in r['false_positives'])[:150]} |")
    (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines[:5]))
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
