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


def test_sheet_layout_matches_paper_grid(blank, auto):
    """양식 모양 — 종이 칸 배치(라벨 칸·입력 칸·표 줄 수·열 너비·칸 밖 글 줄)를 격자로."""
    from core.form_layout import build_layout
    boxes = form_auto.enrich_light(forms.dedup_boxes(auto["boxes"]))
    d = forms.build_definition("t", boxes)
    lay = build_layout(str(blank), boxes, d)
    assert len(lay) == 1
    L = lay[0]
    assert abs(sum(L["cols"]) - 100) < 0.5 and len(L["rows"]) >= 10
    items = L["items"]
    lab = {i["text"]: i for i in items if i["t"] == "l"}
    fld = {i["k"]: i for i in items if i["t"] == "f"}
    for name in ("조사지역", "조사일자", "조사자", "날씨", "조사 방법", "특이사항", "확인자"):
        assert name in lab, name
        assert lab[name].get("bg", "").startswith("#")                    # 라벨 칸 배경색 그대로
    # 라벨 칸 바로 오른쪽이 입력 칸(같은 행, 열이 이어짐)
    assert fld["조사지역"]["r"] == lab["조사지역"]["r"] and fld["조사지역"]["c"][0] == lab["조사지역"]["c"][1]
    assert fld["조사 방법"]["c"][1] == fld["조사 방법_기타"]["c"][0]           # 선택지 칸 옆에 '기타' 적는 칸
    assert fld["관찰 기록"]["rows"] == 5 and len(fld["관찰 기록"]["colw"]) == 4
    assert fld["제목"]["c"] == [0, len(L["cols"])]                          # 제목은 표 폭 전체
    texts = [i["text"] for i in items if i["t"] == "x"]
    assert "관찰 기록" in texts and "현장 사진" in texts
    assert set(fld) == {f["key"] for f in d["fields"]}                     # 모든 항목이 칸에 놓임
    # 고르기 목록이 종이 네모(marks)에서 왔으면 휴대전화에서도 '도보 □' 모양
    assert next(f for f in d["fields"] if f["key"] == "조사 방법")["inline"] is True


def test_publish_attaches_layout_only_with_pdf(cloud):  # noqa: F811
    d = _Cloud.forms
    c = TestClient(app_main.app)
    r = c.post("/api/forms/publish", json={"template": "시험양식"})
    assert "layout" in d[r.json()["form"]["id"]]["definition"]
    app_main._TEMPLATES.save("PDF없음2", BOXES_NO_PDF)
    r = c.post("/api/forms/publish", json={"template": "PDF없음2"})
    assert "layout" not in d[r.json()["form"]["id"]]["definition"]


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
