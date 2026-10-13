"""PDF 통합 파이프라인 — 입력(hwpx/pdf) → PDF → 위치 읽기 → 픽셀박스 추출.

디자이너는 PDF 페이지 이미지 위에 픽셀 박스를 그린다. 박스 좌표는 PDF 포인트 단위로
저장하므로 화면 배율과 무관하게 재현된다.
"""
from __future__ import annotations

import os

from core.normalize import has_check_mark, normalize, normalize_key
from core.pdf_reader import (
    Cell,
    PdfPage,
    detect_cells,
    read_pdf,
    text_in_bbox,
    value_by_label,
    value_words,
    words_in_bbox,
)

# 라벨스러운 단어 판정(자동 제안용)
import re as _re
_LABELISH = _re.compile(r"[가-힣]")


def _looks_like_label(text: str) -> bool:
    t = text.strip()
    if not t or len(t) > 10:
        return False
    if _re.match(r"^[\d(]", t):
        return False
    if not _LABELISH.search(t):
        return False
    if any(m in t for m in ("※", "붙임", "참고", "√", "■", "□")):
        return False
    # 제목/안내성 단어는 라벨(추출 항목) 아님
    if any(k in t for k in ("조사표", "현장", "제원", "측정", "기재", "방법")):
        return False
    return True


def to_pdf(src: str, cache_dir: str) -> str:
    """입력을 PDF로 만든다. pdf는 그대로(기울어진 스캔 쪽이 있으면 곧게 편 사본), hwpx/hwp는 한글로 변환."""
    ext = os.path.splitext(src)[1].lower()
    if ext == ".pdf":
        from core.deskew import deskew_pdf
        return deskew_pdf(src, cache_dir)
    if ext in (".hwpx", ".hwp"):
        from core.convert import hwpx_to_pdf
        base = os.path.splitext(os.path.basename(src))[0]
        out = os.path.join(cache_dir, base + ".pdf")
        return hwpx_to_pdf(src, out)
    raise ValueError(f"지원하지 않는 형식: {ext}")


# ---------- 자동 박스 제안 ----------

def _wkey(w) -> tuple:
    return (round(w.x0, 1), round(w.y0, 1), w.text)


def _same_line(a, b) -> bool:
    return abs(a.cy - b.cy) < max(a.y1 - a.y0, b.y1 - b.y0) * 0.6


def _value_right(page: PdfPage, lw, gap: float = 45.0) -> list:
    row = [w for w in page.words if w.x0 >= lw.x1 - 1 and _same_line(w, lw)]
    row.sort(key=lambda w: w.x0)
    picked, prev = [], None
    for w in row:
        if prev is not None and w.x0 - prev > gap:
            break
        picked.append(w)
        prev = w.x1
    return picked


def _value_below(page: PdfPage, lw) -> list:
    cands = [w for w in page.words
             if w.y0 >= lw.y1 - 1 and abs(w.cx - lw.cx) < 40]
    cands.sort(key=lambda w: (w.cy, w.cx))
    if not cands:
        return []
    base = cands[0].cy
    if base - lw.y1 > 30:  # 너무 멀면(다른 행) 값 아님
        return []
    return [w for w in cands if abs(w.cy - base) < 6]


# 값이 '명백한 데이터'인지: 숫자·좌표·체크·날짜 기호 포함
_DATAISH = _re.compile(r"[0-9√°′″㎜%]")


def _voverlap(a: Cell, b: Cell) -> bool:
    return a.y0 < b.y1 - 1 and a.y1 > b.y0 + 1


def _hoverlap(a: Cell, b: Cell) -> bool:
    return a.x0 < b.x1 - 1 and a.x1 > b.x0 + 1


def suggest_from_cells(pdf_path: str, page_no: int) -> list[dict]:
    """표 칸(테두리) 기반 자동 제안 — 라벨 칸의 인접 값 칸에 박스를 만든다.

    칸이 명확한 사각형이라 단어 위치 방식보다 훨씬 정확. 값 칸은 소비해 라벨로
    재사용하지 않아 과다 제안을 막는다.
    """
    cells = detect_cells(pdf_path, page_no)
    if not cells:
        return []
    order_cells = sorted(range(len(cells)), key=lambda i: (round(cells[i].y0), cells[i].x0))

    def right_of(c: Cell):
        best, bx = None, 1e9
        for d in cells:
            if d is c:
                continue
            if abs(d.x0 - c.x1) < 4 and _voverlap(c, d) and d.x0 < bx:
                best, bx = d, d.x0
        return best

    def below_of(c: Cell):
        best, by = None, 1e9
        for d in cells:
            if d is c:
                continue
            if abs(d.y0 - c.y1) < 4 and _hoverlap(c, d) and d.y0 < by:
                best, by = d, d.y0
        return best

    consumed: set[int] = set()
    used_targets: set[int] = set()   # 값 칸으로 이미 박스가 생긴 칸(중복 방지)
    idx_of = {id(cells[i]): i for i in range(len(cells))}
    boxes: list[dict] = []
    order = 0
    for i in order_cells:
        if i in consumed:
            continue
        c = cells[i]
        if not c.text or not _looks_like_label(c.text):
            continue
        r, b = right_of(c), below_of(c)
        value, rel = None, None
        if r is not None and not _looks_like_label(r.text):
            value, rel = r, "right"
        elif b is not None and not _looks_like_label(b.text):
            value, rel = b, "below"
        elif r is not None:
            value, rel = r, "right"
        elif b is not None:
            value, rel = b, "below"
        if value is None:
            continue
        vi = idx_of.get(id(value))
        if vi is not None:
            if vi in used_targets:
                continue   # 같은 칸에 이미 박스가 있으면 중복 생성 안 함
            used_targets.add(vi)
            consumed.add(vi)
        order += 1
        boxes.append({
            "order": order,
            "field": c.text.strip()[:20],
            "page": page_no,
            "x0": round(value.x0, 1), "y0": round(value.y0, 1),
            "x1": round(value.x1, 1), "y1": round(value.y1, 1),
            "mode": "text",
            "anchor": {"label": c.text.strip(), "relation": rel},
            "use_anchor": False,   # 칸 사각형이 정확 → 위치(칸) 기준 기본, 앵커는 선택
            "suggested": True,
            "from_cell": True,
        })
    # 문서 위치 순서로 order 재부여
    for n, bx in enumerate(sorted(boxes, key=lambda z: (z["y0"], z["x0"])), start=1):
        bx["order"] = n
    return boxes


def neighbor_labels(pdf_path: str, page_no: int, rect: dict) -> dict:
    """값 칸(rect와 가장 겹치는 표 칸)의 왼쪽·위쪽 이웃 칸 텍스트.

    '항목명 전환'용 — 박스 이름을 왼쪽 라벨 ↔ 위쪽 라벨로 바꿀 때 후보를 준다.
    """
    cells = detect_cells(pdf_path, page_no)
    bx0, by0 = float(rect["x0"]), float(rect["y0"])
    bx1, by1 = float(rect["x1"]), float(rect["y1"])

    def _ov(c: Cell) -> float:
        return (max(0.0, min(bx1, c.x1) - max(bx0, c.x0))
                * max(0.0, min(by1, c.y1) - max(by0, c.y0)))

    vcell = max(cells, key=_ov, default=None)
    if vcell is None or _ov(vcell) <= 0:
        return {"left": "", "top": ""}
    left = [c for c in cells if c is not vcell
            and abs(c.x1 - vcell.x0) < 4 and _voverlap(c, vcell)]
    top = [c for c in cells if c is not vcell
           and abs(c.y1 - vcell.y0) < 4 and _hoverlap(c, vcell)]
    left.sort(key=lambda c: -c.x1)
    top.sort(key=lambda c: -c.y1)
    return {"left": (left[0].text or "").strip() if left else "",
            "top": (top[0].text or "").strip() if top else ""}


def page_cells(pdf_path: str, page_no: int, page: PdfPage | None = None) -> list[Cell]:
    """페이지의 표 칸 — 글자 PDF는 표 선(pdfplumber)으로, 스캔본은 이미지에서 격자를 찾는다.

    스캔(사진) 문서는 선이 벡터가 아니라 그림이어서 pdfplumber 가 칸을 못 찾는다.
    그때 이미지의 긴 가로·세로 선으로 격자를 만들고(합쳐진 칸 보존) 칸 글자는 OCR 단어로 채운다.
    page 를 주면 스캔 폴백이 가능하다(단어가 필요).
    """
    try:
        cells = detect_cells(pdf_path, page_no)
    except Exception:  # noqa: BLE001
        cells = []
    if cells or page is None:
        return cells
    try:
        from core.table_rows import find_tables
        out: list[Cell] = []
        for cs in find_tables(pdf_path, page):
            out.extend(cs)
        return out
    except Exception:  # noqa: BLE001
        return []


_CHECK_MARKS = _re.compile(r"^(?:[□■☐☑▣◼◻\s]|\[(?=[가-힣]))+")      # 스캔 글자 인식은 □ 를 '[' 로 읽기도 한다


def _cell_kind(text: str, ocr: bool = False) -> str:
    """칸 글자의 성격 — empty / check(□■ 머리글) / label(짧은 한글 항목명) / value.
    ocr=True(스캔 쪽)면 글자 인식이 □ 를 '[' '口' 'ㅁ' 로 읽은 '[알' 도 체크 머리글."""
    t = (text or "").strip()
    if not t:
        return "empty"
    if _re.match(r"^[□■☐☑▣◼◻]", t) or (ocr and _re.match(r"^[\[口ㅁ]\s*[가-힣]", t)):
        return "check"
    return "label" if _looks_like_label(t) else "value"


def _tidy_name(text: str) -> str:
    """'조 사 자' → '조사자'(한 글자씩 띄운 라벨)."""
    t = normalize(text or "")
    parts = t.split(" ")
    return "".join(parts) if len(parts) > 1 and all(len(p) == 1 for p in parts) else t


def _header_text(text: str) -> str:
    """'■알 (Egg)' → '알 (Egg)' — 체크 표시만 뗀 머리글(앵커 라벨용, □/■가 달라도 찾아짐)."""
    return _CHECK_MARKS.sub("", (text or "").strip()).strip()


def _header_name(text: str) -> str:
    """'■알 (Egg)' → '알' — 체크 표시와 뒤의 영문 괄호를 뗀 열 이름."""
    return _tidy_name(_re.sub(r"\s*\([A-Za-z .]+\)\s*$", "", _header_text(text)))


def _numberish(text: str) -> bool:
    """예시 값이 비었거나 숫자로 읽히면 True('25.5 m' 포함, '다수'·'관찰 못함'은 아님)."""
    from core.numeric import first_number_text
    t = (text or "").strip()
    return not t or bool(first_number_text(t))


def _long_label(text: str) -> bool:
    """조금 긴 라벨('이해관계자 의견 청취 및 기타 사항', '용수 직접 활용 (웅덩이, 펌프)') — 숫자·체크·안내 기호가 없는 한글."""
    t = normalize(text or "")
    return (bool(t) and len(t.replace(" ", "")) <= 24 and bool(_LABELISH.search(t))
            and not _re.search(r"[\d※:：√■□+=.]", t))


_UNITS = r"㎡|㎥|㎝|㎜|㎞|cm2|m2|m3|cm|mm|km|m/s|m|kg|g|ha|℃|°C|°|%"
# 이름에 섞인 예시 값 — '8.5m' '1m' '5220730' '27.0㎜)' '35°17′' '2024.05.09'
_VALUE_TOKEN = _re.compile(rf"^(\d+[.,]\d+\S*|\d+({_UNITS})\)?|\d{{3,}}\S*|\d+[°˚′'][\d′'″\".°˚]*|"
                           rf"\d{{2,4}}[.\-/]\d{{1,2}}([.\-/]\d{{1,2}})?\.?)$", _re.I)
_UNIT_HINT = _re.compile(rf"\(\s*[\d.]*\s*({_UNITS})\s*\)", _re.I)


def _clean_name(text: str) -> str:
    """이름에서 작성 예시 값 떼기 — '(보코드) 5220730' → '보코드', '유폭 8.5m' → '유폭', '(15 cm)' → '(cm)'."""
    t = _UNIT_HINT.sub(lambda m: f"({m.group(1)})", normalize(text or ""))
    t = _re.sub(r"\s+([,·])", r"\1", t)                     # '시 ,군,구' → '시,군,구'
    toks = [w for w in t.split(" ") if w and not _VALUE_TOKEN.match(w)]
    if len(toks) > 1 and _re.fullmatch(rf"({_UNITS})", toks[-1], _re.I):
        toks[-1] = f"({toks[-1]})"                           # '거리(좌측)   m' → '거리(좌측) (m)'
    t = " ".join(toks).strip()
    m = _re.fullmatch(r"[(（]([가-힣][가-힣\s]*)[)）]", t)          # '(보코드)' 처럼 괄호만 남은 이름
    return m.group(1).strip() if m else t


def _unit_only(name: str) -> str | None:
    """글자 없이 단위·괄호·숫자만인 이름('( cm) ( cm)' '(15 cm) 1 2')이면 그 단위('' = 단위도 없음), 아니면 None."""
    t = _clean_name(name)
    rest = _UNIT_HINT.sub("", t)
    if _LABELISH.search(rest) or _re.search(r"[A-Za-z]", rest):
        return None
    m = _UNIT_HINT.search(t)
    return m.group(1) if m else ""


def _plain_label(text: str) -> str:
    """이웃 칸 글자를 이름으로 쓸 때 — 체크 표시·'(순서: )' 같은 적는 괄호·예시 값을 뗀다."""
    t = _header_text(text)
    t = _re.sub(r"[(（][^)）]*[:：][^)）]*[)）]?", " ", t)
    t = _re.sub(r"[(（]\s*[)）]", " ", t)
    t = _clean_name(t)
    return t if _LABELISH.search(t) and len(t) <= 20 else ""


def suggest_cells_maximal(pdf_path: str, page_no: int, page: PdfPage | None = None) -> list[dict]:
    """표 칸마다 박스를 만든다(최대 생성 → 사용자가 삭제) — 이름은 라벨 기준.

    값이 적힌 '작성 예시' 양식을 올려도 이름이 예시 값('매도' '다수' '90')으로 붙지 않게:
      · 줄마다 왼쪽부터 '라벨 칸 | 값 칸' 짝을 지어 값 칸에 라벨 이름 — 라벨 칸 자체는 박스를 만들지 않는다
      · 열 머리글 줄(□알 □새끼 …) 바로 아래 줄은 '줄 라벨_열 머리글'(단계별 개체수_알, 위 머리글 앵커),
        체크 표시 머리글 칸은 '체크' 박스(성장단계_알)
      · 여러 줄을 묶는 왼쪽 라벨(둥지 현황 | 번식준비·포란…)은 박스 없음
      · 첫 줄이 라벨인 큰 칸(기타 특이사항 …)은 그 줄을 뺀 영역, 사진이 든 칸은 사진(이미지) + 사진 아래 설명
      · 수치형 이름이어도 예시 값이 숫자가 아니면(다수) '일반' 유형
    짝을 못 지은 칸은 예전처럼 왼쪽/위 라벨 이름.
    page 를 주면 스캔본(선이 그림인 문서)도 이미지 격자로 칸을 잡는다.
    """
    from core.numeric import looks_numeric_field

    cells = page_cells(pdf_path, page_no, page)
    if not cells:
        return []

    def left_of(c: Cell):
        best, bx = None, -1
        for d in cells:
            if d is c:
                continue
            if abs(d.x1 - c.x0) < 4 and _voverlap(c, d) and d.x1 > bx:
                best, bx = d, d.x1
        return best

    def top_of(c: Cell):
        best, by = None, -1
        for d in cells:
            if d is c:
                continue
            if abs(d.y1 - c.y0) < 4 and _hoverlap(c, d) and d.y1 > by:
                best, by = d, d.y1
        return best

    ocr = bool(page is not None and getattr(page, "needs_ocr", False))
    kind = {id(c): _cell_kind(c.text, ocr) for c in cells}
    heights = sorted(c.y1 - c.y0 for c in cells)
    row_h = heights[len(heights) // 4]
    boxes: list[dict] = []
    seen: set[tuple] = set()
    handled: set[int] = set()
    valued: set[int] = set()        # 값 칸으로 쓴 칸 — 작성 예시의 값이 이웃 칸의 이름이 되지 않게
    headers: set[int] = set()       # 열 머리글로 쓴 칸 — 오른쪽 칸의 '왼쪽 라벨'로 쓰지 않는다
    multi: set[int] = set()         # 여러 줄을 묶는 라벨(①) — 바로 아래 칸의 열 머리글이 되기도 한다(균열 → '없음' 두 줄)

    def add(x0, y0, x1, y1, field, mode="text", anchor=None):
        key = (round(x0), round(y0))
        if key in seen:
            return
        seen.add(key)
        clean = _clean_name(field) or field.strip()           # '유폭 8.5m' → '유폭'(작성 예시 값 떼기 — 작성 예시일 때만 씀, 끝에서)
        boxes.append({"field": normalize(field).strip()[:20] or "칸", "_clean": clean.strip()[:20] or "칸", "page": page_no,
                      "x0": round(x0, 1), "y0": round(y0, 1), "x1": round(x1, 1), "y1": round(y1, 1),
                      "mode": mode, "use_anchor": False, "suggested": True, "from_cell": True,
                      "anchor": anchor})

    # ① 여러 줄을 묶는 왼쪽 라벨(둥지 현황 | 번식준비·포란·…) — 박스 없음
    for c in cells:
        if kind[id(c)] != "label" or c.y1 - c.y0 < row_h * 1.8:
            continue
        rights = [d for d in cells if d is not c and abs(d.x0 - c.x1) < 4 and _voverlap(c, d)]
        if len(rights) >= 2 and all(d.y1 - d.y0 < (c.y1 - c.y0) * 0.7 for d in rights):
            handled.add(id(c))
            multi.add(id(c))

    rows: list[list[Cell]] = []
    for c in sorted(cells, key=lambda c: (c.y0, c.x0)):
        if rows and abs(rows[-1][0].y0 - c.y0) < 3:
            rows[-1].append(c)
        else:
            rows.append([c])
    for r in rows:
        r.sort(key=lambda c: c.x0)

    # ② 열 머리글 줄 + 바로 아래 값 줄(칸 경계가 같음) — '줄 라벨_열 머리글'
    for top, low in zip(rows, rows[1:]):
        hdr = [c for c in top if id(c) not in handled]
        val = [c for c in low if id(c) not in handled]
        if (len(hdr) < 4 or len(val) != len(hdr)
                or kind[id(hdr[0])] != "label" or kind[id(val[0])] != "label"):
            continue
        if not all(abs(a.x0 - b.x0) < 3 and abs(a.x1 - b.x1) < 3 for a, b in zip(hdr, val)):
            continue
        heads = hdr[1:]
        if sum(kind[id(h)] in ("check", "label") for h in heads) < 0.8 * len(heads):
            continue
        # 아래 줄이 '라벨|값|라벨|값'(시작 시각 | 09:00 | 종료 시각 | 11:30)이면 머리글 아래 값 줄이 아니라 라벨·값 짝 줄
        if (all(kind[id(h)] == "label" for h in heads)
                and all((kind[id(c)] == "label") == (j % 2 == 0) for j, c in enumerate(val))):
            continue
        handled.update(id(c) for c in hdr + val)
        valued.update(id(v) for v in val[1:])
        headers.update(id(h) for h in heads)
        corner, rowlab = _tidy_name(hdr[0].text), _tidy_name(val[0].text)
        numeric = looks_numeric_field(rowlab) and all(_numberish(v.text) for v in val[1:])
        for h, v in zip(heads, val[1:]):
            if kind[id(h)] == "check":
                add(h.x0, h.y0, h.x1, h.y1, f"{corner}_{_header_name(h.text)}", "check")
            add(v.x0, v.y0, v.x1, v.y1, f"{rowlab}_{_header_name(h.text)}",
                "number" if numeric else "text", {"label": _header_text(h.text), "relation": "below"})

    # ②-가 열 머리글 칸들 + 바로 아래 값 칸들(칸 경계가 같음, 줄 라벨 없음) — 값 칸은 머리글 이름.
    #   보 길이 | 보 마루폭 | …        시,도 | 시,군,구 | …        균열 → 없음 / 누수 → 미확인·확인
    #   10.5   | 6        | …        (값 줄)                      √ … (표시 칸 줄)
    #   머리글끼리 '라벨|값'으로 짝짓지 않게, 머리글과 그 위 묶음 머리글(균열·세굴…)은 박스를 만들지 않는다.
    #   작성 예시에서 값 줄이 한글(경기도 | 용인시 | 마북동)이면 두 줄을 묶는 왼쪽 라벨(행정구역명)이 있을 때만.
    def above(c: Cell):                 # 바로 위에 붙어 있고 c 를 가로로 감싸는 칸(가장 좁은 것)
        best = None
        for d in cells:
            if d is not c and abs(d.y1 - c.y0) < 3 and d.x0 <= c.x0 + 2 and d.x1 >= c.x1 - 2:
                if best is None or d.x1 - d.x0 < best.x1 - best.x0:
                    best = d
        return best

    def right_of(c: Cell):
        return next((d for d in cells if d is not c and abs(d.x0 - c.x1) < 3 and _voverlap(c, d)), None)

    def headish(c: Cell) -> bool:
        return kind[id(c)] in ("label", "check") or _long_label(c.text)

    def header_runs(row: list) -> list[list]:
        """줄의 칸마다 (값 칸, 바로 위 머리글) — 이웃한 짝끼리 묶음."""
        runs: list[list] = [[]]
        for v in row:
            t = above(v)
            if not (id(v) not in handled and t is not None and (id(t) not in handled or id(t) in multi) and headish(t)
                    and abs(t.x0 - v.x0) < 3 and abs(t.x1 - v.x1) < 3):
                runs.append([])
                continue
            if runs[-1] and abs(runs[-1][-1][0].x1 - v.x0) >= 3:
                runs.append([])
            runs[-1].append((v, t))
        return [r for r in runs if len(r) >= 2]

    for row in rows:
        for run in header_runs(row):
            vs, ts = {id(v) for v, _ in run}, {id(t) for _, t in run}
            lab = left_of(run[0][1])
            grouped = (lab is not None and kind[id(lab)] == "label" and abs(lab.y0 - run[0][1].y0) < 3
                       and abs(lab.y1 - run[0][0].y1) < 3)        # 머리글 줄·값 줄을 함께 묶는 왼쪽 라벨
            segs: list[list] = [[]]
            for v, t in run:
                rt, rv = right_of(t), right_of(v)
                # 오른쪽 칸(이 묶음 밖)의 라벨이면 머리글이 아니다 — '구조물(보) 명칭 | (값)'
                pairs_right = ((rt is not None and id(rt) not in ts and kind[id(rt)] in ("empty", "value"))
                               or (rv is not None and id(rv) not in vs and kind[id(v)] == "label"
                                   and kind[id(rv)] in ("empty", "value")))
                if not pairs_right and (kind[id(v)] in ("empty", "value") or grouped):
                    segs[-1].append((v, t))
                else:
                    segs.append([])
            for good in (s for s in segs if len(s) >= 2):
                x0, x1 = good[0][0].x0, good[-1][0].x1
                lab0 = left_of(good[0][1])      # 머리글 줄 왼쪽의 라벨(세로로 긴 줄 라벨 '시가화 면적비' 등) — 박스 없음
                if lab0 is not None and kind[id(lab0)] == "label" and id(lab0) not in handled:
                    handled.add(id(lab0))
                    headers.add(id(lab0))
                for v, t in good:
                    raw = _header_name(t.text) if kind[id(t)] == "check" else t.text
                    name = _plain_label(raw) or _tidy_name(raw)          # '□ 경사형 (순서: 1 )' → '경사형'
                    p = above(t)                # 묶음 머리글(균열 → 없음) — 이름 앞에
                    if (p is not None and kind[id(p)] == "label" and p.x1 - p.x0 > t.x1 - t.x0 + 3
                            and p.x1 - p.x0 <= 4 * (t.x1 - t.x0)):
                        name = f"{_tidy_name(p.text)}_{name}"
                    unit = _unit_only(v.text) if (v.text or "").strip() else None
                    if unit:                    # 값 칸에 '( cm)' 같은 단위 안내만 — 이름에 단위
                        name = f"{name} ({unit})"
                    mode = "number" if looks_numeric_field(name) and _numberish(v.text) else "text"
                    add(v.x0, v.y0, v.x1, v.y1, name, mode, {"label": _header_text(t.text), "relation": "below"})
                    handled.update((id(v), id(t)))
                    valued.add(id(v))
                    headers.add(id(t))
                    while (p is not None and kind[id(p)] in ("label", "check") and p.x0 >= x0 - 3 and p.x1 <= x1 + 3
                           and not (p.x0 <= x0 + 3 and p.x1 >= x1 - 3) and id(p) not in handled):
                        handled.add(id(p))      # 이 묶음 안의 위 머리글(균열·세굴·퇴적)도 라벨 — 박스 없음
                        headers.add(id(p))
                        p = above(p)

    # ③ 줄마다 왼쪽부터 '라벨 칸 | 값 칸' 짝 — 값 칸에 라벨 이름, 라벨 칸은 박스 없음
    for row in rows:
        rest = [c for c in row if id(c) not in handled]
        i = 0
        while i < len(rest):
            c = rest[i]
            v = rest[i + 1] if i + 1 < len(rest) else None
            # 조금 긴 라벨('이해관계자 의견 청취 및 기타 사항')은 오른쪽이 빈칸·값 칸이고 라벨보다 넓을 때만
            longlab = (v is not None and _long_label(c.text) and kind[id(v)] in ("empty", "value")
                       and v.x1 - v.x0 >= c.x1 - c.x0)
            if ((kind[id(c)] == "label" or longlab) and v is not None and kind[id(v)] != "check"
                    and abs(v.x0 - c.x1) < 4 and _voverlap(c, v)):
                name = _tidy_name(c.text)
                handled.update((id(c), id(v)))
                if kind[id(v)] != "label":      # 라벨처럼 보이는 칸(선박 | 기타)은 값이라 단정하지 않는다
                    valued.add(id(v))
                mode = "number" if looks_numeric_field(name) and _numberish(v.text) else "text"
                add(v.x0, v.y0, v.x1, v.y1, name, mode, {"label": c.text.strip(), "relation": "right"})
                i += 2
            else:
                i += 1

    # ④ 첫 줄이 라벨인 큰 칸 — 그 줄을 뺀 영역, 사진이 들었으면 사진(이미지) + 사진 아래 설명
    words = None
    for c in cells:
        if id(c) in handled or c.y1 - c.y0 < row_h * 2.5 or not (c.text or "").strip():
            continue
        if words is None:
            words = page.words if page is not None else read_pdf(pdf_path, ocr_scanned=False).pages[page_no].words
        inside = sorted((w for w in words if c.x0 <= w.cx <= c.x1 and c.y0 <= w.cy <= c.y1),
                        key=lambda w: (w.cy, w.x0))
        if len(inside) < 2:
            continue
        first = sorted((w for w in inside if w.cy - inside[0].cy < 4), key=lambda w: w.x0)
        head = normalize(" ".join(w.text for w in first))
        if len(first) == len(inside) or not _looks_like_label(head):
            continue
        handled.add(id(c))
        name = _tidy_name(head)
        try:
            from core.photos import page_photos
            photos = [r for r in page_photos(pdf_path, page_no)
                      if r[0] >= c.x0 - 3 and r[2] <= c.x1 + 3 and r[1] >= c.y0 - 3 and r[3] <= c.y1 + 3]
        except Exception:  # noqa: BLE001
            photos = []
        if photos:
            ph = max(photos, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
            add(ph[0], ph[1], ph[2], ph[3], name, "image")
            if c.y1 - ph[3] > 8:
                n0 = len(boxes)
                add(c.x0, ph[3], c.x1, c.y1, f"{name}_설명")
                if len(boxes) > n0:
                    boxes[-1]["caption_of"] = name     # 사진이 옮겨 가도 그 사진 바로 아래 줄을 읽게
        else:
            add(c.x0, max(w.y1 for w in first) + 1, c.x1, c.y1, name)

    # ⑤ 나머지 칸 — 예전처럼 왼쪽/위 라벨 이름
    #   (값 칸으로 쓴 칸의 글자 = 작성 예시 값, 열 머리글 = 아래 칸의 이름은 왼쪽 라벨로 쓰지 않는다.
    #    위 칸은 이 칸을 대부분 덮을 만큼 넓을 때만 — 여러 칸 아래에 걸친 빈 줄이 엉뚱한 이름을 받지 않게)
    for c in cells:
        if id(c) in handled:
            continue
        left, top = left_of(c), top_of(c)
        if left is not None and (id(left) in valued or id(left) in headers):
            left = None
        if top is not None and (id(top) in valued or (top.x1 - top.x0) < 0.5 * (c.x1 - c.x0)):
            top = None
        label, rel = "", "right"
        if left is not None and _looks_like_label(left.text):
            label, rel = left.text.strip(), "right"
        elif top is not None and _looks_like_label(top.text):
            label, rel = top.text.strip(), "below"
        # 내용이 없는 칸도 박스로 만든다(다른 양식에선 채워질 수 있음).
        raw = normalize(label or c.text or "")
        field = _clean_name(raw) or "칸"
        unit = _unit_only(field) if not label else None
        if unit is not None:            # '( cm) ( cm)' 처럼 단위·괄호만 — 이웃 칸 이름 + 단위
            near = next((n for n in (_plain_label(d.text) for d in (left_of(c), top_of(c)) if d is not None) if n), "")
            field = (f"{near} ({unit})" if unit else near) if near else (field if unit else "칸")
            raw = field
        field = field.strip()[:20] or "칸"
        raw = raw.strip()[:20] or field
        key = (round(c.x0), round(c.y0))
        if key in seen:
            continue
        seen.add(key)
        # 이름이 수치형(길이·높이·(m) 등)인 값 칸은 '숫자' 유형으로 제안 —
        # 단위·한글을 걷어내고 엑셀에 수로 기록돼 합계·평균이 바로 된다.
        from core.numeric import looks_numeric_field
        mode = "number" if (label and looks_numeric_field(label)) else "text"
        box = {
            "field": raw, "_clean": field, "page": page_no,
            "x0": round(c.x0, 1), "y0": round(c.y0, 1),
            "x1": round(c.x1, 1), "y1": round(c.y1, 1),
            "mode": mode, "use_anchor": False, "suggested": True, "from_cell": True,
            "anchor": {"label": label, "relation": rel} if label else None,
        }
        boxes.append(box)
    # 이름에서 예시 값 떼기('유폭 8.5m' → '유폭')는 작성 예시 양식일 때만 — 빈 양식의 '토양온도(10cm)' '수심 0.5m' 는 그대로
    filled = [c for c in cells if id(c) in valued and (c.text or "").strip() and _unit_only(c.text) is None]
    is_sample = len(filled) >= 3 and len(filled) >= 0.3 * max(1, len(valued))
    for b in boxes:
        clean = b.pop("_clean", None)
        if is_sample and clean:
            b["field"] = clean
    for n, b in enumerate(sorted(boxes, key=lambda z: (z["y0"], z["x0"])), start=1):
        b["order"] = n
    return boxes


def suggest_pixel_boxes(page: PdfPage) -> list[dict]:
    """보수적 자동 제안 — '라벨 오른쪽에 명백한 데이터(숫자·좌표·체크)'인 경우만.

    순수 한글 값(하천명→해남천 등)은 라벨/값 구분이 애매해 오검출이 잦으므로
    자동 제안하지 않고, 사용자가 실제 문서 위에 직접 그리도록 둔다(깨끗한 소수 제안).
    """
    words = sorted(page.words, key=lambda w: (round(w.cy / 4), w.x0))
    consumed: set[tuple] = set()
    placed: list[tuple[float, float, float, float]] = []
    boxes: list[dict] = []

    def overlaps(x0, y0, x1, y1) -> bool:
        for px0, py0, px1, py1 in placed:
            ix = min(x1, px1) - max(x0, px0)
            iy = min(y1, py1) - max(y0, py0)
            if ix > 0 and iy > 0 and (x1 - x0):
                if (ix * iy) / ((x1 - x0) * (y1 - y0)) > 0.4:
                    return True
        return False

    order = 0
    for lw in words:
        if _wkey(lw) in consumed or not _looks_like_label(lw.text):
            continue
        picked = _value_right(page, lw)
        if not picked:
            continue
        joined = " ".join(w.text for w in picked)
        # 명백한 데이터 값만 제안(오검출 최소화)
        if not _DATAISH.search(joined):
            continue
        span = max(w.x1 for w in picked) - min(w.x0 for w in picked)
        if span > 170 or len(picked) > 5:
            continue
        for w in picked:
            consumed.add(_wkey(w))
        x0 = min(w.x0 for w in picked) - 2
        y0 = min(w.y0 for w in picked) - 2
        x1 = max(w.x1 for w in picked) + 2
        y1 = max(w.y1 for w in picked) + 2
        if overlaps(x0, y0, x1, y1):
            continue
        placed.append((x0, y0, x1, y1))
        order += 1
        boxes.append({
            "order": order,
            "field": lw.text.strip(),
            "page": page.page_no,
            "x0": round(x0, 1), "y0": round(y0, 1), "x1": round(x1, 1), "y1": round(y1, 1),
            "mode": "text",
            "anchor": {"label": lw.text.strip(), "relation": "right"},
            "use_anchor": True,
            "suggested": True,
        })
    return boxes


def detect_title(pdf_path: str, page_no: int) -> dict | None:
    """페이지 상단의 '큰 글씨'(제목)를 찾는다 → {text, x0,y0,x1,y1} 또는 None.

    기준: 글꼴 크기가 본문 중앙값보다 확실히 크고(≥1.25배), 페이지 위쪽 30% 안.
    같은 줄의 큰 글씨 span 들을 이어붙여 한 줄 제목으로 만든다.
    """
    import statistics

    import fitz

    doc = fitz.open(pdf_path)
    try:
        page = doc[page_no]
        h = page.rect.height
        spans = []
        for b in page.get_text("dict").get("blocks", []):
            for l in b.get("lines", []):
                for s in l.get("spans", []):
                    t = (s.get("text") or "").strip()
                    if t:
                        spans.append((s["bbox"], float(s.get("size", 0)), t))
    finally:
        doc.close()
    if len(spans) < 3:
        return None
    med = statistics.median(sz for _, sz, _ in spans)
    big = [s for s in spans if s[1] >= max(med * 1.25, med + 2) and s[0][1] < h * 0.30]
    if not big:
        return None
    # 줄 단위로 묶어 가장 큰(동률이면 가장 위) 줄을 제목으로
    lines: dict[int, list] = {}
    for s in big:
        lines.setdefault(round(s[0][1] / 6), []).append(s)
    best = max(lines.values(), key=lambda row: (max(x[1] for x in row), -min(x[0][1] for x in row)))
    # 같은 줄의 잘린 조각 흡수 — 제목 끝 숫자('조사표 1')가 별도 span(다른 폰트·
    # 살짝 작은 크기)으로 렌더되면 큰 글씨 기준에서 빠지므로, 세로로 겹치고
    # 바로 옆(글자 1.5개 이내)이며 크기가 제목의 60% 이상인 span을 이어붙인다.
    line_size = max(x[1] for x in best)
    picked = set(id(x) for x in best)
    changed = True
    while changed:
        changed = False
        y_top = min(x[0][1] for x in best)
        y_bot = max(x[0][3] for x in best)
        x_l = min(x[0][0] for x in best)
        x_r = max(x[0][2] for x in best)
        gap = line_size * 1.5
        for s in spans:
            if id(s) in picked:
                continue
            (sx0, sy0, sx1, sy1), ssz, _ = s
            if ssz < line_size * 0.6:
                continue
            if sy0 >= y_bot or sy1 <= y_top:      # 세로로 같은 줄이 아님
                continue
            if sx0 > x_r + gap or sx1 < x_l - gap:  # 가로로 붙어있지 않음
                continue
            best.append(s)
            picked.add(id(s))
            changed = True
    best.sort(key=lambda x: x[0][0])
    text = normalize(" ".join(x[2] for x in best))
    if len(text) < 2:
        return None
    x0 = min(x[0][0] for x in best) - 2
    y0 = min(x[0][1] for x in best) - 2
    x1 = max(x[0][2] for x in best) + 2
    y1 = max(x[0][3] for x in best) + 2
    return {"text": text, "x0": round(x0, 1), "y0": round(y0, 1),
            "x1": round(x1, 1), "y1": round(y1, 1)}


def detect_title_from_words(page: PdfPage) -> str:
    """스캔(OCR) 페이지용 제목 감지 — 글자 레이어가 없어 detect_title 이 못 볼 때,
    OCR 단어의 높이(≈글자 크기)로 상단 30% 안의 큰 글씨 줄을 제목으로 잇는다."""
    import statistics

    ws = [w for w in page.words if (w.text or "").strip()]
    if len(ws) < 3:
        return ""
    hs = [w.y1 - w.y0 for w in ws]
    med = statistics.median(hs)
    big = [w for w in ws if (w.y1 - w.y0) >= max(med * 1.25, med + 2)
           and w.y0 < page.height * 0.30]
    if not big:
        return ""
    lines: dict[int, list] = {}
    for w in big:
        lines.setdefault(round(w.y0 / max(6.0, med * 0.8)), []).append(w)
    best = max(lines.values(), key=lambda row: (max(w.y1 - w.y0 for w in row),
                                                -min(w.y0 for w in row)))
    best.sort(key=lambda w: w.x0)
    return normalize(" ".join(w.text for w in best))


# ---------- 픽셀박스 추출 ----------

def _cell_anchor_value(cells: list[Cell], box: dict,
                       return_cell: bool = False):
    """유기적 추출 — 입력 페이지의 표 칸에서 라벨 칸을 찾아 인접 값 칸을 읽는다.

    조사표에 줄이 추가되거나 위치가 밀려도 라벨을 따라가므로 값이 어긋나지 않는다.
    같은 라벨이 여러 개면 템플릿 박스 위치에 가장 가까운 것을 고른다.
    라벨 칸을 못 찾으면 None(호출부에서 좌표 방식으로 폴백).
    """
    anchor = box.get("anchor") or {}
    want = normalize_key(anchor.get("label") or "")
    if not want or not cells:
        return None
    cands = [c for c in cells if normalize_key(c.text) == want]
    if not cands:
        cands = [c for c in cells if want and want in normalize_key(c.text)]
    if not cands:
        return None
    bx, by = float(box["x0"]), float(box["y0"])
    lab = min(cands, key=lambda c: (c.x0 - bx) ** 2 + (c.y0 - by) ** 2)
    rel = anchor.get("relation", "right")
    if rel == "below":
        nxt = [c for c in cells if abs(c.y0 - lab.y1) < 4 and _hoverlap(lab, c)]
        nxt.sort(key=lambda c: c.y0)
    else:
        nxt = [c for c in cells if abs(c.x0 - lab.x1) < 4 and _voverlap(lab, c)]
        nxt.sort(key=lambda c: c.x0)
    if not nxt:
        return None
    val = normalize(nxt[0].text)
    return (val, nxt[0]) if return_cell else val


def _clip_to_cell(cells: list[Cell], bb: dict) -> dict:
    """박스가 표의 한 칸에 대부분(60%↑) 들어 있으면 그 칸 경계로 잘라 준다.

    박스가 칸보다 크게 그려졌거나 살짝 밀려 옆 칸·아랫줄에 걸칠 때,
    칸 밖의 글자가 값에 혼입되는 것을 막는다. 여러 칸에 걸친(의도적으로
    넓게 그린) 박스는 그대로 둔다.
    """
    bx0, by0 = float(bb["x0"]), float(bb["y0"])
    bx1, by1 = float(bb["x1"]), float(bb["y1"])
    barea = (bx1 - bx0) * (by1 - by0)
    if barea <= 0:
        return bb
    best, best_ov, covered = None, 0.0, 0
    for c in cells:
        ox = min(bx1, c.x1) - max(bx0, c.x0)
        oy = min(by1, c.y1) - max(by0, c.y0)
        if ox <= 0 or oy <= 0:
            continue
        ov = (ox * oy) / barea
        if ov > best_ov:
            best, best_ov = c, ov
        carea = (c.x1 - c.x0) * (c.y1 - c.y0)
        if carea > 0 and (ox * oy) / carea >= 0.8:
            covered += 1  # 박스가 이 칸을 통째로 덮고 있다
    if covered >= 2:      # 여러 칸을 일부러 덮은 넓은 박스 — 자르지 않는다
        return bb
    if best is None or best_ov < 0.6:
        return bb
    nb = dict(bb)
    nb["x0"], nb["y0"] = max(bx0, best.x0), max(by0, best.y0)
    nb["x1"], nb["y1"] = min(bx1, best.x1), min(by1, best.y1)
    return nb


_NUM_RE = _re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")
IMG_PREFIX = "__IMG__:"   # 이미지 캡처 박스의 값 표식 — 엑셀 작성 시 그림으로 삽입


def _to_number(text: str) -> str:
    """'숫자' 모드 — 문자열에서 첫 숫자만 뽑아 단위·잡글자를 걷어낸다(예: '약 25.5 m' → '25.5').
    규칙은 core.numeric 한 곳에 모아 두었다(엑셀 기록과 같은 규칙을 쓰기 위해)."""
    from core.numeric import first_number_text
    return first_number_text(text)


def crop_box_image(pdf_path: str, page_no: int, bb: dict, dpi: int = 150) -> str:
    """'이미지' 모드 — 박스 영역을 PNG로 잘라 저장하고 표식 문자열을 돌려준다."""
    import hashlib
    from pathlib import Path

    import fitz

    out_dir = Path(pdf_path).parent / "_crops"
    out_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.md5(f"{pdf_path}|{page_no}|{bb['x0']:.1f}|{bb['y0']:.1f}|"
                      f"{bb['x1']:.1f}|{bb['y1']:.1f}".encode()).hexdigest()[:12]
    out = out_dir / f"{Path(pdf_path).stem}_p{page_no}_{key}.png"
    if not out.exists():
        doc = fitz.open(pdf_path)
        try:
            clip = fitz.Rect(float(bb["x0"]), float(bb["y0"]), float(bb["x1"]), float(bb["y1"]))
            pix = doc[page_no].get_pixmap(clip=clip, dpi=dpi)
            pix.save(str(out))
        finally:
            doc.close()
    return IMG_PREFIX + str(out)


def _box_value(page: PdfPage, box: dict) -> str:
    mode = box.get("mode", "text")
    bbox = {"x0": box["x0"], "y0": box["y0"], "x1": box["x1"], "y1": box["y1"]}

    # 라벨 앵커 우선(text/bold/number) — 못 찾으면 박스 좌표로 폴백
    anchor = box.get("anchor")
    if (anchor and box.get("use_anchor", True) and box.get("anchor_ok", True)
            and anchor.get("label") and mode in ("text", "bold", "number")):
        v = value_by_label(page, anchor["label"], anchor.get("relation", "right"),
                           bold_only=(mode == "bold"))
        if v:
            return _to_number(v) if mode == "number" else v

    if mode == "check":
        ws = words_in_bbox(page, bbox)
        if not any(has_check_mark(w.text) for w in ws):
            return ""  # 체크 없으면 빈 값
        return normalize(" ".join(w.text for w in ws if not has_check_mark(w.text)))

    v = text_in_bbox(page, bbox, bold_only=(mode == "bold"))
    return _to_number(v) if mode == "number" else v


def match_pages(boxes: list[dict], pages: list[PdfPage], threshold: float = 0.35) -> dict[int, int]:
    """템플릿 페이지 ↔ 입력 페이지를 라벨 지문 유사도로 매칭.

    반환: {템플릿_페이지: 입력_페이지}. 매칭 못 하면 그 템플릿 페이지는 빠짐.
    9장 중 3장만 있어도, 순서가 달라도 서식이 비슷한 페이지를 찾아 연결한다.
    """
    tmpl: dict[int, set[str]] = {}
    for b in boxes:
        if b.get("mode") == "table":
            # 표(여러 행) 박스는 이름이 '표' 하나뿐이라 지문이 안 되므로 머리글 열 이름을 쓴다
            for c in b.get("columns") or []:
                k = normalize_key(c)
                if k and not k.startswith("열"):
                    tmpl.setdefault(int(b["page"]), set()).add(k)
            continue
        lbl = ((b.get("anchor") or {}).get("label")) or b.get("field") or ""
        k = normalize_key(lbl)
        if k and k != "칸":
            tmpl.setdefault(int(b["page"]), set()).add(k)
    # 입력 페이지 본문(단어 이어붙인 정규화 문자열) — 여러 단어 라벨도 부분포함으로 매칭
    inp_text = {p.page_no: normalize_key("".join(w.text for w in p.words)) for p in pages}

    pairs = []
    for tp, labels in tmpl.items():
        if not labels:
            continue
        for ip, text in inp_text.items():
            hit = sum(1 for l in labels if l in text)
            pairs.append((hit / len(labels), tp, ip))
    pairs.sort(key=lambda x: -x[0])

    mapping: dict[int, int] = {}
    used: set[int] = set()
    for score, tp, ip in pairs:
        if tp in mapping or ip in used or score < threshold:
            continue
        mapping[tp] = ip
        used.add(ip)
    return mapping


def match_bundles(boxes: list[dict], pages: list[PdfPage],
                  threshold: float = 0.35, max_bundles: int = 200) -> list[dict[int, int]]:
    """한 파일 안에 같은 서식이 여러 묶음 반복될 때, 묶음마다 페이지 매핑을 찾는다.

    match_pages 를 반복 적용: 매칭된 입력 페이지를 제외하고 다시 매칭 → 다음 묶음.
    반환: [ {템플릿_페이지: 입력_페이지}, ... ] (묶음 순서 = 입력 페이지 순서).
    안전장치: 두 번째 묶음부터는 첫 묶음 매칭 페이지 수의 절반 이상 매칭돼야
    묶음으로 인정(꼬리 페이지의 우연한 약한 매칭으로 헛 행이 생기지 않게).
    """
    remaining = list(pages)
    bundles: list[dict[int, int]] = []
    first_n = 0
    while remaining and len(bundles) < max_bundles:
        m = match_pages(boxes, remaining, threshold)
        if not m:
            break
        if bundles and len(m) < max(1, round(first_n * 0.5)):
            break  # 첫 묶음보다 훨씬 부실한 매칭 → 진짜 묶음 아님
        if not bundles:
            first_n = len(m)
        bundles.append(m)
        used = set(m.values())
        remaining = [p for p in remaining if p.page_no not in used]
    # 묶음을 문서 순서(첫 매칭 페이지 기준)로 정렬해 행 순서를 자연스럽게
    bundles.sort(key=lambda mm: min(mm.values()))
    return bundles


def _label_word_offset(page: PdfPage, boxes: list[dict]) -> tuple[float, float] | None:
    """라벨 글자로 잰 쪽 이동량 — 표 칸을 못 찾는 쪽(흐린 선·기울어진 스캔)의 좌표 보정용.

    '오른쪽' 라벨은 값 박스와 같은 줄에 있으므로 (라벨 단어 세로 중심 − 박스 세로 중심)이 세로 이동량이다.
    라벨마다 박스 근처(세로 ±60pt, 박스 오른쪽 끝보다 왼쪽)에서 같은 글자 단어 중 가장 가까운 것을 쓰고,
    중앙값 ±4pt 안에 3개 이상 모일 때만 믿는다(여러 줄에 걸친 합쳐진 라벨 칸 같은 예외는 걸러짐).
    가로는 스캔마다 차이가 작고 라벨 정렬(가운데·왼쪽)에 따라 흔들려 재지 않는다."""
    import statistics

    words: dict[str, list] = {}
    for w in page.words:
        k = normalize_key(w.text)
        if len(k) >= 2:
            words.setdefault(k, []).append(w)
    dys: list[float] = []
    for b in boxes:
        a = b.get("anchor") or {}
        if a.get("relation", "right") != "right" or not b.get("anchor_ok", True):
            continue
        cands = words.get(normalize_key(a.get("label") or ""))
        if not cands:
            continue
        cy = (float(b["y0"]) + float(b["y1"])) / 2
        near = [w for w in cands if abs(w.cy - cy) <= 60 and w.x1 <= float(b["x1"])]
        if near:
            dys.append(min(near, key=lambda w: abs(w.cy - cy)).cy - cy)
    if len(dys) < 3:
        return None
    med = statistics.median(dys)
    agree = [d for d in dys if abs(d - med) <= 4]
    if len(agree) < 3 or abs(med) <= 2:
        return None
    return (0.0, statistics.median(agree))


def apply_pixel_template(pages: list[PdfPage], boxes: list[dict],
                         page_map: dict[int, int] | None = None,
                         pdf_path: str | None = None) -> dict[str, str]:
    """박스를 적용해 {field: value}. page_map 이 있으면 템플릿 페이지를 입력 페이지로 치환.

    pdf_path 를 주면 유기적 추출: 입력 페이지의 표 칸을 감지해 라벨 칸 기준으로 값을
    읽는다(줄 추가·위치 밀림에 강함). 라벨을 못 찾은 박스만 좌표 방식으로 폴백.
    """
    import statistics

    ordered = sorted(boxes, key=lambda b: b.get("order", 0))
    by_page = {p.page_no: p for p in pages}
    cells_cache: dict[int, list[Cell]] = {}
    title_cache: dict[int, dict | None] = {}

    def cells_for(pno: int) -> list[Cell]:
        if pno not in cells_cache:
            try:   # 스캔본도 이미지 격자로 칸을 잡아 라벨 기준 추출·칸 스냅이 되게
                cells_cache[pno] = page_cells(pdf_path, pno, by_page.get(pno))
            except Exception:  # noqa: BLE001
                cells_cache[pno] = []
        return cells_cache[pno]

    def title_for(pno: int) -> dict | None:
        if pno not in title_cache:
            try:
                title_cache[pno] = detect_title(pdf_path, pno)
            except Exception:  # noqa: BLE001
                title_cache[pno] = None
        return title_cache[pno]

    # 1차: 라벨(칸-앵커)로 읽고, 성공한 박스의 '이동량'을 페이지별로 수집
    results: dict[int, str] = {}
    resolved: dict[int, PdfPage | None] = {}
    deltas: dict[int, list[tuple[float, float]]] = {}
    for i, b in enumerate(ordered):
        tpage = int(b.get("page", 0))
        if page_map is not None:
            ipage = page_map.get(tpage)
            page = by_page.get(ipage) if ipage is not None else None
        else:
            page = by_page.get(tpage)
        resolved[i] = page
        if page is None:
            results[i] = ""
            continue
        # 라벨을 따라가 읽기 — 단, 템플릿 양식에서 라벨이 박스 자리와 맞지 않는 것으로 확인된
        # 앵커(anchor_ok=False, core.anchor_check)는 따라가지 않고 아래 좌표 방식으로 읽는다
        if (pdf_path and b.get("mode", "text") in ("text", "number")
                and (b.get("anchor") or {}).get("label") and b.get("anchor_ok", True)):
            cells = cells_for(page.page_no)
            if cells:
                r = _cell_anchor_value(cells, b, return_cell=True)
                # 스캔 쪽에서 라벨 옆 칸이 비어 나오면 2차로 넘겨 칸 안쪽을 다시 읽게 한다(외톨이 한 자리 숫자)
                if r is not None and (r[0] or not getattr(page, "ocr", False)):
                    val, vcell = r
                    results[i] = _to_number(val) if b.get("mode") == "number" else val
                    deltas.setdefault(page.page_no, []).append(
                        (vcell.x0 - float(b["x0"]), vcell.y0 - float(b["y0"])))
                    continue
        # 미해결 → 2차에서 처리

    # 페이지별 오프셋(중앙값) — 라벨 성공 3개 이상일 때만 신뢰
    offset: dict[int, tuple[float, float]] = {}
    for pno, ds in deltas.items():
        if len(ds) >= 3:
            dx = statistics.median(d[0] for d in ds)
            dy = statistics.median(d[1] for d in ds)
            if abs(dx) > 2 or abs(dy) > 2:
                offset[pno] = (dx, dy)
    # 칸을 못 찾아(흐린 선·기울어진 스캔) 라벨 따라가기가 3개 미만인 쪽 — 라벨 글자 위치로 이동량을 잰다
    for pno in {p.page_no for p in resolved.values() if p is not None}:
        if len(deltas.get(pno, [])) >= 3:
            continue
        d = _label_word_offset(by_page[pno], [b for i, b in enumerate(ordered)
                                               if resolved[i] is not None and resolved[i].page_no == pno])
        if d is not None:
            offset[pno] = d

    # 2차: 라벨이 없거나 못 찾은 박스 — 제목은 페이지의 큰 글씨로, 나머지는
    # 오프셋 보정된 좌표로 읽는다(양식이 통째로 밀린 경우 같이 따라감).
    photo_rects: dict[str, tuple[float, float, float, float]] = {}   # 이미지 박스 → 맞춘 사진 테두리
    for i, b in enumerate(ordered):
        if i in results:
            continue
        page = resolved[i]
        if page is None:
            results[i] = ""
            continue
        if b.get("caption_of") in photo_rects:   # 사진 설명 — 템플릿 좌표가 아니라 맞춘 사진 바로 아래 줄
            from core.photos import caption_below
            results[i] = caption_below(page.words, photo_rects[b["caption_of"]])
            continue
        if b.get("mode") == "title" and pdf_path is not None:
            t = title_for(page.page_no)
            if t and t.get("text"):
                results[i] = t["text"]
                continue
        bb = b
        d = offset.get(page.page_no)
        if d:
            bb = dict(b)
            bb["x0"] = float(b["x0"]) + d[0]
            bb["x1"] = float(b["x1"]) + d[0]
            bb["y0"] = float(b["y0"]) + d[1]
            bb["y1"] = float(b["y1"]) + d[1]
        if b.get("mode") == "table":   # 표(여러 행) 박스 — 데이터 줄마다 한 건이 되도록 행 목록으로
            from core.table_rows import TABLE_MARK, extract_table
            try:
                cols, trs = extract_table(page, bb, pdf_path, columns=b.get("columns"))
            except Exception:  # noqa: BLE001
                cols, trs = list(b.get("columns") or []), []
            results[i] = {TABLE_MARK: True, "columns": cols, "rows": trs}
            continue
        # 칸 경계 스냅 — 박스가 표 칸 밖으로 살짝 벗어나도 남의 글자가 섞이지 않게
        if pdf_path is not None:
            cells = cells_for(page.page_no)
            if cells:
                bb = _clip_to_cell(cells, bb)
        if b.get("mode") == "image":   # 이미지 캡처 박스 — 글자 대신 영역 그림
            try:
                if pdf_path:   # 박스 안·둘레의 실제 사진 테두리에 맞춰 자른다(칸 선·설명 글·잘림 방지)
                    from core.photos import snap_photo_box
                    bb = snap_photo_box(pdf_path, page.page_no, bb)
                photo_rects[b["field"]] = (float(bb["x0"]), float(bb["y0"]), float(bb["x1"]), float(bb["y1"]))
                results[i] = crop_box_image(pdf_path, page.page_no, bb) if pdf_path else ""
            except Exception:  # noqa: BLE001
                results[i] = ""
            continue
        results[i] = _box_value(page, bb)
        if (results[i] == "" and pdf_path and getattr(page, "ocr", False)
                and b.get("mode", "text") in ("text", "number")
                and (float(bb["x1"]) - float(bb["x0"])) * (float(bb["y1"]) - float(bb["y0"])) <= 40000):
            # 쪽 전체 OCR이 놓친 칸 안의 외톨이 글자(한 자리 숫자 '1' 등) — 칸 선을 뺀 안쪽만 크게 다시 읽는다
            from core.ocr import read_region
            try:
                v = read_region(pdf_path, page.page_no, (float(bb["x0"]) + 3, float(bb["y0"]) + 3,
                                                          float(bb["x1"]) - 3, float(bb["y1"]) - 3))
            except Exception:  # noqa: BLE001
                v = ""
            results[i] = _to_number(v) if (v and b.get("mode") == "number") else v

    # 스캔(OCR) 쪽 값은 자주 틀리는 모양을 교정 — 가락지 번호·비슷한 음절 낱말(이 양식 라벨이 사전)·사용자 사전
    fix = None
    if any(p is not None and getattr(p, "ocr", False) for p in resolved.values()):
        from core import ocr_fix
        labels = ocr_fix.vocab_from_labels([(b.get("anchor") or {}).get("label") for b in ordered]
                                           + [b.get("field") for b in ordered])
        dict_path = ocr_fix.default_dict_path()

        def fix(v):
            if isinstance(v, str):
                return ocr_fix.correct(v, labels, dict_path)
            if isinstance(v, dict) and isinstance(v.get("rows"), list):   # 표(여러 행) 박스
                v["rows"] = [{k: ocr_fix.correct(x, labels, dict_path) for k, x in r.items()} for r in v["rows"]]
            return v

    out = {}
    for i, b in enumerate(ordered):
        v = _strip_caption(results[i], b)
        if fix is not None and resolved.get(i) is not None and getattr(resolved[i], "ocr", False) \
                and b.get("mode") not in ("image", "check"):
            v = fix(v)
        out[b["field"]] = v
    return out


_CAPTION = _re.compile(r"[(（]\s*([^()（）]{1,20}?)\s*[)）]")


def _strip_caption(val, box: dict):
    """칸에 인쇄된 안내 괄호를 값에서 뗀다 — '(보명칭) 탄천_신20' → '탄천_신20', '(보코드)' → ''.
    괄호 안 글자가 박스 이름(쪽 접두어 'P2_'·중복 번호 '_2' 제외)이나 라벨과 같을 때만 뗀다 —
    '(주)한국수자원공사' '가곡천(상류)' 같은 값의 괄호는 그대로."""
    if not isinstance(val, str) or ("(" not in val and "（" not in val) or val.startswith(IMG_PREFIX):
        return val
    name = _re.sub(r"_\d+$", "", _re.sub(r"^P\d+_", "", str(box.get("field") or "")))
    names = {normalize_key(name), normalize_key((box.get("anchor") or {}).get("label") or "")} - {""}
    if not names:
        return val
    out = _CAPTION.sub(lambda m: "" if normalize_key(m.group(1)) in names else m.group(0), val)
    return normalize(out) if out != val else val


def field_order(boxes: list[dict]) -> list[str]:
    return [b["field"] for b in sorted(boxes, key=lambda b: b.get("order", 0))]
