# -*- coding: utf-8 -*-
"""종이 원본 대조(특허 기술설명자료 11절) 효과 실험 — 합성 원본으로 옮겨 적기 실수 검출률·오경보율을 잰다.

    python tools/xv_experiment.py [출력폴더] [--sheets 20] [--rate 0.06] [--trials 1] [--no-ocr]

1) 설명서 예제 빈 양식(tools/make_examples.blank_form)에 무작위 값(지어낸 장소·종명·수치)을 손글씨 느낌 글꼴로 적고
   스캔처럼 비튼다(회전 ±2°·원근·흐림·잡음·JPEG) — 참값을 안다.
2) core.cross_check 로 정합·칸별 원본 신호를 만든다(입력 화면이 받는 것과 같은 것).
3) '옮겨 적은 값' = 참값에 칸마다 rate 확률로 실수를 넣는다: 빠뜨림 · 숫자 바꿈 · 숫자 자리 바꿈 · 글자 바꿈 · 옆 칸에 적음 · 다른 선택지.
4) compare_record 판정: 실수 칸이 강한 판정(입력 화면이 보내기 전에 확인시키는 것)을 받으면 검출, 약한 판정이면 '표시만',
   실수 없는 칸이 강한 판정을 받으면 오경보. 이중 입력(두 사람이 다시 입력)은 검출률은 높지만 입력 노동이 두 배인 기준선.
결과: <출력>/xv_experiment.json · .md
모든 값은 지어낸 것이다(실제 조사 자료가 아님).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PLACES = ["가온천 하류 습지", "누리천 중류", "솔빛 저수지", "다온 갯벌", "푸른내 상류", "새미골 계곡", "한가람 하구", "은빛 호수"]
SPECIES = ["중대백로", "왜가리", "흰뺨검둥오리", "쇠백로", "물총새", "청둥오리", "민물가마우지", "논병아리", "큰부리까마귀", "검은머리물떼새"]
ACTS = ["먹이", "휴식", "비행", "번식", "이동", "경계"]
PEOPLE = ["김조사", "이현장", "박기록", "최관찰", "정탐조"]
NOTES = ["물 수위 높음", "탁도 높음", "주변 공사 중", "안개 낌", "바람 강함", ""]


def make_values(rnd, fields):
    v = {"조사지역": rnd.choice(PLACES), "조사일자": f"2026-{rnd.randint(4, 9):02d}-{rnd.randint(1, 28):02d}",
         "조사자": rnd.choice(PEOPLE), "시작 시각": f"{rnd.randint(6, 10):02d}:{rnd.choice(['00', '10', '20', '30', '40', '50'])}",
         "종료 시각": f"{rnd.randint(11, 15):02d}:{rnd.choice(['00', '15', '30', '45'])}",
         "조사 방법": [rnd.choice(["도보", "차량", "선박"])], "특이사항": rnd.choice(NOTES), "조사 기관": "가상연구소"}
    v["관찰 기록"] = [{"종명": s, "개체수": str(rnd.randint(1, 60)), "행동": rnd.choice(ACTS)} for s in rnd.sample(SPECIES, rnd.randint(1, 4))]
    keys = {f["key"] for f in fields}
    return {k: x for k, x in v.items() if k in keys}


def _swap_digit(s, rnd):
    i = [j for j, c in enumerate(s) if c.isdigit()]
    if not i:
        return None
    j = rnd.choice(i)
    return s[:j] + rnd.choice([d for d in "0123456789" if d != s[j]]) + s[j + 1:]


def _transpose(s):
    for j in range(len(s) - 1):
        if s[j].isdigit() and s[j + 1].isdigit() and s[j] != s[j + 1]:
            return s[:j] + s[j + 1] + s[j] + s[j + 2:]
    return None


def _change_syllable(s, rnd):
    i = [j for j, c in enumerate(s) if "가" <= c <= "힣"]
    if not i:
        return None
    j = rnd.choice(i)
    return s[:j] + rnd.choice("가나다라마바사아자차카타파하") + s[j + 1:]


def inject(truth: dict, fields: list[dict], rate: float, rnd) -> tuple[dict, list[dict]]:
    """참값 → 옮겨 적은 값 + 넣은 실수 목록 [{cell, kind}]."""
    typed = json.loads(json.dumps(truth, ensure_ascii=False))
    errs = []
    byk = {f["key"]: f for f in fields}
    cells = []
    for k, v in truth.items():
        f = byk[k]
        if f["type"] == "table":
            cols = f.get("columns") or []
            for ri, row in enumerate(v):
                for ci, c in enumerate(cols):
                    if row.get(c):
                        cells.append((k, ri, ci, c))
        elif v not in ("", [], None):
            cells.append((k, None, None, None))
    for k, ri, ci, c in cells:
        if rnd.random() >= rate:
            continue
        f = byk[k]
        if ri is not None:
            cur = typed[k][ri][c]
            num = (f.get("col_types") or {}).get(c) == "number"
        else:
            cur = typed[k]
            num = f["type"] in ("number", "date", "time")
        if f["type"] == "choice":
            others = [o for o in (f.get("options") or []) if o not in (cur or [])]
            if others:
                typed[k] = [rnd.choice(others)]
                errs.append({"cell": k, "kind": "다른 선택지"})
            continue
        kinds = ["빠뜨림", "옆 칸"] + (["숫자 바꿈", "숫자 자리 바꿈"] if num else ["글자 바꿈"])
        kind = rnd.choice(kinds)
        new = None
        if kind == "빠뜨림":
            new = ""
        elif kind == "숫자 바꿈":
            new = _swap_digit(cur, rnd)
        elif kind == "숫자 자리 바꿈":
            new = _transpose(cur) or _swap_digit(cur, rnd)
        elif kind == "글자 바꿈":
            new = _change_syllable(cur, rnd)
        elif kind == "옆 칸" and ri is not None:
            cols = f.get("columns") or []
            nc = next((j for j in range(ci + 1, len(cols)) if not typed[k][ri].get(cols[j])), None)
            if nc is not None:
                typed[k][ri][cols[nc]] = cur
                typed[k][ri][c] = ""
                errs.append({"cell": f"{k}#{ri},{ci}", "kind": "옆 칸", "also": f"{k}#{ri},{nc}"})
                continue
            new = ""
            kind = "빠뜨림"
        elif kind == "옆 칸":
            new, kind = "", "빠뜨림"
        if new is None or new == cur:
            continue
        if ri is not None:
            typed[k][ri][c] = new
            errs.append({"cell": f"{k}#{ri},{ci}", "kind": kind})
        else:
            typed[k] = new
            errs.append({"cell": k, "kind": kind})
    return typed, errs


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default=str(ROOT / "data" / "output" / "xv_experiment"))
    ap.add_argument("--sheets", type=int, default=20)
    ap.add_argument("--rate", type=float, default=0.06)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--no-ocr", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    import app.main as app_main
    from core import cross_check as xc
    from core import form_auto, forms
    from core.form_view import build_view
    from core.pdf_reader import read_pdf
    from tests import xv_synth

    spec = importlib.util.spec_from_file_location("make_examples", ROOT / "tools" / "make_examples.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    blank = out / "빈양식.pdf"
    mod.blank_form(blank)
    doc = read_pdf(str(blank))
    auto = form_auto.auto_form(app_main._suggest_all(doc, str(blank)), doc, str(blank))
    boxes = form_auto.enrich_light(forms.dedup_boxes(auto["boxes"]))
    d = forms.build_definition("실험", boxes)
    view, _ = build_view(str(blank), boxes, d)
    d["view"] = view
    fields = d["fields"]
    use_ocr = not a.no_ocr
    if use_ocr:
        from core import ocr
        use_ocr = ocr.available()
    ref = xc.build_reference(str(blank), boxes, d, use_ocr=use_ocr)
    rnd = random.Random(a.seed)
    stats = {"sheets": 0, "cells": 0, "errors": 0, "detected": 0, "weak_only": 0, "missed": 0, "false_alarm": 0, "correct_cells": 0,
             "by_kind": {}, "align": [], "sec_per_sheet": 0.0}
    t_all = 0.0
    for i in range(a.sheets):
        truth = make_values(rnd, fields)
        filled = out / f"원본_{i + 1:02d}.pdf"
        xv_synth.fill_pdf(str(blank), str(filled), view, fields, truth, seed=i)
        img, _ = xv_synth.distort(xv_synth.render(str(filled)), seed=100 + i, angle=rnd.uniform(-2, 2), persp=rnd.uniform(0, 0.01),
                                  blur=rnd.uniform(0.3, 0.9), noise=rnd.uniform(2, 6), jpeg=rnd.choice([70, 80, 90]))
        t0 = time.time()
        g = xc._gray(img)
        words = xc._sheet_words(g, use_ocr)
        al = xc.register(ref.pages[0], ref.words[0], g, words)
        sig = xc.cell_signals(g, al.H, xc.warp_to_ref(g, al.H, ref.pages[0].shape), ref.pages[0], 0, view, fields, use_ocr=use_ocr)
        t_all += time.time() - t0
        stats["align"].append({"method": al.method, "score": al.score})
        for _trial in range(max(1, a.trials)):           # 원본 한 장(정합·판독 한 번)에 옮겨 적기 여러 번 — 실수를 매번 다르게
            typed, errs = inject(truth, fields, a.rate, rnd)
            res = xc.compare_record(fields, typed, {"cells": sig})
            err_cells = {e["cell"]: e for e in errs}
            also = {e["also"] for e in errs if e.get("also")}
            for e in errs:
                k = e["kind"]
                bk = stats["by_kind"].setdefault(k, {"n": 0, "detected": 0, "weak": 0})
                bk["n"] += 1
                v = (res.get(e["cell"]) or {}).get("v")
                v2 = (res.get(e.get("also")) or {}).get("v") if e.get("also") else None
                if v in xc.STRONG or v2 in xc.STRONG:
                    stats["detected"] += 1
                    bk["detected"] += 1
                elif v == "weak" or v2 == "weak":
                    stats["weak_only"] += 1
                    bk["weak"] += 1
                else:
                    stats["missed"] += 1
            for ck, r in res.items():
                stats["cells"] += 1
                if ck in err_cells or ck in also:
                    continue
                stats["correct_cells"] += 1
                if r["v"] in xc.STRONG:
                    stats["false_alarm"] += 1
                elif r["v"] == "weak":
                    stats["weak_noise"] = stats.get("weak_noise", 0) + 1
            stats["errors"] += len(errs)
        stats["sheets"] += 1
        print(f"{i + 1}/{a.sheets} 정합 {al.method} {al.score:.2f} · 누적 실수 {stats['errors']} · 강한 판정 {stats['detected']}", flush=True)
    stats["sec_per_sheet"] = round(t_all / max(1, stats["sheets"]), 1)
    stats["ocr"] = use_ocr
    stats["rate"] = a.rate
    n = max(1, stats["errors"])
    stats["recall_strong"] = round(stats["detected"] / n, 3)
    stats["recall_any"] = round((stats["detected"] + stats["weak_only"]) / n, 3)
    stats["false_alarm_rate"] = round(stats["false_alarm"] / max(1, stats["correct_cells"]), 4)
    stats["align_min"] = min(x["score"] for x in stats["align"])
    (out / "xv_experiment.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    md = [f"# 종이 원본 대조 효과 실험(합성 원본 {stats['sheets']}장 × 옮겨 적기 {max(1, a.trials)}번, 칸별 실수 확률 {a.rate:.0%}, 글자 인식 {'사용' if use_ocr else '안 씀'})", "",
          f"- 대조한 칸 {stats['cells']} · 넣은 실수 {stats['errors']}",
          f"- 강한 판정(보내기 전 확인)으로 검출 **{stats['recall_strong']:.1%}** · 약한 표시까지 **{stats['recall_any']:.1%}** · 놓침 {stats['missed']}",
          f"- 실수 없는 칸의 오경보 {stats['false_alarm']}칸 / {stats['correct_cells']}칸 = **{stats['false_alarm_rate']:.2%}**",
          f"- 실수 없는 칸의 '확인 권장'(약한 표시, 보내기를 막지 않음) {stats.get('weak_noise', 0)}칸 = {stats.get('weak_noise', 0) / max(1, stats['correct_cells']):.2%}",
          f"- 정합 점수 최저 {stats['align_min']:.2f} · 원본 한 장 처리 {stats['sec_per_sheet']}초(CPU)", "", "| 실수 종류 | 넣은 수 | 강한 판정 | 약한 표시 |", "|---|---|---|---|"]
    for k, b in sorted(stats["by_kind"].items()):
        md.append(f"| {k} | {b['n']} | {b['detected']} | {b['weak']} |")
    (out / "xv_experiment.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return stats


if __name__ == "__main__":
    main()
