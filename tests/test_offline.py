"""Офлайн-тесты конвейера (без ключа API): python -m pytest tests -q  или  python tests/test_offline.py"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from agent import principles as P  # noqa: E402
from agent.loader import load  # noqa: E402
from agent.pipeline import Pipeline, merge_duplicates  # noqa: E402
from agent.report import build  # noqa: E402
from agent.schemas import Finding  # noqa: E402
from mock_llm import MockLLM  # noqa: E402

DOC = ROOT / "docs" / "requirements.md"


def test_registry():
    assert len(P.PRINCIPLES) == 23
    assert len({p.pid for p in P.PRINCIPLES}) == 23
    iso = [p for p in P.PRINCIPLES if p.standard == "ISO 29148"]
    ieee = [p for p in P.PRINCIPLES if p.standard == "IEEE 830"]
    assert len(iso) == 15 and len(ieee) == 8
    assert [p.clause for p in ieee] == [f"4.3.{i}" for i in range(1, 9)]
    assert {p.clause for p in iso} >= {f"5.2.5 {c}" for c in "abcdefghi"} | {f"5.2.6 {c}" for c in "abcde"}
    assert P.select("ieee") == ieee and len(P.select("ISO-5.2.5c,IEEE-4.3.4")) == 2
    try:
        P.select("NOPE")
        raise AssertionError("ожидалась ошибка")
    except ValueError:
        pass


def _run(mode):
    llm = MockLLM()
    res = Pipeline(llm, mode=mode, workers=4).run(load(str(DOC)))
    text = build(res, str(DOC), llm.model, "test")
    return llm, res, text


def test_principles_mode_end_to_end():
    llm, res, text = _run("principles")
    # нарезка + 23 агента + критик
    assert llm.calls == 25, llm.labels
    assert {a["pid"] for a in res.agent_stats} == {p.pid for p in P.PRINCIPLES}
    assert res.stats["dropped_quote"] >= 1          # выдуманная цитата отброшена
    assert res.stats["merged"] >= 10                 # 23 агента нашли одно место — склеено
    kept = [f for f in res.findings if f.status == "kept"]
    multi = [f for f in kept if len(f.principles) > 3]
    assert multi, "склеенная находка должна перечислять несколько пунктов"
    for must in ("Работа агентов-принципов", "Нарушенные пункты стандартов", "Приложение В", "IEEE 830 п. 4.3.4"):
        assert must in text, must
    # находка с несуществующей цитатой не должна попасть в отчёт как подтверждённая
    assert all("выдуманная цитата" not in f.problem for f in kept)


def test_classic_mode_still_works():
    llm, res, text = _run("classic")
    assert res.mode == "classic" and "## 7. Итог" in text


def _f(fid, quotes, req_ids, sev="major", src="llm", principles=("X",), type_=""):
    return Finding(fid=fid, scope="requirement", source=src, criterion="UNAMBIGUOUS", severity=sev,
                   req_ids=list(req_ids), quotes=list(quotes), problem="p", suggestion="s", questions=["q"],
                   type=type_, principles=list(principles), agents=[fid])


def test_merge_rules():
    a = _f("N-1", ["уведомление приходит быстро"], ["R-1"], "major", principles=["ISO 29148 п. 5.2.5 c"])
    b = _f("N-2", ["быстро"], ["R-1"], "critical", principles=["IEEE 830 п. 4.3.6"])
    c = _f("N-3", ["быстро"], ["R-2"])                        # другое требование — не склеивать
    d = _f("N-4", ["быстро", "в течение часа"], ["R-1"], type_="contradiction")  # противоречие отдельно
    e = _f("N-5", ["быстро"], ["R-1"], src="rule", principles=["ISO 29148 п. 5.2.7"])
    fs = [a, b, c, d, e]
    assert merge_duplicates(fs) == 2
    assert b.status == "kept" and a.status == "merged" and e.status == "merged"   # главная — критичная
    assert set(b.principles) == {"IEEE 830 п. 4.3.6", "ISO 29148 п. 5.2.5 c", "ISO 29148 п. 5.2.7"}
    assert b.source == "rule+llm"
    assert c.status == "kept" and d.status == "kept"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("OK", name)
