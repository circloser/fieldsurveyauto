"""조사표 → 디지털 입력 양식 자동 고도화(core/form_auto) + 올리기→검토→공개 API.

빈 양식은 설명서 예제와 같은 생성기(tools/make_examples.blank_form)로 그때그때 만든다(예제 PDF 는 저장소에 없음).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as app_main
from core import form_auto, forms
from core.pdf_reader import read_pdf
from tests.test_forms import BOXES, _Cloud, _phone_submit, cloud  # noqa: F401  (cloud 는 픽스처)

BOXES_NO_PDF = BOXES[:4]

ROOT = Path(__file__).resolve().parents[1]


def _blank(path: Path) -> Path:
    spec = importlib.util.spec_from_file_location("make_examples", ROOT / "tools" / "make_examples.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.blank_form(path)
    return path


@pytest.fixture(scope="module")
def blank(tmp_path_factory):
    return _blank(tmp_path_factory.mktemp("auto") / "빈양식.pdf")


@pytest.fixture(scope="module")
def auto(blank):
    doc = read_pdf(str(blank))
    return form_auto.auto_form(app_main._suggest_all(doc, str(blank)), doc, str(blank))


def _by_label(boxes):
    return {form_auto.box_label(b): b for b in boxes}


def test_auto_form_choice_from_drawn_squares(auto):
    by = _by_label(auto["boxes"])
    m = by["조사 방법"]["form"]
    assert m["type"] == "choice" and m["options"] == ["도보", "차량", "선박", "기타"] and m["multiple"] is False
    assert [k["label"] for k in m["marks"]] == ["도보", "차량", "선박", "기타"]
    assert m["marks"][-1].get("circle") is True and not m["marks"][0].get("circle")     # 네모 없는 '기타'는 동그라미
    other = next(b for b in auto["boxes"] if (b.get("form") or {}).get("show_if"))
    assert other["form"]["show_if"] == {"field": "조사 방법", "value": "기타"} and other["form"]["required"] is False
    assert auto["choices"] == 1
    # 라벨 칸('조사 방법' 이 인쇄된 칸)은 입력 항목이 아니다
    assert not any(b.get("field") == "시작 시각" and b["y0"] > 160 for b in auto["boxes"])


def test_auto_form_types_required_photo_table(auto):
    by = _by_label(auto["boxes"])
    f = lambda k: by[k]["form"]  # noqa: E731
    assert f("조사일자")["type"] == "date" and f("조사일자")["required"] is True
    assert f("조사지역")["required"] is True and f("조사자")["required"] is True
    assert f("시작 시각")["type"] == "time" and f("종료 시각")["type"] == "time"
    assert f("날씨")["type"] == "choice" and "맑음" in f("날씨")["options"] and f("날씨")["other"]
    assert f("특이사항")["multiline"] is True and f("확인자")["required"] is False
    assert by["현장 사진"]["mode"] == "image"                         # 이름 없는 큰 빈칸 + 위 제목 → 사진
    assert by["관찰 기록"]["mode"] == "table" and f("관찰 기록")["col_types"] == {"개체수": "number"}
    assert by["야생조류 현장 조사표"]["mode"] == "title" and auto["title"] == "야생조류 현장 조사표"
    assert [b["order"] for b in auto["boxes"]] == list(range(1, len(auto["boxes"]) + 1))


def test_glyph_squares_and_multi_choice(tmp_path):
    import fitz
    path = tmp_path / "glyph.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    font = fitz.Font("cjk")
    tw = fitz.TextWriter(page.rect)
    tw.append((60, 100), "기상 상태", font=font, fontsize=10)
    tw.append((140, 100), "□맑음  □흐림  □비", font=font, fontsize=10)
    tw.append((60, 140), "서식지(복수 선택)", font=font, fontsize=10)
    tw.append((200, 140), "□ 갯벌  □ 논  □ 하천", font=font, fontsize=10)
    tw.write_text(page)
    doc.save(str(path))
    doc.close()
    pg = read_pdf(str(path), ocr_scanned=False).pages[0]
    groups = form_auto.detect_choices(str(path), pg, cells=[])
    by = {g["label"]: g for g in groups}
    assert by["기상 상태"]["options"] == ["맑음", "흐림", "비"]
    assert by["서식지(복수 선택)"]["options"] == ["갯벌", "논", "하천"]
    assert all(m.get("glyph") for m in by["기상 상태"]["marks"])
    # 글자 네모는 PDF 를 채울 때 지워지지 않는다(고르지 않은 □ 도 그대로 보임)
    from core.form_fill import fill_pdf
    cbox = {"field": "기상", "page": 0, "mode": "text", "order": 1, **by["기상 상태"]["region"],
            "form": {"type": "choice", "marks": by["기상 상태"]["marks"]}}
    out = tmp_path / "filled.pdf"
    fill_pdf(str(path), [cbox], [{"seq": 1, "values": {"기상": "흐림"}}], str(out), footer=False)
    t = fitz.open(str(out))[0]
    for m in by["기상 상태"]["marks"]:
        pix = t.get_pixmap(dpi=144, clip=fitz.Rect(m["x0"], m["y0"], m["x1"], m["y1"]))
        assert sum(1 for i in range(0, len(pix.samples), pix.n) if pix.samples[i] < 128) > 5, m["label"]
    box = {"field": "서식지", "mode": "text", "x0": 0, "y0": 0, "x1": 10, "y1": 10,
           "form": {"type": "choice", "label": "서식지(복수 선택)", "options": ["갯벌", "논"]}}
    assert form_auto.infer_field(box)["multiple"] is True


def test_light_enrich_keeps_human_choices_and_definition_attrs():
    boxes = [
        {"field": "조사일", "page": 0, "x0": 0, "y0": 0, "x1": 50, "y1": 20, "mode": "text", "order": 1},
        {"field": "수심", "page": 0, "x0": 0, "y0": 30, "x1": 50, "y1": 50, "mode": "number", "order": 2,
         "use_anchor": True, "anchor": {"label": "수심(cm)", "relation": "right"}},
        {"field": "비고", "page": 0, "x0": 0, "y0": 60, "x1": 50, "y1": 80, "mode": "text", "order": 3,
         "form": {"type": "text", "required": True, "multiline": False}},     # 사람이 정한 값은 그대로
        {"field": "칸", "page": 0, "x0": 0, "y0": 90, "x1": 50, "y1": 99, "mode": "text", "order": 4, "form": {"skip": True}},
        {"field": "방법", "page": 0, "x0": 0, "y0": 100, "x1": 50, "y1": 120, "mode": "text", "order": 5,
         "form": {"type": "choice", "options": ["도보", " 차량 ", "도보", ""], "marks": [{"label": "도보"}]}},
        {"field": "방법_기타", "page": 0, "x0": 0, "y0": 130, "x1": 50, "y1": 140, "mode": "text", "order": 6,
         "form": {"show_if": {"field": "방법", "value": "기타"}}},
        {"field": "목록", "page": 0, "x0": 0, "y0": 150, "x1": 50, "y1": 200, "mode": "table", "order": 7,
         "columns": ["종", "개체수"]},
    ]
    out = form_auto.enrich_light(boxes)
    assert out[0]["form"]["type"] == "date" and out[0]["form"]["required"] is True
    # 사람이 만든 템플릿: 라벨로 필수가 아니면 '첫 항목 필수'를 덧붙이지 않고, P1_ 접두어는 체크 묶음 이름이 아니다
    plain = form_auto.enrich_light([dict(boxes[2], form={}), {"field": "P1_현장", "mode": "check", "order": 9},
                                    {"field": "P1_성장단계_알", "mode": "check", "order": 10}])
    assert plain[0]["form"]["required"] is False
    assert "group" not in plain[1]["form"] and plain[2]["form"]["group"] == "성장단계"
    assert out[1]["form"]["unit"] == "cm" and "form" not in boxes[0]            # 원본은 그대로(복사본)
    assert out[2]["form"]["multiline"] is False
    d = forms.build_definition("t", out)
    by = {f["key"]: f for f in d["fields"]}
    assert "칸" not in by                                                       # skip
    assert by["조사일"]["type"] == "date" and by["조사일"]["required"] is True
    assert by["수심"]["type"] == "number" and by["수심"]["unit"] == "cm" and by["수심"]["label"] == "수심(cm)"
    assert by["방법"]["type"] == "choice" and by["방법"]["options"] == ["도보", "차량"] and "marks" not in by["방법"]
    assert by["방법_기타"]["show_if"] == {"field": "방법", "value": "기타"}
    assert by["목록"]["col_types"] == {"개체수": "number"}
    # 기준 항목이 빠지면 조건도 뺀다
    d2 = forms.build_definition("t", [b for b in out if b["field"] != "방법"])
    assert "show_if" not in {f["key"]: f for f in d2["fields"]}["방법_기타"]


def test_auto_analyze_publish_submit_export(cloud, blank):  # noqa: F811
    c = TestClient(app_main.app)
    with open(blank, "rb") as fh:
        r = c.post("/api/forms/auto/analyze", files={"file": ("야생조류_빈양식.pdf", fh, "application/pdf")})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["title"] == "야생조류 현장 조사표" and a["name"] == "야생조류 현장 조사표 · 디지털 입력" and a["choices"] == 1
    assert app_main._TEMPLATES.get(a["name"]) is None                       # 분석만으로는 저장하지 않는다
    boxes = a["boxes"]
    # 검토 화면에서 고친 것처럼: 확인자 필수, 특이사항 빼기
    for b in boxes:
        lab = form_auto.box_label(b)
        if lab == "확인자":
            b["form"]["required"] = True
        if lab == "특이사항":
            b["form"]["skip"] = True
    r = c.post("/api/forms/auto/publish", json={"doc_id": a["doc_id"], "name": a["name"], "boxes": boxes,
                                                "title": "가온천 봄 조사", "gps": False})
    assert r.status_code == 200, r.text
    form, tpl = r.json()["form"], r.json()["template"]
    assert tpl == a["name"] and app_main._TEMPLATES.get(tpl) and app_main._tpl_pdf_path(tpl).exists()
    d = _Cloud.forms[form["id"]]["definition"]
    by = {f["label"]: f for f in d["fields"]}
    assert by["조사 방법"]["type"] == "choice" and by["조사 방법"]["options"] == ["도보", "차량", "선박", "기타"]
    assert by["조사일자"]["type"] == "date" and by["조사일자"]["required"] is True
    assert by["확인자"]["required"] is True and "특이사항" not in by
    assert by["야생조류 현장 조사표"]["type"] == "title"
    assert by["관찰 기록"]["col_types"] == {"개체수": "number"}
    assert d["title"] == "가온천 봄 조사"
    assert app_main._TEMPLATES.get(tpl)["origin"] == "auto"                 # 일괄 처리에서는 사람이 만든 템플릿보다 뒤로
    # 같은 조사표로 다시 누르면(공개 실패 후 재시도) 템플릿을 늘리지 않고, 다른 조사표가 같은 이름이면 덮지 않는다
    r2 = c.post("/api/forms/auto/publish", json={"doc_id": a["doc_id"], "name": a["name"], "boxes": boxes})
    assert r2.json()["template"] == a["name"]
    with open(blank, "rb") as fh:
        a2 = c.post("/api/forms/auto/analyze", files={"file": ("다시.pdf", fh, "application/pdf")}).json()
    assert a2["name"] == a["name"] + " (2)"
    bad_form = [dict(b, form="이상한 값") for b in a2["boxes"]]                # form 이 사전이 아니어도 500 이 아니다
    assert c.post("/api/forms/auto/publish", json={"doc_id": a2["doc_id"], "boxes": bad_form}).status_code == 200

    # 휴대전화 기록 → 가져오기 → 엑셀 · PDF(고른 선택지 네모에 √)
    key = {f["label"]: f["key"] for f in d["fields"]}
    e = {"id": "autoentry000001", "created": "2026-10-06T01:00:00Z",
         "values": {key["조사지역"]: "가온천", key["조사일자"]: "2026-10-06", key["조사자"]: "홍길동",
                    key["날씨"]: "흐림", key["조사 방법"]: "차량", key["확인자"]: "김영희",
                    key["관찰 기록"]: [{"종명": "왜가리", "개체수": 3, "행동": "휴식", "비고": ""}]},
         "photos": {}, "meta": {}}
    assert _phone_submit(cloud["origin"], form["id"], form["write_key"], e)[0] == 201
    assert c.post(f"/api/forms/{form['id']}/sync").json()["new"] == 1
    assert c.get(f"/api/forms/{form['id']}/excel").status_code == 200
    r = c.get(f"/api/forms/{form['id']}/pdf")
    assert r.status_code == 200, r.text
    import fitz
    pg = fitz.open(stream=r.content, filetype="pdf")[0]
    assert "marks" not in by["조사 방법"]                                     # 네모 자리는 웹에 안 올리고 이 PC 에만
    choice_box = next(b for b in app_main._TEMPLATES.get(tpl)["boxes"] if form_auto.box_label(b) == "조사 방법")
    marks = {m["label"]: m for m in choice_box["form"]["marks"]}

    def dark(m):
        pix = pg.get_pixmap(dpi=144, clip=fitz.Rect(m["x0"] + 1.5, m["y0"] + 1.5, m["x1"] - 1.5, m["y1"] - 1.5))
        return sum(1 for i in range(0, len(pix.samples), pix.n) if pix.samples[i] < 128)
    assert dark(marks["차량"]) > 5 and dark(marks["도보"]) == 0 and dark(marks["선박"]) == 0
    text = pg.get_text()
    for s in ("가온천", "2026-10-06", "홍길동", "흐림", "왜가리"):
        assert s in text, s


def _png_dark(png: bytes, rect_pt, page_w: float, inset: float = 3.0) -> int:
    """쪽 그림(PNG)에서 PDF 좌표 사각형 안쪽의 어두운 픽셀 수."""
    import io as _io
    from PIL import Image
    im = Image.open(_io.BytesIO(png)).convert("L")
    z = im.width / page_w
    x0, y0, x1, y1 = rect_pt
    crop = im.crop((round((x0 + inset) * z), round((y0 + inset) * z), round((x1 - inset) * z), round((y1 - inset) * z)))
    return sum(1 for p in crop.getdata() if p < 128)


def test_view_page_image_and_cell_positions(blank, auto):
    """조사표 보며 입력 — 쪽 그림(가벼운 PNG) + 칸 자리(쪽 비율), 표 칸 격자, 고르기 네모 자리."""
    from PIL import Image
    import io as _io
    from core.form_view import build_view
    boxes = form_auto.enrich_light(forms.dedup_boxes(auto["boxes"]))
    d = forms.build_definition("t", boxes)
    view, images = build_view(str(blank), boxes, d)
    assert view["pages"] == [{"page": 0, "w": 595.0, "h": 842.0}]
    (pno, png, mime), = images
    im = Image.open(_io.BytesIO(png))
    assert pno == 0 and mime == "image/png" and im.width == 1240 and len(png) < 60 * 1024   # 휴대전화 데이터 절약
    keys = {f["key"] for f in d["fields"] if f["type"] != "title"}
    assert set(view["items"]) == keys                                       # 입력 항목마다 칸 자리
    r = view["items"]["조사지역"]["r"]
    assert abs(r[0] - 140 / 595) < 0.01 and abs(r[1] - 100 / 842) < 0.01 and abs(r[2] - 330 / 595) < 0.01
    cells = view["items"]["관찰 기록"]["cells"]
    assert len(cells["rows"]) == 5 and len(cells["cols"]) == 4             # 종이의 빈 줄 5개 × 열 4개
    assert cells["rows"][0][0] > view["items"]["관찰 기록"]["r"][1]          # 머리글 줄 아래부터
    marks = view["items"]["조사 방법"]["marks"]
    assert [m["label"] for m in marks] == ["도보", "차량", "선박", "기타"] and marks[-1].get("circle")


def test_view_check_square_position(tmp_path):
    """라벨과 네모가 한 박스인 체크('도보 □') — 휴대전화가 √ 를 네모 자리에 그리도록 네모 위치를 준다."""
    import importlib.util as _u
    from core.form_view import build_view
    spec = _u.spec_from_file_location("make_examples", ROOT / "tools" / "make_examples.py")
    mod = _u.module_from_spec(spec)
    spec.loader.exec_module(mod)
    pdf = tmp_path / "빈양식.pdf"
    boxes = mod.blank_form(pdf)                     # 설명서 예제 템플릿: 도보·차량·선박 = 체크 박스
    d = forms.build_definition("t", forms.dedup_boxes(boxes))
    view, _ = build_view(str(pdf), forms.dedup_boxes(boxes), d)
    it = view["items"]["도보"]
    sq, r = it["sq"], it["r"]
    assert r[0] <= sq[0] < sq[2] <= r[2] and r[1] <= sq[1] < sq[3] <= r[3]
    assert sq[0] > (r[0] + r[2]) / 2                   # '도보 □' — 네모는 오른쪽


def test_view_skips_rotated_or_huge_pages(tmp_path, monkeypatch):
    """돌려 놓은 쪽(칸 자리가 어긋남)·줄여도 너무 큰 쪽 그림 → 조사표 화면 없이 목록 입력."""
    import fitz
    from core import form_view
    from tests.test_forms import _make_template_pdf
    pdf = tmp_path / "양식.pdf"
    _make_template_pdf(pdf)
    d = forms.build_definition("시험양식", BOXES)
    assert form_view.build_view(str(pdf), BOXES, d)[0] is not None
    rot = tmp_path / "돌림.pdf"
    doc = fitz.open(str(pdf)); doc[0].set_rotation(90); doc.save(str(rot)); doc.close()
    assert form_view.build_view(str(rot), BOXES, d) == (None, [])
    monkeypatch.setattr(form_view, "MAX_BYTES", 100)
    assert form_view.build_view(str(pdf), BOXES, d) == (None, [])


def test_view_blanks_printed_example_values(tmp_path):
    """작성 예시 양식 — 입력 칸 안에 인쇄된 예시 값·√ 는 그림에서 지우고, 라벨은 그대로."""
    from core.form_view import build_view
    from tests.test_forms import _make_template_pdf
    pdf = tmp_path / "예시.pdf"
    _make_template_pdf(pdf)                       # '조사 지역' 칸에 '예시값', 체크 칸에 '√' 가 인쇄된 양식
    d = forms.build_definition("시험양식", BOXES)
    view, images = build_view(str(pdf), BOXES, d)
    png = images[0][1]
    assert _png_dark(png, (150, 100, 400, 122), 595) == 0                 # 예시값 지워짐
    assert _png_dark(png, (300, 130, 322, 152), 595) == 0                 # 예시 √ 지워짐
    assert _png_dark(png, (58, 104, 140, 120), 595, inset=0) > 20          # 라벨 '조사 지역' 은 남음
    assert view["items"]["관찰표"]["cells"]["rows"] and len(view["items"]["관찰표"]["cells"]["cols"]) == 3


def test_publish_uploads_page_images(cloud):  # noqa: F811
    c = TestClient(app_main.app)
    r = c.post("/api/forms/publish", json={"template": "시험양식"})
    assert r.status_code == 200, r.text
    form = r.json()["form"]
    remote = _Cloud.forms[form["id"]]
    assert "view" in remote["definition"] and form["view_pages"] == 1
    assert remote["pages"][0][0] == "image/png" and remote["pages"][0][1][:8] == b"\x89PNG\r\n\x1a\n"
    # 양식 PDF 가 없는 템플릿 — 그림 없이 목록 입력
    app_main._TEMPLATES.save("PDF없음2", BOXES_NO_PDF)
    r = c.post("/api/forms/publish", json={"template": "PDF없음2"})
    assert "view" not in _Cloud.forms[r.json()["form"]["id"]]["definition"]
    # 예전 웹(쪽 그림을 모름, 404) — 양식은 만들어지고 휴대전화는 목록 입력
    _Cloud.put_status = 404
    try:
        r = c.post("/api/forms/publish", json={"template": "시험양식"})
        assert r.status_code == 200 and r.json()["form"]["view_pages"] == 0
        # 그림을 올리다 끊김(500) — 반쪽 양식을 지우고 알린다
        _Cloud.put_status = 500
        before = set(_Cloud.forms)
        r = c.post("/api/forms/publish", json={"template": "시험양식"})
        assert r.status_code >= 400 and "그림" in r.json()["error"]
        assert set(_Cloud.forms) == before                                  # 웹에 남은 양식 없음
    finally:
        _Cloud.put_status = None


def test_auto_analyze_rejects_non_forms(cloud, tmp_path):  # noqa: F811
    c = TestClient(app_main.app)
    r = c.post("/api/forms/auto/analyze", files={"file": ("메모.txt", b"hello", "text/plain")})
    assert r.status_code == 400
    import fitz
    p = tmp_path / "빈쪽.pdf"
    d = fitz.open()
    d.new_page()
    d.save(str(p))
    d.close()
    with open(p, "rb") as fh:
        r = c.post("/api/forms/auto/analyze", files={"file": ("빈쪽.pdf", fh, "application/pdf")})
    assert r.status_code in (400, 422) and r.json()["error"]
    assert c.post("/api/forms/auto/publish", json={"doc_id": "없음", "boxes": []}).status_code == 404
