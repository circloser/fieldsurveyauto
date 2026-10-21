"""입력 양식 선택 기능 — 목록에서 고르기(드롭다운)·표 열 목록·칸을 묶은 '하나만 고르기'·사진 촬영 위치.

칸 묶기는 검토 화면(static/entry.js groupSelected)이 묶음의 첫 칸을 고르기 항목으로 바꾸고 묶은 칸마다 선택지 자리
(marks, cell=True)를 둔다. 칸 안에 인쇄된 라벨은 남기고, 칸 안에 그려진 네모가 있으면 √ 를 그 네모에 찍는다.
"""
from __future__ import annotations

import io
from pathlib import Path

from core import forms
from core.form_auto import definition_attrs
from core.form_fill import fill_pdf, photo_gps_of
from core.form_view import build_view

LABELS = ["도보", "차량", "선박"]


def _cell(i):
    x0 = 100 + 100 * i
    return x0, 100, x0 + 100, 130


def _square(i):
    x0 = 100 + 100 * i
    return x0 + 70, 108, x0 + 84, 122


def _pdf(path: Path) -> None:
    """한 줄에 칸 셋('도보 □ | 차량 □ | 선박 □') — 작성 예시처럼 차량 네모에 √ 가 인쇄돼 있다."""
    import fitz
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    font = fitz.Font("cjk")
    tw = fitz.TextWriter(page.rect)
    for i, lab in enumerate(LABELS):
        page.draw_rect(fitz.Rect(*_cell(i)), color=(0, 0, 0), width=0.8)
        page.draw_rect(fitz.Rect(*_square(i)), color=(0, 0, 0), width=0.8)
        tw.append((_cell(i)[0] + 8, 120), lab, font=font, fontsize=12)
    sx0, sy0, sx1, sy1 = _square(1)
    tw.append((sx0 + 2, sy1 - 2), "√", font=font, fontsize=11)
    tw.write_text(page)
    doc.save(str(path))


def _group_box():
    marks = [{"label": lab, **dict(zip(("x0", "y0", "x1", "y1"), _cell(i))), "cell": True} for i, lab in enumerate(LABELS)]
    return {"field": "조사 방법", "page": 0, "x0": 100, "y0": 100, "x1": 400, "y1": 130, "mode": "text", "order": 1,
            "form": {"type": "choice", "label": "조사 방법", "options": list(LABELS), "marks": marks, "group_of": []}}


def _group_boxes():
    """검토 화면이 묶은 그대로 — 묶음 항목 + 묶음에 들어간 체크 칸 둘(skip·grouped, 원래 칸 자리·모드 그대로)."""
    members = [{"field": lab, "page": 0, **dict(zip(("x0", "y0", "x1", "y1"), _cell(i))), "mode": "check", "order": i + 1,
                "form": {"skip": True, "grouped": "조사 방법"}} for i, lab in enumerate(LABELS) if i]
    return [_group_box()] + members


def _dark(png_or_pix, rect, scale) -> float:
    """그림의 rect(PDF 좌표) 안 어두운 화소 비율."""
    from PIL import Image
    im = Image.open(io.BytesIO(png_or_pix)).convert("L")
    x0, y0, x1, y1 = (int(v * scale) for v in rect)
    crop = im.crop((x0, y0, x1, y1))
    px = list(crop.getdata())
    return sum(1 for p in px if p < 128) / max(1, len(px))


def test_definition_attrs_list_other_and_table_column_lists():
    a = definition_attrs({"form": {"type": "choice", "display": "list", "options": ["갯벌", "습지", "갯벌"], "other": "직접 입력"}}, "text")
    assert a == {"type": "choice", "options": ["갯벌", "습지"], "multiple": False, "other": "직접 입력", "display": "list"}
    m = definition_attrs({"form": {"type": "choice", "display": "list", "multiple": True, "options": ["a", "b"]}}, "text")
    assert "display" not in m                                             # 여러 개 고르기는 드롭다운이 아니다
    t = definition_attrs({"form": {"col_opts": {"행동": ["채식", " ", "휴식", "채식"], "비고": [], "x": "문자열"}}}, "table")
    assert t == {"type": "table", "col_opts": {"행동": ["채식", "휴식"]}}
    d = forms.build_definition("t", [{"field": "관찰", "page": 0, "x0": 0, "y0": 0, "x1": 9, "y1": 9, "mode": "table",
                                       "columns": ["종명", "행동"], "form": {"col_opts": {"행동": ["채식"], "없는 열": ["x"]}}}])
    assert d["fields"][0]["col_opts"] == {"행동": ["채식"]}


def test_grouped_cells_view_marks_and_pdf_keep_labels(tmp_path):
    import fitz
    pdf = tmp_path / "양식.pdf"
    _pdf(pdf)
    boxes = _group_boxes()
    d = forms.build_definition("t", boxes)
    assert [x["key"] for x in d["fields"]] == ["조사 방법"]                    # 묶음에 들어간 칸은 따로 없다
    f = d["fields"][0]
    assert f["type"] == "choice" and f["options"] == LABELS and not f.get("multiple")
    view, images = build_view(str(pdf), boxes, d)
    assert view and images
    it = view["items"]["조사 방법"]
    w, h = view["pages"][0]["w"], view["pages"][0]["h"]
    for i, m in enumerate(it["marks"]):                                   # √ 자리는 칸 안의 네모(칸 전체가 아니라)
        sx0, sy0, sx1, sy1 = _square(i)
        assert abs(m["r"][0] * w - sx0) < 2 and abs(m["r"][2] * w - sx1) < 2 and abs(m["r"][1] * h - sy0) < 2, m
    png = images[0][1]
    scale = __import__("PIL.Image", fromlist=["Image"]).open(io.BytesIO(png)).width / 595
    for i in range(3):                                                    # 쪽 그림: 인쇄된 라벨은 그대로
        x0, y0 = _cell(i)[:2]
        assert _dark(png, (x0 + 6, 106, x0 + 40, 124), scale) > 0.05, LABELS[i]
    sx0, sy0, sx1, sy1 = _square(1)                                       # 작성 예시의 √ 는 지움(네모 안쪽이 비어 보임)
    assert _dark(png, (sx0 + 2, sy0 + 2, sx1 - 2, sy1 - 2), scale) < 0.08

    out = tmp_path / "채움.pdf"
    fill_pdf(str(pdf), boxes, [{"seq": 1, "id": "e1", "created": "2026-10-21T00:00:00Z", "values": {"조사 방법": ["선박"]}, "meta": {}}],
             str(out), footer=False)
    page = fitz.open(str(out))[0]
    z = 3
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False).tobytes("png")
    for i in range(3):
        x0 = _cell(i)[0]
        assert _dark(pix, (x0 + 6, 106, x0 + 40, 124), z) > 0.05, LABELS[i]   # PDF: 라벨이 흰색으로 덮이지 않는다
    ink = [_dark(pix, (s[0] + 2, s[1] + 2, s[2] - 2, s[3] - 2), z) for s in map(_square, range(3))]
    assert ink[2] > 0.06 and ink[1] < 0.06 and ink[0] < 0.06, ink        # 고른 '선박' 네모에만 √(예시 √ 는 지움 · 묶인 체크 칸이 √ 를 덮지 않음)


def test_grouped_ox_cells_keep_their_letter_labels(tmp_path):
    """라벨이 O·X 인 칸(네모 없음)을 묶어도 라벨 글자를 √ 로 여겨 지우지 않는다 — 예시 √ 만 지운다."""
    import fitz
    pdf = tmp_path / "ox.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    font = fitz.Font("cjk")
    tw = fitz.TextWriter(page.rect)
    for i, lab in enumerate(["O", "X"]):
        page.draw_rect(fitz.Rect(*_cell(i)), color=(0, 0, 0), width=0.8)
        tw.append((_cell(i)[0] + 8, 122), lab, font=font, fontsize=14)
    tw.append((_cell(0)[0] + 60, 122), "√", font=font, fontsize=12)          # 작성 예시의 √
    tw.write_text(page)
    doc.save(str(pdf))
    marks = [{"label": lab, **dict(zip(("x0", "y0", "x1", "y1"), _cell(i))), "cell": True} for i, lab in enumerate(["O", "X"])]
    boxes = [{"field": "판정", "page": 0, "x0": 100, "y0": 100, "x1": 300, "y1": 130, "mode": "text", "order": 1,
              "form": {"type": "choice", "label": "판정", "options": ["O", "X"], "marks": marks, "group_of": []}},
             {"field": "X", "page": 0, **dict(zip(("x0", "y0", "x1", "y1"), _cell(1))), "mode": "text", "order": 2,
              "form": {"skip": True, "grouped": "판정"}}]
    d = forms.build_definition("t", boxes)
    view, images = build_view(str(pdf), boxes, d)
    png = images[0][1]
    scale = __import__("PIL.Image", fromlist=["Image"]).open(io.BytesIO(png)).width / 595
    for i in range(2):
        x0 = _cell(i)[0]
        assert _dark(png, (x0 + 6, 106, x0 + 22, 126), scale) > 0.05      # O·X 라벨은 그대로
    assert _dark(png, (_cell(0)[0] + 58, 106, _cell(0)[0] + 74, 126), scale) < 0.03   # 예시 √ 는 지움
    out = tmp_path / "ox_fill.pdf"
    fill_pdf(str(pdf), boxes, [{"seq": 1, "id": "e1", "created": "", "values": {"판정": "X"}, "meta": {}}], str(out), footer=False)
    pix = fitz.open(str(out))[0].get_pixmap(matrix=fitz.Matrix(3, 3), alpha=False).tobytes("png")
    for i in range(2):
        x0 = _cell(i)[0]
        assert _dark(pix, (x0 + 6, 106, x0 + 22, 126), 3) > 0.05
    picked = _dark(pix, (_cell(1)[0] + 40, 104, _cell(1)[0] + 62, 128), 3)
    other = _dark(pix, (_cell(0)[0] + 40, 104, _cell(0)[0] + 62, 128), 3)
    assert picked > 0.01 and other < 0.003, (picked, other)              # 고른 X 칸 가운데만 √(O 칸의 예시 √ 는 지움)


def test_photo_gps_of_validates_and_prefers_merged_value():
    e = {"meta": {"photo_gps": {"사진": {"lat": "37.5", "lon": 127, "alt": "x", "t": " 2026-10-21 10:00 "}}}}
    assert photo_gps_of(e, "사진") == {"lat": 37.5, "lon": 127.0, "t": "2026-10-21 10:00"}
    assert photo_gps_of({"meta": {"photo_gps": {"사진": {"lat": 95, "lon": 1}}}}, "사진") is None
    assert photo_gps_of({"meta": {"photo_gps": ["x"]}}, "사진") is None
    assert photo_gps_of({"meta": "깨짐"}, "사진") is None
    merged = {"photo_gps": {"사진": {"lat": 1, "lon": 2}}, "meta": {"photo_gps": {"사진": {"lat": 3, "lon": 4}}}}
    assert photo_gps_of(merged, "사진") == {"lat": 1.0, "lon": 2.0}       # current_records 가 사진 출처를 따라 붙인 값
