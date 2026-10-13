"""작성된 조사표·√ 표시 칸 고르기 — 칸 이름(머리글 줄), √ 칸 고르기 목록, 휴대전화 그림의 예시 값 덮기.

실제 사례(인공 구조물 현장조사표 — 탄천·학산천·양양남대천, 한글→PDF 작성본):
  · 머리글 줄(보 길이 | 보 마루폭 | …)끼리 '라벨|값'으로 짝지어져 머리글 칸에 엉뚱한 이름의 박스가 생기고,
    작성 예시 값(전남·백수읍)이 이름이 되었다.
  · '콘크리트 [ ] 돌 [√]' · '균열 → 없음 / 누수(미확인·확인)' 같은 √ 칸 선택지가 선택지마다 글 칸(탄천 두 쪽 81칸)이 되었다.
  · 휴대전화 그림에서 칸 전체를 덮어 라벨 칸에 잘못 놓인 박스가 라벨·그림까지 지웠다.
가상의 PDF 를 그때그때 그려 시험한다(실제 조사표는 저장소에 없음).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import fitz
import pytest

import app.main as app_main
from core import form_auto, forms
from core.pdf_reader import read_pdf

ROOT = Path(__file__).resolve().parents[1]
FONT = None


def _font():
    global FONT
    if FONT is None:
        FONT = fitz.Font("cjk")
    return FONT


class Sheet:
    """칸(선) + 가운데 글자로 가상의 조사표를 그린다."""

    def __init__(self):
        self.doc = fitz.open()
        self.page = self.doc.new_page(width=595, height=842)
        self.tw = fitz.TextWriter(self.page.rect)

    def cell(self, x0, y0, x1, y1, text="", size=9.0, color=(0, 0, 0)):
        self.page.draw_rect(fitz.Rect(x0, y0, x1, y1), color=(0, 0, 0), width=0.8)
        if text:
            tw = self.tw if color == (0, 0, 0) else fitz.TextWriter(self.page.rect, color=color)
            w = _font().text_length(text, fontsize=size)
            tw.append((x0 + (x1 - x0 - w) / 2, (y0 + y1) / 2 + size * 0.35), text, font=_font(), fontsize=size)
            if tw is not self.tw:
                tw.write_text(self.page)

    def text(self, x, y, text, size=9.0):
        self.tw.append((x, y), text, font=_font(), fontsize=size)

    def save(self, path: Path) -> Path:
        self.tw.write_text(self.page)
        self.doc.save(str(path))
        self.doc.close()
        return path


def _auto(path: Path) -> dict:
    doc = read_pdf(str(path), ocr_scanned=False)
    return form_auto.auto_form(app_main._suggest_all(doc, str(path)), doc, str(path))


def _live(boxes):
    return [b for b in boxes if b.get("mode") != "title" and not (b.get("form") or {}).get("skip")]


def _by(boxes):
    return {form_auto.box_label(b): b for b in _live(boxes)}


def _structure_sheet(path: Path, filled: bool) -> Path:
    """인공 구조물 조사표 축소판 — filled=True 면 작성 예시(값·√ 가 인쇄됨)."""
    s = Sheet()
    v = (lambda t: t) if filled else (lambda t: "")
    # 행정구역: 두 줄을 묶는 왼쪽 라벨 + 머리글 줄 + 값 줄
    s.cell(60, 60, 130, 100, "행정구역명")
    for i, (h, val) in enumerate([("시,도", "경기도"), ("시,군,구", "용인시"), ("읍,면,동", "마북동")]):
        s.cell(130 + i * 70, 60, 200 + i * 70, 80, h)
        s.cell(130 + i * 70, 80, 200 + i * 70, 100, v(val))
    s.cell(340, 60, 420, 100, "하천명")
    s.cell(420, 60, 535, 100, v("탄천"))
    # 제원: 머리글 줄 + 값 줄(줄 라벨 없음)
    s.cell(60, 100, 535, 118, "구조물 제원(m)")
    heads = ["보 길이", "보 마루폭", "보 하단폭", "물받이 길이", "월류수심"]
    vals = ["10.5", "6", "6.2", "12", "0.4"]
    w = (535 - 60) / len(heads)
    for i, (h, val) in enumerate(zip(heads, vals)):
        s.cell(60 + i * w, 118, 60 + (i + 1) * w, 136, h)
        s.cell(60 + i * w, 136, 60 + (i + 1) * w, 154, v(val))
    # 재질: 구역 제목 줄 + '이름 칸 | √ 칸' 번갈아
    s.cell(60, 154, 535, 172, "구조물 재질")
    mats = [("콘크리트", ""), ("돌", "√"), ("복합", ""), ("가동보", "")]
    w = (535 - 60) / 8
    for i, (name, mark) in enumerate(mats):
        s.cell(60 + 2 * i * w, 172, 60 + (2 * i + 1) * w, 190, name)
        s.cell(60 + (2 * i + 1) * w, 172, 60 + (2 * i + 2) * w, 190, v(mark))
    # 물리적 상태: 겹친 머리글(균열 → 없음 / 누수(미확인·확인), 세굴 → 없음 / 노출(없음·있음)) + √ 줄
    y = 190
    s.cell(60, y, 130, y + 68, "물리적 상태")
    xs = [130, 197, 264, 331, 398, 465, 535]
    s.cell(xs[0], y, xs[3], y + 17, "균열")
    s.cell(xs[3], y, xs[6], y + 17, "세굴")
    s.cell(xs[0], y + 17, xs[1], y + 51, "없음")
    s.cell(xs[1], y + 17, xs[3], y + 34, "누수")
    s.cell(xs[3], y + 17, xs[4], y + 51, "없음")
    s.cell(xs[4], y + 17, xs[6], y + 34, "노출")
    for i, h in ((1, "미확인"), (2, "확인"), (4, "없음"), (5, "있음")):
        s.cell(xs[i], y + 34, xs[i + 1], y + 51, h)
    marks = ["√", "", "", "", "√", "√"]                        # 세굴은 √ 둘 → 여러 개 고르기
    for i in range(6):
        s.cell(xs[i], y + 51, xs[i + 1], y + 68, v(marks[i]))
    # 물 흐름: 왼쪽 라벨 + 머리글(가동보 → 열림·닫힘) + √ 줄
    y = 258
    s.cell(60, y, 130, y + 51, "물 흐름")
    fx = [130, 211, 292, 373, 454, 535]
    s.cell(fx[0], y, fx[1], y + 34, "없음(단절)")
    s.cell(fx[1], y, fx[2], y + 34, "월류")
    s.cell(fx[2], y, fx[3], y + 34, "어도 유입")
    s.cell(fx[3], y, fx[5], y + 17, "가동보")
    s.cell(fx[3], y + 17, fx[4], y + 34, "열림")
    s.cell(fx[4], y + 17, fx[5], y + 34, "닫힘")
    for i in range(5):
        s.cell(fx[i], y + 34, fx[i + 1], y + 51, v("√" if i == 1 else ""))
    # 특이사항: '라벨 : 값' 줄과 안내 줄
    s.cell(60, 309, 130, 340, "특이사항")
    s.cell(130, 309, 535, 340)
    s.text(135, 322, "강수일수 : " + ("4일" if filled else "") + "   강수량 : " + ("27.0" if filled else "") + "mm", size=8.5)
    s.text(135, 334, "※ 최근 한 달 기준", size=8)
    return s.save(path)


@pytest.fixture(scope="module")
def sheets(tmp_path_factory):
    d = tmp_path_factory.mktemp("cells")
    return {"blank": _structure_sheet(d / "빈양식.pdf", False), "filled": _structure_sheet(d / "작성본.pdf", True)}


@pytest.mark.parametrize("kind", ["blank", "filled"])
def test_header_rows_name_value_cells(sheets, kind):
    """머리글 줄 아래 값 칸은 머리글 이름, 머리글 칸 자체는 박스가 없다(작성본에서도 예시 값이 이름이 되지 않음)."""
    from core.pdf_pipeline import suggest_cells_maximal
    boxes = suggest_cells_maximal(str(sheets[kind]), 0)
    by = {b["field"]: b for b in boxes}
    for name, x0 in (("시,도", 130), ("시,군,구", 200), ("읍,면,동", 270)):
        assert abs(by[name]["x0"] - x0) < 2 and abs(by[name]["y0"] - 80) < 2, name    # 아래 값 칸
    assert abs(by["보 길이"]["y0"] - 136) < 2 and by["보 길이"]["mode"] == "number"
    assert abs(by["물받이 길이"]["y0"] - 136) < 2
    names = [b["field"] for b in boxes]
    for bad in ("경기도", "용인시", "마북동", "10.5", "12"):
        assert bad not in names, bad
    assert not any(abs(b["y0"] - 118) < 2 for b in boxes if b["mode"] != "title")      # 머리글 줄엔 박스 없음
    assert not any(abs(b["y0"] - 60) < 2 and b["x0"] < 330 for b in boxes)


@pytest.mark.parametrize("kind", ["blank", "filled"])
def test_cell_mark_choices(sheets, kind):
    """√ 칸 고르기 — 번갈아 놓인 줄(재질), 겹친 머리글(균열·세굴), 왼쪽 라벨 + 머리글(물 흐름)."""
    r = _auto(sheets[kind])
    by = _by(r["boxes"])
    mat = by["구조물 재질"]["form"]
    assert mat["type"] == "choice" and mat["options"] == ["콘크리트", "돌", "복합", "가동보"]
    assert [m["label"] for m in mat["marks"]] == mat["options"]
    m_stone = mat["marks"][1]                                   # √ 자리 = 돌 오른쪽 칸
    assert abs(m_stone["x0"] - (60 + 475 / 8 * 3)) < 2 and abs(m_stone["y0"] - 172) < 2
    crack = by["균열"]["form"]
    assert crack["type"] == "choice" and crack["options"] == ["없음", "누수-미확인", "누수-확인"]
    scour = by["세굴"]["form"]
    assert scour["options"] == ["없음", "노출-없음", "노출-있음"]
    assert scour["multiple"] is (kind == "filled") and crack["multiple"] is False   # 작성본에 √ 둘 → 여러 개
    flow = by["물 흐름"]["form"]
    assert flow["options"] == ["없음(단절)", "월류", "어도 유입", "가동보-열림", "가동보-닫힘"]
    assert all(abs(m["y0"] - 292) < 2 for m in flow["marks"])
    # 선택지마다 따로 생기던 글 칸이 없다
    labels = set(by)
    for bad in ("콘크리트", "돌", "없음", "미확인", "월류", "열림", "균열_없음", "가동보_열림"):
        assert bad not in labels, bad
    assert by["보 마루폭"]["form"]["type"] == "number"           # 수치 머리글 표는 고르기가 아니다
    assert by["시,도"]["form"]["type"] == "text"                # 값 적는 표(빈칸)도 고르기가 아니다


def test_filled_sample_flag(sheets, tmp_path):
    assert _auto(sheets["blank"])["filled_sample"] is None
    flag = _auto(sheets["filled"])["filled_sample"]
    assert flag and flag["cells"] >= 3 and flag["cells"] <= flag["of"]
    spec = importlib.util.spec_from_file_location("make_examples", ROOT / "tools" / "make_examples.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    blank = tmp_path / "빈양식.pdf"
    mod.blank_form(blank)
    r = _auto(blank)
    assert r["filled_sample"] is None and r["scanned"] is False            # 설명서 빈 양식은 그대로


def test_alternating_label_value_rows_are_not_headers(tmp_path):
    """작성본 '조사자 | 홍길동 | 날씨 | 맑음' 아래 '시작 시각 | 09:00 | 종료 시각 | 11:30' — 머리글 줄로 보지 않는다."""
    from core.pdf_pipeline import suggest_cells_maximal
    s = Sheet()
    rows = [("조사지역", "가온천 습지", "조사일자", "2026-04-12"), ("조사자", "홍길동", "날씨", "맑음"),
            ("시작 시각", "09:00", "종료 시각", "11:30")]
    for i, row in enumerate(rows):
        for j, (x0, x1) in enumerate(((60, 140), (140, 330), (330, 410), (410, 535))):
            s.cell(x0, 100 + i * 24, x1, 124 + i * 24, row[j])
    p = s.save(tmp_path / "작성본.pdf")
    names = {b["field"] for b in suggest_cells_maximal(str(p), 0)}
    assert {"조사지역", "조사일자", "조사자", "날씨", "시작 시각", "종료 시각"} <= names
    assert not any("_" in n for n in names) and "홍길동" not in names


def test_clean_names():
    from core.pdf_pipeline import _clean_name, _unit_only
    assert _clean_name("(보코드) 5220730") == "보코드"
    assert _clean_name("유폭 8.5m") == "유폭" and _clean_name("거리(좌측) 1m") == "거리(좌측)"
    assert _clean_name("조사자 1") == "조사자 1" and _clean_name("보 길이 (m)") == "보 길이 (m)"
    assert _clean_name("거리(좌측)   m") == "거리(좌측) (m)"
    assert _unit_only("( cm) ( cm) ( cm)") == "cm" and _unit_only("(15 cm) 0.2 1 2") == "cm"
    assert _unit_only("조사자") is None
    assert form_auto._scan_name("농소종 현황") == "동소종 현황" and form_auto._scan_name("포관") == "포란"
    assert form_auto._scan_name("[알 (Egg)") == "알" and form_auto._scan_name("설명 )") == "설명"


def _png_dark(png: bytes, rect_pt, page_w: float, inset: float = 2.0) -> int:
    import io as _io

    from PIL import Image
    im = Image.open(_io.BytesIO(png)).convert("L")
    z = im.width / page_w
    x0, y0, x1, y1 = rect_pt
    crop = im.crop((round((x0 + inset) * z), round((y0 + inset) * z), round((x1 - inset) * z), round((y1 - inset) * z)))
    return sum(1 for p in crop.getdata() if p < 128)


def test_view_covers_values_only(sheets):
    """휴대전화 그림 — 값·√ 만 덮고, 라벨·'라벨 :'·단위·안내 줄은 남긴다."""
    from core.form_view import build_view
    r = _auto(sheets["filled"])
    boxes = form_auto.enrich_light(forms.dedup_boxes([b for b in r["boxes"] if str(b.get("field") or "").strip()]))
    d = forms.build_definition("t", boxes)
    view, images = build_view(str(sheets["filled"]), boxes, d)
    png = images[0][1]
    assert _png_dark(png, (130, 80, 200, 100), 595) == 0                    # 값 '경기도' 덮음
    assert _png_dark(png, (60, 136, 155, 154), 595) == 0                    # 값 '10.5' 덮음
    assert _png_dark(png, (60, 118, 155, 136), 595) > 10                    # 머리글 '보 길이' 남음
    assert _png_dark(png, (237.5, 172, 296.9, 190), 595) == 0               # √ 칸의 예시 √ 덮음
    assert _png_dark(png, (60, 172, 119, 190), 595) > 10                   # 선택지 '콘크리트' 남음
    assert _png_dark(png, (133, 312, 190, 325), 595, inset=0) > 10          # '강수일수 :' 남음
    assert _png_dark(png, (133, 326, 260, 338), 595, inset=0) > 10          # '※ 최근 한 달 기준' 남음
    # 고르기 √ 자리는 휴대전화가 √ 를 그릴 칸 자리
    marks = view["items"]["구조물 재질"]["marks"]
    assert [m["label"] for m in marks] == ["콘크리트", "돌", "복합", "가동보"]
    assert abs(marks[1]["r"][0] - (60 + 475 / 8 * 3) / 595) < 0.005


def test_view_keeps_misplaced_labels_drawings_and_unfills_glyphs(tmp_path):
    """라벨 칸에 잘못 놓인 박스도 라벨은 남기고, 칸 안의 그림(벡터·삽입 그림)은 사진 칸이 아니면 덮지 않는다.
    예시로 칠한 글자 네모(■)는 빈 네모로."""
    from core.form_view import build_view
    s = Sheet()
    s.cell(60, 100, 200, 124, "물받이 길이")                 # 라벨 칸 — 여기에 박스가 잘못 놓임
    s.cell(200, 100, 340, 124, "12.5")
    s.cell(60, 130, 340, 260)                              # 그림 칸(벡터 도형 + 안내)
    s.page.draw_rect(fitz.Rect(90, 150, 200, 220), color=(0.1, 0.3, 0.8), fill=(0.2, 0.5, 0.9))
    s.text(80, 250, "※ 보 전체 길이를 측정", size=8)
    s.text(60, 290, "■알  □새끼  ■성조", size=10)
    p = s.save(tmp_path / "그림.pdf")
    boxes = [
        {"field": "보 하단폭", "page": 0, "x0": 60, "y0": 100, "x1": 200, "y1": 124, "mode": "text", "order": 1},
        {"field": "물받이 길이", "page": 0, "x0": 200, "y0": 100, "x1": 340, "y1": 124, "mode": "number", "order": 2},
        {"field": "보 그림", "page": 0, "x0": 60, "y0": 130, "x1": 340, "y1": 260, "mode": "text", "order": 3},
    ]
    pg = read_pdf(str(p), ocr_scanned=False).pages[0]
    g = form_auto.detect_choices(str(p), pg, cells=[])
    assert g and [m["label"] for m in g[0]["marks"]] == ["알", "새끼", "성조"]
    boxes.append({"field": "성장단계", "page": 0, **g[0]["region"], "mode": "text", "order": 4,
                  "form": {"type": "choice", "options": g[0]["options"], "marks": g[0]["marks"]}})
    d = forms.build_definition("t", boxes)
    view, images = build_view(str(p), boxes, d)
    png = images[0][1]
    assert _png_dark(png, (60, 100, 200, 124), 595) > 10                  # 라벨 '물받이 길이' 남음
    assert _png_dark(png, (200, 100, 340, 124), 595) == 0                 # 값 12.5 덮음
    assert _png_dark(png, (95, 155, 195, 215), 595, inset=0) > 1000       # 벡터 그림 남음
    assert _png_dark(png, (75, 240, 200, 255), 595, inset=0) > 10         # '※ …' 안내 남음
    # 원본에서 ■ 의 검은 네모 자리 → 그림에서는 속이 비고(가운데 흰색) 테두리만 남아야 한다
    src = fitz.open(str(p))[0]
    ch = next(c for b in src.get_text("rawdict")["blocks"] for ln in b.get("lines", []) for sp in ln["spans"]
              for c in sp["chars"] if c["c"] == "■")
    z = 8
    pix = src.get_pixmap(matrix=fitz.Matrix(z, z), clip=fitz.Rect(ch["bbox"]), colorspace=fitz.csGRAY)
    dark = [(i % pix.width, i // pix.width) for i, v in enumerate(pix.samples) if v < 110]
    x0, y0 = ch["bbox"][0] + min(d[0] for d in dark) / z, ch["bbox"][1] + min(d[1] for d in dark) / z
    x1, y1 = ch["bbox"][0] + max(d[0] for d in dark) / z, ch["bbox"][1] + max(d[1] for d in dark) / z
    cx, cy, q = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) * 0.2
    assert _png_dark(png, (cx - q, cy - q, cx + q, cy + q), 595, inset=0) == 0           # ■ 속은 비고
    assert _png_dark(png, (x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5), 595, inset=0) > 5    # 네모 테두리는 남음


def test_cell_choice_fill_pdf(sheets, tmp_path):
    """PDF 채우기 — 고른 선택지의 √ 칸에 √, 작성 예시의 √ 는 지운다."""
    from core.form_fill import fill_pdf
    r = _auto(sheets["filled"])
    box = next(b for b in r["boxes"] if form_auto.box_label(b) == "구조물 재질")
    out = tmp_path / "채움.pdf"
    fill_pdf(str(sheets["filled"]), [box], [{"seq": 1, "values": {box["field"]: "복합"}}], str(out), footer=False)
    pg = fitz.open(str(out))[0]

    def dark(m):
        pix = pg.get_pixmap(dpi=144, clip=fitz.Rect(m["x0"] + 2, m["y0"] + 2, m["x1"] - 2, m["y1"] - 2))
        return sum(1 for i in range(0, len(pix.samples), pix.n) if pix.samples[i] < 128)
    marks = {m["label"]: m for m in box["form"]["marks"]}
    assert dark(marks["복합"]) > 5 and dark(marks["돌"]) == 0 and dark(marks["콘크리트"]) == 0


def test_analyze_returns_flags(sheets, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app_main.config, "UPLOAD_DIR", tmp_path / "up")         # 실제 data/ 는 건드리지 않는다
    monkeypatch.setattr(app_main.config, "PDF_CACHE_DIR", tmp_path / "cache")
    (tmp_path / "cache").mkdir()
    c = TestClient(app_main.app)
    with open(sheets["filled"], "rb") as fh:
        a = c.post("/api/forms/auto/analyze", files={"file": ("작성본.pdf", fh, "application/pdf")}).json()
    assert a["filled_sample"]["cells"] >= 3 and a["scanned"] is False
    with open(sheets["blank"], "rb") as fh:
        b = c.post("/api/forms/auto/analyze", files={"file": ("빈양식.pdf", fh, "application/pdf")}).json()
    assert b["filled_sample"] is None
