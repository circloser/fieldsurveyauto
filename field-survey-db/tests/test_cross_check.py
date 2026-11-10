"""종이 원본과 옮겨 적은 값의 칸 단위 교차 검증(core/cross_check) — 특허 기술설명자료 11절.

원본은 설명서 예제 빈 양식(tools/make_examples.blank_form)에 값을 '손으로 쓴 것처럼' 적고(tests/xv_synth)
스캔(회전·원근·흐림·잡음·JPEG)·사진(어두운 바탕 위 종이)처럼 비틀어 만든다 — 참 변환을 알아 정합 오차를 잴 수 있다.
글자 판독이 필요한 시험은 판독 엔진(easyocr)이 있을 때만 돈다.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

import app.main as app_main
from core import cross_check as xc
from core import form_auto, forms
from core.pdf_reader import read_pdf
from tests import xv_synth

ROOT = Path(__file__).resolve().parents[1]
VALUES = {"조사지역": "가온천 하류 습지", "조사일자": "2026-05-13", "조사자": "김조사", "시작 시각": "09:30",
          "조사 방법": ["차량"], "관찰 기록": [{"종명": "중대백로", "개체수": "12", "행동": "먹이"}, {"종명": "왜가리", "개체수": "3"}],
          "특이사항": "물 수위 높음"}


# ---------------------------------------------------------------- 대조 규칙

def test_rules():
    has = {"ink": 0.03, "px": 300}
    cmp = xc.compare_cell
    assert cmp("text", "", has) == {"v": "missing"}
    assert cmp("text", "", dict(has, ocr="87", conf=0.9)) == {"v": "missing", "o": "87"}
    assert cmp("text", "갈대", {"ink": 0.0, "px": 0}) == {"v": "extra"}          # 종이에 없는 값
    assert cmp("text", "", {"ink": 0.0, "px": 0}) == {"v": "ok"}
    assert cmp("text", "갈대", {"ink": 0.003, "px": 40}) == {"v": "ok"}         # 애매한 잉크 — 판단하지 않음
    assert cmp("text", "", {"ink": 0.003, "px": 90})["v"] == "missing"          # 큰 칸에 짧게 쓴 글(화소 수)
    assert cmp("text", "", {"ink": 0.006, "px": 10})["v"] == "ok"               # 작은 칸의 잡티
    # 글자: 자모 편집거리 2 이상 + 신뢰도 0.8 이상만 강한 불일치
    assert cmp("text", "갈대군락", dict(has, ocr="버드나무", conf=0.95))["v"] == "mismatch"
    assert cmp("text", "갈대군락", dict(has, ocr="버드나무", conf=0.5))["v"] == "weak"
    assert cmp("text", "갈대", dict(has, ocr="칼대", conf=0.95))["v"] == "weak"   # 자모 하나 차이(판독 잡음일 수 있음)
    assert cmp("text", "물 수위 높음", dict(has, ocr="물수위높음", conf=0.6)) == {"v": "ok"}
    # 숫자·날짜·시각
    assert cmp("number", "12", dict(has, ocr="17", conf=0.95)) == {"v": "mismatch", "o": "17"}
    assert cmp("number", "1,234", dict(has, ocr="1234", conf=0.9)) == {"v": "ok"}
    assert cmp("number", 12, dict(has, ocr="12.0", conf=0.9)) == {"v": "ok"}
    assert cmp("date", "2026-05-13", dict(has, ocr="2026.5.13", conf=0.9)) == {"v": "ok"}
    assert cmp("date", "2026-05-13", dict(has, ocr="2026.5.18", conf=0.9))["v"] == "mismatch"
    assert cmp("time", "09:30", dict(has, ocr="0930", conf=1.0)) == {"v": "ok"}
    # 체크·고르기(인쇄된 네모의 잉크)
    assert cmp("check", False, {"chk": True}) == {"v": "choice", "o": True}
    assert cmp("check", True, {"chk": True}) == {"v": "ok"}
    assert cmp("choice", ["흐림"], {"sel": ["맑음"], "mk": {}}) == {"v": "choice", "o": ["맑음"]}
    assert cmp("choice", "맑음", {"sel": ["맑음"], "mk": {}}) == {"v": "ok"}
    assert cmp("text", "x", None) is None and cmp("text", "x", {"ocr": "x"}) is None
    assert xc.jamo("갈대") == "ㄱㅏㄹㄷㅐ" and xc.jamo_dist("가온천", "가운천") == 1
    # 종명 칸 — 분류군으로 대조(이명은 일치, 글자 하나 차이라도 다른 종은 불일치)
    r = {"청머리오리": "1005", "녹색머리오리": "1005", "쇠백로": "1004", "쇠백료": "1007"}.get     # 쇠백료: 자모 하나 차이의 가상 종
    sp = lambda typed, ocr, conf=0.9: cmp("text", typed, dict(has, ocr=ocr, conf=conf), resolve=r)   # noqa: E731
    assert sp("청머리오리", "녹색머리오리") == {"v": "ok", "syn": 1}
    assert cmp("text", "청머리오리", dict(has, ocr="녹색머리오리", conf=0.9))["v"] == "mismatch"   # 사전 없이는 다른 글자
    assert sp("쇠백로", "쇠백료") == {"v": "mismatch", "o": "쇠백료", "tx": 1}
    assert cmp("text", "쇠백로", dict(has, ocr="쇠백료", conf=0.9))["v"] == "weak"               # 사전 없이는 자모 하나 차이(약)
    assert sp("쇠백로", "쇠백르") == {"v": "weak", "o": "쇠백르"}


def test_js_rules_match_python():
    """입력 화면(worker/xv_core.js)과 PC(core/cross_check.py)의 대조 규칙이 같은 답을 낸다."""
    node = shutil.which("node")
    js = ROOT.parent / "worker" / "xv_core.js"
    if not node or not js.exists():
        pytest.skip("node 또는 worker/xv_core.js 없음")
    vectors = json.loads((ROOT / "tests" / "xv_vectors.json").read_text(encoding="utf-8"))
    script = ("import { XV_CORE } from " + json.dumps(js.as_uri()) + ";"
              "import { readFileSync } from 'node:fs';"
              "const f = new Function(XV_CORE + '; return xvCompare;')();"
              "const V = JSON.parse(readFileSync(process.argv[1], 'utf8'));"
              "process.stdout.write(JSON.stringify(V.map((x) => f(x.t, x.v, x.s, x.r ? (n) => x.r[n] || '' : undefined))));")
    out = subprocess.run([node, "--input-type=module", "-e", script, str(ROOT / "tests" / "xv_vectors.json")],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    want = [xc.compare_cell(x["t"], x["v"], x["s"], resolve=(lambda n, r=x["r"]: r.get(n, "")) if x.get("r") else None)
            for x in vectors]
    diff = [(x, g, w) for x, g, w in zip(vectors, got, want) if g != w]
    assert not diff, diff[:5]


# ---------------------------------------------------------------- 합성 원본

@pytest.fixture(scope="module")
def form(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("xv")
    spec = importlib.util.spec_from_file_location("make_examples", ROOT / "tools" / "make_examples.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    blank = tmp / "빈양식.pdf"
    mod.blank_form(blank)
    doc = read_pdf(str(blank))
    auto = form_auto.auto_form(app_main._suggest_all(doc, str(blank)), doc, str(blank))
    boxes = form_auto.enrich_light(forms.dedup_boxes(auto["boxes"]))
    d = forms.build_definition("t", boxes)
    from core.form_view import build_view
    view, _ = build_view(str(blank), boxes, d)
    d["view"] = view
    ref = xc.build_reference(str(blank), boxes, d, use_ocr=False)
    filled = tmp / "작성.pdf"
    xv_synth.fill_pdf(str(blank), str(filled), view, d["fields"], VALUES, seed=1)
    return {"tmp": tmp, "blank": blank, "boxes": boxes, "def": d, "view": view, "ref": ref,
            "img": xv_synth.render(str(filled)), "filled": filled}


def _corner_err(form, out, T, H):
    rh, rw = form["ref"].pages[0].shape
    k = form["img"].shape[1] / rw
    pts = np.array([[0, 0], [rw, 0], [rw, rh], [0, rh], [rw / 2, rh / 2]], float)
    return float(np.abs(xc._project(T @ np.diag([k, k, 1]), pts) - xc._project(H, pts)).max())


@pytest.mark.parametrize("kind,kw", [
    ("scan", dict(angle=1.4, persp=0.004, blur=0.6, noise=4, jpeg=80)),
    ("photo", dict(angle=-2.5, persp=0.03, blur=0.8, noise=6, jpeg=75, photo=True)),
])
def test_register_scan_and_photo(form, kind, kw):
    out, T = xv_synth.distort(form["img"], seed=3, **kw)
    g = xc._gray(out)
    al = xc.register(form["ref"].pages[0], form["ref"].words[0], g)
    assert al.method.endswith("+ecc") and al.method.startswith("skew" if kind == "scan" else "page")
    assert al.score >= 0.9
    assert _corner_err(form, out, T, al.H) <= 0.003 * out.shape[1]      # 쪽 폭의 0.3% 안(1650px 에서 5px)


def test_cell_signals_find_ink_checks_and_choice(form):
    out, _ = xv_synth.distort(form["img"], seed=4, angle=0.8, persp=0.005, blur=0.5, noise=3, jpeg=85)
    g = xc._gray(out)
    rg = form["ref"].pages[0]
    al = xc.register(rg, [], g)
    sig = xc.cell_signals(g, al.H, xc.warp_to_ref(g, al.H, rg.shape), rg, 0, form["view"], form["def"]["fields"], use_ocr=False)
    for k in ("조사지역", "조사일자", "조사자", "시작 시각", "특이사항"):
        assert xc.has_ink(sig[k]), k
    for k in ("종료 시각", "조사 기관", "확인자", "사진 설명"):
        assert xc.no_ink(sig[k]), k
    assert sig["조사 방법"]["sel"] == ["차량"]
    grid = sig["관찰 기록"]["cells"]
    assert xc.has_ink(grid[0][0]) and xc.has_ink(grid[0][1]) and xc.has_ink(grid[1][1])
    assert xc.no_ink(grid[0][3]) and xc.no_ink(grid[2][0])
    assert "현장 사진" not in sig and "제목" not in sig
    # 옮겨 적은 값과 대조: 그대로면 강한 판정 없음, 빠뜨리고·잘못 고르고·없는 값을 쓰면 그 칸만
    good = xc.compare_record(form["def"]["fields"], VALUES, {"cells": sig})
    assert not [k for k, v in good.items() if v["v"] in xc.STRONG]
    bad = dict(VALUES, 조사자="", 확인자="박확인", **{"조사 방법": ["도보"]})
    bad["관찰 기록"] = [{"종명": "중대백로", "개체수": "", "행동": "먹이"}, {"종명": "왜가리", "개체수": "3"}]
    got = {k: v["v"] for k, v in xc.compare_record(form["def"]["fields"], bad, {"cells": sig}).items() if v["v"] != "ok"}
    assert got == {"조사자": "missing", "확인자": "extra", "조사 방법": "choice", "관찰 기록#0,1": "missing"}


def test_bad_alignment_scores_low(form):
    out, _ = xv_synth.distort(form["img"], seed=5, angle=1.0, jpeg=85)
    g = xc._gray(out)
    rg = form["ref"].pages[0]
    al = xc.register(rg, [], g)
    shifted = al.H @ np.array([[1, 0, 14], [0, 1, 9], [0, 0, 1]], float)
    assert xc.align_score(rg, xc.warp_to_ref(g, shifted, rg.shape)) < xc.SCORE_OK <= al.score


def test_process_groups_pages_into_sheets(form):
    """여러 장을 한 PDF 로 — 한 쪽 양식이면 쪽마다 원본 한 벌, 펴 놓은 그림(JPEG)과 칸 신호."""
    import cv2
    import fitz
    pdf = fitz.open()
    for seed in (1, 2):
        out, _ = xv_synth.distort(form["img"], seed=seed, angle=0.7 * seed, jpeg=80)
        ok, buf = cv2.imencode(".jpg", out)
        pg = pdf.new_page(width=595, height=842)
        pg.insert_image(pg.rect, stream=buf.tobytes())
    data = pdf.tobytes()
    seen = []
    sheets = xc.process([("현장 원본.pdf", data)], form["ref"], form["view"], form["def"]["fields"], use_ocr=False,
                        progress=lambda i, n, m: seen.append((i, n)))
    assert [s.name for s in sheets] == ["현장 원본 1쪽", "현장 원본 2쪽"]
    for s in sheets:
        assert len(s.pages) == 1 and s.pages[0].page == 0 and s.pages[0].jpeg[:2] == b"\xff\xd8"
        assert len(s.pages[0].jpeg) < 900 * 1024 and s.pages[0].align.score >= 0.9 and not s.warnings
        assert s.signals["cells"]["조사 방법"]["sel"] == ["차량"] and s.signals["v"] == 1
    assert seen[-1] == (4, 4)


def test_group_sheets_multi_page():
    order = [0, 1]
    assert xc.group_sheets([0, 1, 0, 1], order) == [[0, 1], [2, 3]]
    assert xc.group_sheets([0, 1, None, 0, None, 1], order) == [[0, 1], [3, 5]]     # 사진 쪽은 건너뜀
    assert xc.group_sheets([1, 0, 1], order) == [[0], [1, 2]]


def test_quality_report():
    fields = [{"key": "개체수", "label": "개체수", "type": "number"}, {"key": "종명", "label": "종명", "type": "text"}]
    rec = lambda who, items, ms=60000: {"meta": {"sender": who, "xv": {"sid": "s", "ms": ms, "n": {"cells": 2},  # noqa: E731
                                                                     "fields": ["개체수", "종명"], "items": items}}}
    records = [rec("김", {"개체수": {"v": "mismatch", "a": 1}}), rec("김", {"개체수": {"v": "missing", "e": 1}}),
               rec("이", {"개체수": {"v": "extra", "k": 1}, "종명": {"v": "weak"}}), {"meta": {}}]
    q = xc.quality(fields, records)
    assert q["sheets"] == 3 and q["fixed"] == 2 and q["kept"] == 1
    top = q["fields"][0]
    assert top["key"] == "개체수" and top["seen"] == 3 and top["flag"] == 3 and top["fixed"] == 2 and top["caution"] is True
    kim = next(s for s in q["senders"] if s["sender"] == "김")
    assert kim["sheets"] == 2 and kim["fix_per_sheet"] == 1.0 and kim["avg_sec"] == 60.0


def test_ocr_anchor_and_candidates(form):
    """판독 엔진이 있으면 라벨 앵커 투영 변환을 쓰고, 숫자 칸 판독 후보를 낸다."""
    pytest.importorskip("easyocr")
    from core import ocr
    if not ocr.available():
        pytest.skip("판독 엔진 없음")
    ref = xc.build_reference(str(form["blank"]), form["boxes"], form["def"], use_ocr=True)
    out, T = xv_synth.distort(form["img"], seed=3, angle=1.4, persp=0.004, blur=0.6, noise=4, jpeg=80)
    g = xc._gray(out)
    al = xc.register(ref.pages[0], ref.words[0], g, xc._sheet_words(g, True))
    assert al.method.startswith("anchor") and al.anchors >= 6 and al.err <= xc.REPROJ_MAX
    sig = xc.cell_signals(g, al.H, xc.warp_to_ref(g, al.H, ref.pages[0].shape), ref.pages[0], 0, form["view"],
                          form["def"]["fields"], use_ocr=True)
    assert sig["관찰 기록"]["cells"][0][1].get("ocr") == "12"
    v = xc.compare_record(form["def"]["fields"], dict(VALUES, **{"관찰 기록": [{"종명": "중대백로", "개체수": "17", "행동": "먹이"},
                                                                          {"종명": "왜가리", "개체수": "3"}]}), {"cells": sig})
    assert v["관찰 기록#0,1"] == {"v": "mismatch", "o": "12"}
