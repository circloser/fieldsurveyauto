"""PDF 픽셀박스 파이프라인 검증 — 자동제안 + 박스/앵커 추출."""
import pytest

from core.pdf_pipeline import apply_pixel_template, field_order, suggest_pixel_boxes
from core.pdf_reader import read_pdf


@pytest.fixture(scope="module")
def doc(request):
    fx = request.path.parent / "fixtures" / "sample.pdf"
    if not fx.exists():
        pytest.skip("PDF 샘플 없음")
    return read_pdf(str(fx))


def test_cell_detection(request):
    fx = request.path.parent / "fixtures" / "sample.pdf"
    if not fx.exists():
        pytest.skip("PDF 샘플 없음")
    from core.pdf_reader import detect_cells
    cells = detect_cells(str(fx), 0)
    assert len(cells) > 50  # 표 칸이 많이 잡혀야 한다
    assert any("하천명" in c.text for c in cells)


def test_cell_based_suggest_accurate(request, doc):
    fx = request.path.parent / "fixtures" / "sample.pdf"
    if not fx.exists():
        pytest.skip("PDF 샘플 없음")
    from core.pdf_pipeline import suggest_from_cells
    boxes = suggest_from_cells(str(fx), 0)
    assert boxes
    vals = apply_pixel_template(doc.pages, boxes)
    # 칸 기반은 핵심 필드가 정확해야 한다(단어 방식보다 우수)
    assert vals.get("하천명") == "해남천"
    assert vals.get("관리 기관") == "전남 해남군"
    assert vals.get("보 길이") == "30"
    assert vals.get("바닥보호공 길이") == "2.25"  # hwpx 방식이 실패했던 칸


def test_page_auto_matching(request):
    """9장 템플릿을 순서 섞인 3장 부분문서에 적용 → 내용으로 올바른 페이지 매칭."""
    import fitz

    fx = request.path.parent / "fixtures" / "sample.pdf"
    if not fx.exists():
        pytest.skip("PDF 샘플 없음")
    from core.pdf_pipeline import match_pages, suggest_cells_maximal
    from core.pdf_reader import read_pdf

    full = read_pdf(str(fx), ocr_scanned=False)
    tmpl = []
    for p in full.pages:
        tmpl += suggest_cells_maximal(str(fx), p.page_no)

    # 원본 3,2,4 페이지를 섞어 3장 부분문서 생성
    sub_path = fx.parent / "_test_subset.pdf"
    src = fitz.open(str(fx))
    sub = fitz.open()
    for pno in [3, 2, 4]:
        sub.insert_pdf(src, from_page=pno, to_page=pno)
    sub.save(str(sub_path))
    sub.close()
    src.close()
    try:
        sd = read_pdf(str(sub_path), ocr_scanned=False)
        pm = match_pages(tmpl, sd.pages)
        # 섞인 순서대로 올바르게 매칭되어야 한다
        assert pm.get(3) == 0
        assert pm.get(2) == 1
        assert pm.get(4) == 2
        # 3개 페이지만 매칭(입력에 3장뿐)
        assert len(pm) == 3
    finally:
        sub_path.unlink(missing_ok=True)


def _draw_form(path, rows, y_top, title=None):
    """간단 조사표 합성 — 라벨|값 2열 표를 y_top부터 그린다(칸 테두리 + 텍스트).

    title 을 주면 상단에 큰 글씨(18pt) 제목을 넣는다(detect_title 검증용).
    """
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=400, height=500)
    font = fitz.Font("cjk")   # 한글 지원 내장 폰트
    tw = fitz.TextWriter(page.rect)
    if title:
        tw.append((60, 34), title, font=font, fontsize=18)
    x0, x1, x2, rh = 40, 160, 360, 28
    for i, (label, value) in enumerate(rows):
        y = y_top + i * rh
        page.draw_rect(fitz.Rect(x0, y, x1, y + rh), color=(0, 0, 0), width=0.8)
        page.draw_rect(fitz.Rect(x1, y, x2, y + rh), color=(0, 0, 0), width=0.8)
        tw.append((x0 + 6, y + 18), label, font=font, fontsize=10)
        if value:
            tw.append((x1 + 6, y + 18), value, font=font, fontsize=10)
    tw.write_text(page)
    doc.save(str(path))
    doc.close()


def test_organic_extraction_survives_row_insert(tmp_path):
    """조사표에 줄이 추가되고 위치가 밀려도 라벨 칸 기준(유기적)으로 값이 정확."""
    from core.pdf_pipeline import suggest_from_cells

    base = tmp_path / "form_base.pdf"
    _draw_form(base, [("하천명", "해남천"), ("관리기관", "전남 해남군"), ("보길이", "30")],
               y_top=60)
    boxes = suggest_from_cells(str(base), 0)   # 원본 위치로 만든 템플릿
    assert {b["field"] for b in boxes} >= {"하천명", "관리기관", "보길이"}

    # 변형본: 맨 위에 새 행 추가 + 전체 2행(56pt) 아래로 밀림 — 값도 다르게
    drift = tmp_path / "form_drift.pdf"
    _draw_form(drift, [("조사구분", "정기"), ("비고", "줄추가"),
                       ("하천명", "가곡천"), ("관리기관", "강원 삼척시"), ("보길이", "25")],
               y_top=116)
    dd = read_pdf(str(drift), ocr_scanned=False)

    organic = apply_pixel_template(dd.pages, boxes, pdf_path=str(drift))
    assert organic.get("하천명") == "가곡천"        # 밀려도 라벨 따라 정확
    assert organic.get("관리기관") == "강원 삼척시"
    assert organic.get("보길이") == "25"

    # 대조: 좌표만 쓰면(기존 방식) 밀린 만큼 어긋난다 → 유기적 방식의 필요성 입증
    naive = apply_pixel_template(dd.pages, boxes)
    assert naive.get("하천명") != "가곡천"


def test_offset_correction_for_unanchored_boxes(tmp_path):
    """라벨(앵커) 없는 박스도 — 라벨 성공 박스들의 이동량으로 좌표를 보정해 정확."""
    from core.pdf_pipeline import suggest_from_cells

    rows = [("하천명", "해남천"), ("관리기관", "전남청"), ("조사일", "6월 17일"),
            ("지점명", "1지점"), ("보길이", "30")]
    base = tmp_path / "f_base.pdf"
    _draw_form(base, rows, y_top=60)
    boxes = suggest_from_cells(str(base), 0)
    # '보길이' 박스의 앵커를 제거 → 순수 좌표 박스로 만든다(사용자가 직접 그린 박스 상황)
    for b in boxes:
        if b["field"] == "보길이":
            b["anchor"] = None
    # 전체가 56pt 밀린 변형본(값도 변경)
    drift = tmp_path / "f_drift.pdf"
    _draw_form(drift, [("메모", "줄추가"), ("비고", "줄추가2")] + [
        ("하천명", "가곡천"), ("관리기관", "강원청"), ("조사일", "7월 1일"),
        ("지점명", "2지점"), ("보길이", "25")], y_top=60)
    dd = read_pdf(str(drift), ocr_scanned=False)
    vals = apply_pixel_template(dd.pages, boxes, pdf_path=str(drift))
    assert vals.get("하천명") == "가곡천"      # 앵커 경로
    assert vals.get("보길이") == "25"          # 앵커 없음 → 오프셋 보정으로 정확


def test_title_mode_uses_page_big_text(tmp_path):
    """제목 모드 박스는 좌표가 어긋나도 페이지의 큰 글씨(제목)를 읽는다."""
    f = tmp_path / "titled.pdf"
    _draw_form(f, [("하천명", "해남천"), ("규모", "30"), ("상태", "양호")],
               y_top=90, title="구조물 정밀 조사표")
    dd = read_pdf(str(f), ocr_scanned=False)
    # 일부러 엉뚱한 좌표의 제목 박스(다른 양식에서 온 템플릿 상황)
    box = {"order": 1, "field": "제목", "page": 0, "mode": "title",
           "x0": 300, "y0": 400, "x1": 380, "y1": 420}
    vals = apply_pixel_template(dd.pages, [box], pdf_path=str(f))
    assert "정밀" in vals["제목"] and "조사표" in vals["제목"]


def test_detect_title(request):
    """상단 큰 글씨(제목)를 위계 다른 항목으로 감지."""
    fx = request.path.parent / "fixtures" / "sample.pdf"
    if not fx.exists():
        pytest.skip("PDF 샘플 없음")
    from core.pdf_pipeline import detect_title
    t0 = detect_title(str(fx), 0)
    assert t0 and "조사표" in t0["text"]        # 실제 서식 제목
    assert t0["y0"] < 200                        # 페이지 상단
    t2 = detect_title(str(fx), 2)
    assert t2 and t2["text"] != t0["text"]       # 서식이 다르면 제목도 다름


def test_group_by_title_sheets(tmp_path):
    """제목별 분류 — 같은 제목(양식) 행끼리 그 이름의 시트로 묶인다."""
    from openpyxl import load_workbook
    from core.template.writer import write_template_excel
    rows = [
        {"_파일명": "a.pdf", "제목": "인공구조물 조사표", "하천명": "해남천"},
        {"_파일명": "b.pdf", "제목": "어도 조사표", "하천명": "가곡천"},
        {"_파일명": "c.pdf", "제목": "인공구조물 조사표", "하천명": "삼척천"},
        {"_파일명": "d.pdf", "제목": "", "하천명": "무제천"},
    ]
    out = tmp_path / "grouped.xlsx"
    write_template_excel(rows, ["제목", "하천명"], str(out), group_field="제목")
    wb = load_workbook(out)
    assert wb.sheetnames[0] == "추출결과"                    # 전체 요약 유지
    assert "인공구조물 조사표" in wb.sheetnames
    assert "어도 조사표" in wb.sheetnames
    assert "(제목없음)" in wb.sheetnames                     # 빈 제목 폴백
    g = wb["인공구조물 조사표"]
    names = [g.cell(row=r, column=1).value for r in (2, 3)]
    assert names == ["a.pdf", "c.pdf"]                       # 같은 양식 2행 묶임


def test_multi_bundle_one_row_each(request):
    """한 파일에 같은 조사표가 2묶음(9쪽×2=18쪽) → 묶음마다 페이지 매핑 1개씩."""
    import fitz

    fx = request.path.parent / "fixtures" / "sample.pdf"
    if not fx.exists():
        pytest.skip("PDF 샘플 없음")
    from core.pdf_pipeline import match_bundles, suggest_cells_maximal

    full = read_pdf(str(fx), ocr_scanned=False)
    tmpl = []
    for p in full.pages:
        tmpl += suggest_cells_maximal(str(fx), p.page_no)

    dbl_path = fx.parent / "_test_double.pdf"
    src = fitz.open(str(fx))
    dbl = fitz.open()
    dbl.insert_pdf(src)
    dbl.insert_pdf(src)   # 같은 조사표 2묶음
    dbl.save(str(dbl_path))
    dbl.close(); src.close()
    try:
        dd = read_pdf(str(dbl_path), ocr_scanned=False)
        bundles = match_bundles(tmpl, dd.pages)
        assert len(bundles) == 2                       # 묶음 2개 = 행 2개
        n = len(full.pages)
        for tp, ip in bundles[0].items():
            assert ip == tp                            # 1묶음: 앞 9쪽
        for tp, ip in bundles[1].items():
            assert ip == tp + n                        # 2묶음: 뒤 9쪽
        # 단일 파일이면 묶음 1개(기존 동작 유지)
        assert len(match_bundles(tmpl, full.pages)) == 1
    finally:
        dbl_path.unlink(missing_ok=True)


def test_maximal_covers_all_cells(request, doc):
    fx = request.path.parent / "fixtures" / "sample.pdf"
    if not fx.exists():
        pytest.skip("PDF 샘플 없음")
    from core.pdf_pipeline import suggest_cells_maximal
    boxes = suggest_cells_maximal(str(fx), 0)
    # 최대 생성: 칸 대부분 커버(소수 제안보다 훨씬 많음). 짝지은 라벨 칸·열 머리글 칸(보 길이 | 보 마루폭 …,
    # 균열 → 없음 / 누수) 자체는 박스를 만들지 않아(값 칸에 라벨 이름 — 작성 예시 양식에서 예시 값·머리글이
    # 이름이 되던 문제) 예전 80여 개보다 적다
    assert len(boxes) > 50
    # 위치 중복 없음
    keys = [(round(b["x0"]), round(b["y0"])) for b in boxes]
    assert len(keys) == len(set(keys))
    # 값 칸이 라벨 이름으로 잡힘 (중복 이름 있으므로 박스 단위로 확인)
    got = []
    for b in boxes:
        got.append(apply_pixel_template(doc.pages, [b]).get(b["field"], ""))
    assert "전남 해남군" in got and "해남천" in got


def test_suggest_is_conservative(doc):
    """보수적 제안: 명백한 데이터(숫자·좌표·체크) 값에만, 오검출 최소화."""
    boxes = suggest_pixel_boxes(doc.pages[0])
    # 과다 제안이 아니어야 한다(예전 100+ → 소수)
    assert len(boxes) <= 20
    vals = apply_pixel_template(doc.pages, boxes)
    # 제안된 값에는 숫자/기호가 포함(데이터성)
    joined = " ".join(v for v in vals.values() if v)
    assert any(ch.isdigit() for ch in joined)


def test_pixel_box_text_mode(doc):
    p = doc.pages[0]
    # 하천명 값 영역을 감싸는 좌표 박스(앵커 없이 좌표만)
    from core.pdf_reader import find_label_word
    lw = find_label_word(p, "해남천")
    box = {"order": 1, "field": "하천명", "page": 0, "mode": "text",
           "x0": lw.x0 - 3, "y0": lw.y0 - 3, "x1": lw.x1 + 3, "y1": lw.y1 + 3}
    assert apply_pixel_template(doc.pages, [box])["하천명"] == "해남천"


def test_bold_and_field_order(doc):
    boxes = [
        {"order": 2, "field": "기상", "page": 0, "mode": "bold",
         "anchor": {"label": "기상상태", "relation": "right"}, "use_anchor": True,
         "x0": 0, "y0": 0, "x1": 1, "y1": 1},
        {"order": 1, "field": "하천", "page": 0, "mode": "text",
         "anchor": {"label": "하천명", "relation": "right"}, "use_anchor": True,
         "x0": 0, "y0": 0, "x1": 1, "y1": 1},
    ]
    assert field_order(boxes) == ["하천", "기상"]
    vals = apply_pixel_template(doc.pages, boxes)
    assert vals["기상"] == "흐림"  # 굵게만
    assert vals["하천"] == "해남천"


def test_detect_title_keeps_trailing_number(tmp_path):
    """제목 끝 숫자가 별도 span(작은 크기·다른 폰트)이어도 잘리지 않는다.

    한글 서식 PDF에서 '조사표 1'의 '1'이 라틴 폰트의 별도 span으로,
    본문 대비 1.25배 기준에 못 미치는 크기로 렌더되는 실제 사례를 재현.
    """
    import fitz
    from core.pdf_pipeline import detect_title

    path = tmp_path / "titled_num.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=500)
    font = fitz.Font("cjk")
    tw = fitz.TextWriter(page.rect)
    tw.append((60, 34), "습지 조사표", font=font, fontsize=18)
    tw.append((162, 34), "2", font=font, fontsize=12)      # 꼬리 숫자 — 별도·작게
    tw.append((330, 34), "7", font=font, fontsize=12)      # 멀리 떨어진 쪽번호(흡수 금지)
    for i, txt in enumerate(["하천명 해남천", "관리기관 전남", "보길이 30"]):
        tw.append((40, 80 + i * 24), txt, font=font, fontsize=10)
    tw.write_text(page)
    doc.save(str(path))
    doc.close()

    t = detect_title(str(path), 0)
    assert t is not None
    assert t["text"] == "습지 조사표 2"   # 꼬리 숫자 포함, 먼 쪽번호는 제외


def _plain_box(x0, y0, x1, y1):
    """앵커 없는 좌표 박스 — 좌표 폴백(칸 스냅) 경로를 직접 검증하기 위한 헬퍼."""
    return {"field": "값", "page": 0, "x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "mode": "text", "anchor": None, "use_anchor": False, "order": 1}


def test_box_bleed_clipped_to_cell(tmp_path):
    """박스가 옆 칸까지 삐져나가도 — 칸 경계 스냅으로 남의 글자가 혼입되지 않는다."""
    import fitz

    # 라벨을 칸의 '오른쪽 끝'에 붙여 그린 폼 — 경계 근처 글자가 혼입되기 쉬운 배치
    p = tmp_path / "form.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=500)
    font = fitz.Font("cjk")
    tw = fitz.TextWriter(page.rect)
    y, x0, x1, x2 = 60, 40, 160, 360
    page.draw_rect(fitz.Rect(x0, y, x1, y + 28), color=(0, 0, 0), width=0.8)
    page.draw_rect(fitz.Rect(x1, y, x2, y + 28), color=(0, 0, 0), width=0.8)
    tw.append((x1 - 36, y + 18), "하천명", font=font, fontsize=10)  # 경계에 붙은 라벨
    tw.append((x1 + 6, y + 18), "가곡천", font=font, fontsize=10)
    tw.write_text(page)
    doc.save(str(p))
    doc.close()
    d = read_pdf(str(p), ocr_scanned=False)

    # 값 칸 박스가 왼쪽 라벨 칸으로 50pt 삐져나간 상황(라벨 글자 중심이 박스 안)
    box = _plain_box(110, 60, 358, 88)
    row = apply_pixel_template(d.pages, [box], pdf_path=str(p))
    assert row["값"] == "가곡천"          # '하천명'이 섞이지 않는다

    # 대조: 칸 정보 없이(좌표 그대로) 읽으면 라벨이 혼입된다 — 스냅의 효과 입증
    naive = apply_pixel_template(d.pages, [box])
    assert "하천명" in naive["값"]


def test_multicell_box_not_clipped(tmp_path):
    """여러 칸을 일부러 통째로 덮은 넓은 박스는 자르지 않는다(의도 보존)."""
    p = tmp_path / "form2.pdf"
    _draw_form(p, [("하천명", "가곡천")], y_top=60)
    d = read_pdf(str(p), ocr_scanned=False)

    box = _plain_box(40, 60, 360, 88)     # 라벨+값 두 칸 전부 덮음
    row = apply_pixel_template(d.pages, [box], pdf_path=str(p))
    assert "하천명" in row["값"] and "가곡천" in row["값"]


def _draw_grid_form(path):
    """위 라벨·왼쪽 라벨이 모두 있는 격자 폼 — '항목명 전환' 검증용.

    (160,32)-(360,60) 하천명(위)  /  (40,60)-(160,88) 관리기관(왼쪽)
    (160,60)-(360,88) 값 칸 '전남'
    """
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=400, height=500)
    font = fitz.Font("cjk")
    tw = fitz.TextWriter(page.rect)
    for r in [(160, 32, 360, 60), (40, 60, 160, 88), (160, 60, 360, 88)]:
        page.draw_rect(fitz.Rect(*r), color=(0, 0, 0), width=0.8)
    tw.append((166, 52), "하천명", font=font, fontsize=10)
    tw.append((46, 80), "관리기관", font=font, fontsize=10)
    tw.append((166, 80), "전남", font=font, fontsize=10)
    tw.write_text(page)
    doc.save(str(path))
    doc.close()


def test_neighbor_labels(tmp_path):
    """값 칸의 왼쪽·위쪽 이웃 라벨 텍스트를 찾는다 — '항목명 전환' 후보."""
    from core.pdf_pipeline import neighbor_labels

    p = tmp_path / "grid.pdf"
    _draw_grid_form(p)
    out = neighbor_labels(str(p), 0, {"x0": 162, "y0": 62, "x1": 358, "y1": 86})
    assert out["left"] == "관리기관"
    assert out["top"] == "하천명"


def test_neighbor_labels_endpoint(tmp_path):
    """/api/pdf/neighbor_labels — 문서 업로드 후 박스 좌표로 후보를 돌려준다."""
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    p = tmp_path / "grid.pdf"
    _draw_grid_form(p)
    with p.open("rb") as f:
        r = client.post("/api/pdf/load",
                        files={"file": ("grid.pdf", f, "application/pdf")})
    assert r.status_code == 200
    doc_id = r.json()["doc_id"]

    g = client.post("/api/pdf/neighbor_labels",
                    json={"doc_id": doc_id, "page": 0,
                          "x0": 162, "y0": 62, "x1": 358, "y1": 86})
    assert g.status_code == 200
    d = g.json()
    assert d["left"] == "관리기관" and d["top"] == "하천명"


def test_number_mode_extracts_numeric_only(tmp_path):
    """'숫자' 모드 — 단위·잡글자를 걷어내고 숫자만 뽑는다."""
    p = tmp_path / "num.pdf"
    _draw_form(p, [("보길이", "약 25.5 m"), ("개수", "1,250개")], y_top=60)
    d = read_pdf(str(p), ocr_scanned=False)
    from core.pdf_pipeline import suggest_from_cells
    boxes = suggest_from_cells(str(p), 0)
    for b in boxes:
        b["mode"] = "number"
    row = apply_pixel_template(d.pages, boxes, pdf_path=str(p))
    assert row["보길이"] == "25.5"
    assert row["개수"] == "1250"


def test_image_mode_crops_and_embeds(tmp_path):
    """'이미지' 모드 — 박스 영역을 그림으로 잘라 엑셀 셀에 삽입한다."""
    from openpyxl import load_workbook
    from core.pdf_pipeline import IMG_PREFIX, suggest_from_cells
    from core.template.writer import write_bundle_excel

    p = tmp_path / "img.pdf"
    _draw_form(p, [("보 전경", "사진자리"), ("하천명", "가곡천")], y_top=60)
    d = read_pdf(str(p), ocr_scanned=False)
    boxes = suggest_from_cells(str(p), 0)
    for b in boxes:
        if b["field"] == "보 전경":
            b["mode"] = "image"
    row = apply_pixel_template(d.pages, boxes, pdf_path=str(p))
    assert row["보 전경"].startswith(IMG_PREFIX)
    from pathlib import Path
    assert Path(row["보 전경"][len(IMG_PREFIX):]).exists()     # PNG 생성
    assert row["하천명"] == "가곡천"                              # 다른 칸은 그대로

    out = tmp_path / "img.xlsx"
    write_bundle_excel([{"label": "양식", "fields": ["보 전경", "하천명"],
                         "rows": [{"_파일명": "img.pdf", **row}]}], str(out))
    wb = load_workbook(str(out))
    ws = wb["양식"]
    assert len(ws._images) == 1                                   # 그림 1개 삽입
    assert ws.cell(row=2, column=2).value in (None, "")           # 경로 문자열은 남지 않음
    assert ws.cell(row=2, column=3).value == "가곡천"
