# -*- coding: utf-8 -*-
"""박스 자동 생성 정확도 — 사람이 만든 템플릿(정답)과 조사표 자동 분석(/api/forms/auto/analyze 와 같은 처리)의 박스를 맞댄다.

    python tools/box_experiment.py [출력폴더] [--template 템플릿이름 ...] [--example]

  정답      data/templates.json 의 사람이 만든 템플릿(박스 좌표·유형·이름) + data/template_pdfs/<이름>.pdf
            --example: 설명서 예제 빈 양식(tools/make_examples.blank_form 이 그린 칸 = 정답)
  자동      app.main._suggest_all + core.form_auto.auto_form (양식 PDF 만 보고)
  단위      자동 박스를 가장 작은 단위로 편다 — 고르기는 선택지 네모마다, 표는 데이터 칸마다(정답에 같은 자리의 표 박스가 있으면 표 그대로).
            사람은 선택지·표 칸마다 박스를 그리기도 하고 묶어 그리기도 하므로, 같은 단위로 맞춰야 공정하다.
  짝짓기    같은 쪽에서 하나씩 — 겹침 비율(IoU) 큰 순서, 겹침이 작으면 작은 쪽의 가운데가 큰 쪽 안에 있을 때(선택지 네모 ↔ 선택지 칸).
            엄격 = IoU ≥ 0.5 만, 느슨 = 가운데 포함까지
  지표      찾은 비율(정답 박스 중 짝이 있는 것) · 맞힌 비율(자동 박스 중 짝이 있는 것) · 짝지은 박스의 유형(숫자/글자 등)·이름 일치
결과: <출력>/box_experiment.json · .md (조사표 PDF·템플릿은 이 PC 의 data/ 에서 읽기만 한다)
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _norm(name) -> str:
    t = re.sub(r"^P\d+_", "", str(name or ""))
    t = re.sub(r"\s*\(\d+\)$", "", t)
    return re.sub(r"[\s\W_]+", "", t).lower()


def _kind(b: dict) -> str:
    """유형을 비교할 수 있는 갈래로 — 숫자 / 체크·고르기 / 표 / 사진 / 제목 / 글(날짜·시각 포함)."""
    m = (b.get("form") or {}).get("type") or b.get("mode") or "text"
    if m == "number":
        return "number"
    if m in ("check", "choice"):
        return "choice"
    if m in ("table", "image", "title"):
        return m
    return "text"


def _iou(a: dict, b: dict) -> float:
    x0, y0 = max(a["x0"], b["x0"]), max(a["y0"], b["y0"])
    x1, y1 = min(a["x1"], b["x1"]), min(a["y1"], b["y1"])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    ua = (a["x1"] - a["x0"]) * (a["y1"] - a["y0"]) + (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]) - inter
    return inter / ua if ua > 0 else 0.0


def _contains(big: dict, small: dict) -> bool:
    cx, cy = (small["x0"] + small["x1"]) / 2, (small["y0"] + small["y1"]) / 2
    return big["x0"] <= cx <= big["x1"] and big["y0"] <= cy <= big["y1"]


def _area(b: dict) -> float:
    return max(0.0, b["x1"] - b["x0"]) * max(0.0, b["y1"] - b["y0"])


def _score(x: dict, y: dict, loose: bool) -> float:
    v = _iou(x, y)
    if v >= 0.5 or not loose:
        return v
    small, big = (x, y) if _area(x) <= _area(y) else (y, x)
    return 0.3 if _contains(big, small) and _area(small) >= 0.02 * _area(big) else 0.0


def match(gt: list[dict], auto: list[dict], thr: float) -> list[tuple[dict, dict, float]]:
    pairs = []
    loose = thr < 0.5
    for p in {int(b.get("page", 0) or 0) for b in gt}:
        g = [b for b in gt if int(b.get("page", 0) or 0) == p]
        a = [b for b in auto if int(b.get("page", 0) or 0) == p]
        cand = sorted(((_score(x, y, loose), i, j) for i, x in enumerate(g) for j, y in enumerate(a)), reverse=True)
        used_g, used_a = set(), set()
        for v, i, j in cand:
            if v < thr:
                break
            if i in used_g or j in used_a:
                continue
            used_g.add(i)
            used_a.add(j)
            pairs.append((g[i], a[j], v))
    return pairs


def auto_boxes(pdf: str) -> tuple[list[dict], float]:
    import app.main as app_main
    from core import form_auto
    from core.pdf_reader import read_pdf
    t0 = time.time()
    doc = read_pdf(pdf)
    r = form_auto.auto_form(app_main._suggest_all(doc, pdf), doc, pdf)
    boxes = [b for b in r["boxes"] if not (b.get("form") or {}).get("skip")]
    return boxes, time.time() - t0


def units(pdf: str, boxes: list[dict], gt: list[dict]) -> list[dict]:
    """자동 박스 → 가장 작은 단위: 고르기는 선택지 네모마다, 표는 데이터 칸마다(정답에 같은 자리 표 박스가 있으면 그대로)."""
    import fitz

    from core.form_fill import _table_grid
    out = []
    for b in boxes:
        marks = (b.get("form") or {}).get("marks") or []
        if marks and (b.get("mode") or "") not in ("table", "image"):
            for m in marks:
                out.append({"field": str(m.get("label", "")), "page": b.get("page", 0), "x0": m["x0"], "y0": m["y0"], "x1": m["x1"], "y1": m["y1"],
                            "mode": "check", "_group": b.get("field")})
            continue
        if (b.get("mode") or "") != "table" or any(_kind(g) == "table" and int(g.get("page", 0) or 0) == int(b.get("page", 0) or 0)
                                                    and _iou(g, b) >= 0.5 for g in gt):
            out.append(b)
            continue
        cols = [str(c) for c in (b.get("columns") or [])]
        ct = ((b.get("form") or {}).get("col_types") or {})
        try:
            grid = _table_grid(pdf, int(b.get("page", 0) or 0), fitz.Rect(b["x0"], b["y0"], b["x1"], b["y1"]), int(b.get("header_rows", 1) or 1))
        except Exception:  # noqa: BLE001
            grid = []
        grid = [row for row in grid if len(row) == len(cols)] if cols else []
        if not grid:
            out.append(b)
            continue
        for ri, row in enumerate(grid):
            for ci, cell in enumerate(row):
                out.append({"field": cols[ci], "page": b.get("page", 0), "x0": cell.x0, "y0": cell.y0, "x1": cell.x1, "y1": cell.y1,
                            "mode": "number" if ct.get(cols[ci]) == "number" else "text", "_table": b.get("field")})
    return out


def evaluate(name: str, gt: list[dict], auto: list[dict], sec: float, pdf: str) -> dict:
    from core.cross_check import jamo_dist
    pages = {int(b.get("page", 0) or 0) for b in gt}
    auto = units(pdf, auto, gt)
    gt = [b for b in gt if _kind(b) != "title"]
    auto = [b for b in auto if int(b.get("page", 0) or 0) in pages and _kind(b) != "title"]
    out = {"form": name, "gt": len(gt), "auto": len(auto), "pages": len(pages), "sec": round(sec, 1)}
    for thr, tag in ((0.5, "strict"), (0.29, "loose")):
        pr = match(gt, auto, thr)
        kind_ok = sum(1 for g, a, _ in pr if _kind(g) == _kind(a))
        num_gt = [g for g, a, _ in pr if _kind(g) == "number"]
        # 이름 일치: 자모 하나 차이까지, 또는 정답 이름이 자동 이름을 품음('어종1_종명' ⊃ 표 열 '종명', '재질_콘크리트' ⊃ 선택지 '콘크리트')
        name_ok = sum(1 for g, a, _ in pr if _norm(g.get("field")) and _norm(a.get("field"))
                      and (jamo_dist(_norm(g.get("field")), _norm(a.get("field"))) <= 1 or _norm(a.get("field")) in _norm(g.get("field"))))
        out[tag] = {"matched": len(pr), "recall": round(len(pr) / max(1, len(gt)), 3), "precision": round(len(pr) / max(1, len(auto)), 3),
                    "kind_agree": round(kind_ok / max(1, len(pr)), 3),
                    "number_found": (round(sum(1 for g, a, _ in pr if _kind(g) == "number" and _kind(a) == "number") / len(num_gt), 3)
                                     if num_gt else None),
                    "name_agree": round(name_ok / max(1, len(pr)), 3),
                    "by_page": {str(p): [sum(1 for b in gt if int(b.get("page", 0) or 0) == p),
                                         sum(1 for g, a, _ in pr if int(g.get("page", 0) or 0) == p)] for p in sorted(pages)}}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default=str(ROOT / "data" / "output" / "box_experiment"))
    ap.add_argument("--template", action="append", default=[])
    ap.add_argument("--example", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    if a.example:
        spec = importlib.util.spec_from_file_location("make_examples", ROOT / "tools" / "make_examples.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        pdf = out / "예제_빈양식.pdf"
        gt = mod.blank_form(pdf)
        auto, sec = auto_boxes(str(pdf))
        results.append(evaluate("설명서 예제(야생조류 현장 조사표)", gt, auto, sec, str(pdf)))
    if a.template:
        tpl = json.loads((ROOT / "data" / "templates.json").read_text(encoding="utf-8"))
        for name in a.template:
            t = tpl[name]
            pdf = ROOT / "data" / "template_pdfs" / f"{name}.pdf"
            auto, sec = auto_boxes(str(pdf))
            results.append(evaluate(name, t.get("boxes") or [], auto, sec, str(pdf)))
    (out / "box_experiment.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    md = ["| 조사표 | 정답 박스 | 자동 단위 | 찾은 비율(엄격) | 찾은 비율(느슨) | 맞힌 비율(느슨) | 유형 일치 | 숫자 칸 찾음 | 이름 일치 | 처리 시간 |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        s, l = r["strict"], r["loose"]
        md.append(f"| {r['form']} ({r['pages']}쪽) | {r['gt']} | {r['auto']} | {s['recall']:.1%} | {l['recall']:.1%} | {l['precision']:.1%} | {l['kind_agree']:.1%} | "
                  f"{'-' if l['number_found'] is None else format(l['number_found'], '.1%')} | {l['name_agree']:.1%} | {r['sec']}초 |")
    md.append("")
    for r in results:
        md.append(f"- {r['form']} 쪽별 찾은 수(느슨): " + ", ".join(f"{int(p) + 1}쪽 {v[1]}/{v[0]}" for p, v in r["loose"]["by_page"].items()))
    (out / "box_experiment.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return results


if __name__ == "__main__":
    main()
