"""조사표 → 디지털 입력 양식 자동 고도화.

자동 제안 박스(표 칸마다 하나)를 휴대전화 입력에 맞게 다듬는다. 결과는 박스마다 붙는 box["form"] 사전이고,
박스의 mode·좌표는 그대로 두어 데이터 추출(일괄 처리)과 현장조사표 PDF 채우기에 그대로 쓴다.

  · 고르기 목록 — 칸 안에 '도보 □ 차량 □ …'(그려진 네모) 또는 '□맑음 □흐림'(글자 네모)이 있으면 선택지가 있는
    항목 하나로 묶는다. 네모 자리(marks)를 기억해 두었다가 PDF 를 채울 때 고른 선택지의 네모에 √ 를 찍는다.
    줄 끝의 '기타 [____]' 는 선택지 '기타' + '기타를 고르면 보이는 적기 칸'이 된다.
  · 라벨 칸 걸러내기 — 다른 항목의 라벨이 인쇄된 칸, 자기 이름이 인쇄된 칸(값을 적는 칸이 아님)은 뺀다.
  · 이름 없는 큰 빈칸은 사진, 작은 빈칸은 입력에서 뺀다(skip, 검토 화면에서 다시 넣을 수 있음).
  · 유형 — 일자·날짜 → 날짜, 시각 → 시각, 일시 → 날짜와 시각, 단위 괄호 '(m)' → 단위 표시,
    특이사항·비고처럼 긴 글 → 여러 줄, 날씨 → 자주 쓰는 고르기 목록(직접 입력 가능), 표의 수치 열 → 숫자 칸
  · 필수 — 조사지역·조사일자·조사자처럼 기록을 구분하는 항목. 하나도 없으면 첫 입력 항목.
  · 체크 묶음 — '성장단계_알' '성장단계_새끼' 처럼 이름 앞부분이 같은 연속 체크는 한 무리로 보인다.

box["form"] 키: type(text·number·date·time·datetime·choice·check·image·table) · label · required · options ·
multiple · other · marks · unit · hint · multiline · group · col_types · show_if · skip
"""
from __future__ import annotations

import copy
import re

SQUARE_GLYPHS = "□■☐☑▣◼◻"
_GLYPH_RE = re.compile(f"^[{SQUARE_GLYPHS}]")
_UNIT_RE = re.compile(r"\(\s*(㎡|㎥|㎝|㎜|㎞|cm2|m2|m3|cm|mm|km|m|kg|g|ha|℃|°C|%|개체|마리|개|명|회|분|시간|초)\s*\)\s*$", re.I)
_DATE_RE = re.compile(r"(조사\s*일$|일자$|날짜$|년\s*월\s*일$|조사\s*일자|작성\s*일$)")
_DATETIME_RE = re.compile(r"일시$")
_TIME_RE = re.compile(r"(시각$|(시작|종료|도착|출발|관찰)\s*시간$)")
_LONG_RE = re.compile(r"(특이\s*사항|비고|내용|설명|메모|의견|소견|기타\s*사항|총평)")
_REQUIRED_RE = re.compile(r"^(조사\s*(지역|지점|장소|구간|일자|일|자|원)|지점\s*(명|번호)?|조사자|하천\s*명|지역\s*명?|장소|"
                          r"일자|날짜|조사\s*일시|일시)$")
_MULTI_RE = re.compile(r"(복수|모두|중복)")
_WEATHER_RE = re.compile(r"^(날씨|기상|기상\s*상태|천기)$")
WEATHER = ["맑음", "구름 조금", "구름 많음", "흐림", "비", "눈", "안개"]
_UNNAMED = {"", "칸", "항목", "새 항목"}


def _n(s) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def _labelish(t: str) -> bool:
    """짧은 한글 항목명(라벨) — 숫자로 시작하거나 체크 표시·안내 기호가 있으면 아님."""
    t = (t or "").strip()
    if not t or len(t) > 14 or re.match(r"^[\d(]", t) or not re.search(r"[가-힣]", t):
        return False
    return not any(m in t for m in ("※", "√", "■", "□", "☑", ":"))


def box_label(box: dict) -> str:
    f = box.get("form") or {}
    if str(f.get("label") or "").strip():
        return str(f["label"]).strip()
    anchor = box.get("anchor") or {}
    if box.get("use_anchor") and str(anchor.get("label") or "").strip():
        return str(anchor["label"]).strip()
    return re.sub(r"^P\d+_", "", str(box.get("field") or "").strip()) or "항목"


def _inside(w, b, pad: float = 1.0) -> bool:
    return b["x0"] - pad <= w.cx <= b["x1"] + pad and b["y0"] - pad <= w.cy <= b["y1"] + pad


def printed_text(page, b) -> str:
    """박스 안에 인쇄된 글자(위→아래, 왼→오른쪽)."""
    if page is None:
        return ""
    ws = sorted((w for w in page.words if _inside(w, b)), key=lambda w: (round(w.cy / 4), w.x0))
    return " ".join(w.text for w in ws).strip()


# ---------------------------------------------------------------- 고르기 목록(네모 선택지) 찾기

def _drawn_squares(pdf_path: str, page_no: int) -> list[tuple]:
    """쪽에 그려진 작은 네모(체크 칸) — 같은 자리의 겹친 그림(채움+선)은 하나로."""
    try:
        import fitz
        with fitz.open(pdf_path) as d:
            if page_no >= d.page_count:
                return []
            drawings = d[page_no].get_drawings()
    except Exception:  # noqa: BLE001
        return []
    out: list[tuple] = []
    for dr in drawings:
        r = dr.get("rect")
        if r is None:
            continue
        w, h = r.x1 - r.x0, r.y1 - r.y0
        if 5 <= w <= 22 and 5 <= h <= 22 and abs(w - h) <= 6:
            if not any(abs(r.x0 - q[0]) < 2 and abs(r.y0 - q[1]) < 2 for q in out):
                out.append((r.x0, r.y0, r.x1, r.y1))
    return out


def _wide_rects(pdf_path: str, page_no: int) -> list[tuple]:
    """'기타 [____]' 의 적는 칸처럼 줄 안에 그려진 납작한 사각형."""
    try:
        import fitz
        with fitz.open(pdf_path) as d:
            drawings = d[page_no].get_drawings()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for dr in drawings:
        r = dr.get("rect")
        if r is not None and (r.x1 - r.x0) >= 30 and 8 <= (r.y1 - r.y0) <= 30:
            out.append((r.x0, r.y0, r.x1, r.y1))
    return out


def _same_line(a_cy: float, b_cy: float, h: float) -> bool:
    return abs(a_cy - b_cy) <= max(5.0, h * 0.6)


def _option_marks(page, squares: list[tuple]) -> list[dict]:
    """네모마다 선택지 이름 — 같은 줄에서 네모에 가장 가까운 쪽(왼쪽 '도보 □' 또는 오른쪽 '□ 도보')의 붙은 단어들."""
    words = page.words
    used: set[int] = set()
    marks: list[dict] = []
    for sq in sorted(squares, key=lambda q: (round((q[1] + q[3]) / 8), q[0])):
        cy, h = (sq[1] + sq[3]) / 2, sq[3] - sq[1]
        line = [w for w in words if _same_line(w.cy, cy, h) and not _GLYPH_RE.match(w.text)]
        left = sorted((w for w in line if w.x1 <= sq[0] + 1 and sq[0] - w.x1 < 40), key=lambda w: -w.x1)
        right = sorted((w for w in line if w.x0 >= sq[2] - 1 and w.x0 - sq[2] < 30), key=lambda w: w.x0)
        dl = sq[0] - left[0].x1 if left else 1e9
        dr = right[0].x0 - sq[2] if right else 1e9
        if min(dl, dr) >= 1e9:
            continue
        picked = []
        if dl <= dr:
            prev = sq[0]
            for w in left:                       # 왼쪽으로 붙은 단어('구름 조금 □')
                if prev - w.x1 > (6 if picked else 40) or id(w) in used:
                    break
                picked.insert(0, w)
                prev = w.x0
        else:
            prev = sq[2]
            for w in right:
                if w.x0 - prev > (6 if picked else 30) or id(w) in used:
                    break
                picked.append(w)
                prev = w.x1
        if not picked:
            continue
        used.update(id(w) for w in picked)
        label = " ".join(w.text for w in picked).strip()
        marks.append({"label": label, "x0": round(sq[0], 1), "y0": round(sq[1], 1), "x1": round(sq[2], 1),
                      "y1": round(sq[3], 1), "_words": picked})
    # 글자 네모: '□맑음' 또는 '□' + 다음 단어
    for i, w in enumerate(sorted(words, key=lambda z: (round(z.cy / 4), z.x0))):
        if not _GLYPH_RE.match(w.text):
            continue
        rest = w.text[1:].strip()
        side = w.y1 - w.y0
        picked = []
        if not rest:
            nxt = sorted((z for z in words if z is not w and _same_line(z.cy, w.cy, side) and 0 <= z.x0 - w.x1 < 12
                          and not _GLYPH_RE.match(z.text)), key=lambda z: z.x0)
            if not nxt:
                continue
            rest, picked = nxt[0].text.strip(), [nxt[0]]
        rest = re.split(f"[{SQUARE_GLYPHS}]", rest)[0].strip()
        if not rest:
            continue
        marks.append({"label": rest, "x0": round(w.x0, 1), "y0": round(w.y0, 1), "x1": round(w.x0 + side, 1),
                      "y1": round(w.y1, 1), "glyph": True, "_words": [w] + picked})   # 글자 네모 — PDF 에서 덮지 않는다
    return marks


def detect_choices(pdf_path: str, page, cells: list | None = None) -> list[dict]:
    """쪽의 고르기 목록들 → [{label, cell(rect), options, marks, other, other_rect, words}]

    선택지는 같은 표 칸(없으면 같은 줄)에 2개 이상 모여 있어야 한다. 이름은 왼쪽 라벨 칸, 없으면 줄 앞의 라벨 글자."""
    squares = _drawn_squares(pdf_path, page.page_no)
    marks = _option_marks(page, squares)
    if len(marks) < 2:
        return []
    if cells is None:
        try:
            from core.pdf_pipeline import page_cells
            cells = page_cells(pdf_path, page.page_no, page)
        except Exception:  # noqa: BLE001
            cells = []

    def cell_of(m):
        cx, cy = (m["x0"] + m["x1"]) / 2, (m["y0"] + m["y1"]) / 2
        inside = [c for c in cells if c.x0 - 1 <= cx <= c.x1 + 1 and c.y0 - 1 <= cy <= c.y1 + 1]
        return min(inside, key=lambda c: (c.x1 - c.x0) * (c.y1 - c.y0)) if inside else None

    groups: dict = {}
    for m in marks:
        c = cell_of(m)
        key = ("c", round(c.x0), round(c.y0)) if c is not None else ("r", round((m["y0"] + m["y1"]) / 12))
        groups.setdefault(key, {"cell": c, "marks": []})["marks"].append(m)
    # 선택지마다 칸이 따로 잡힌 표(작성 예시 등) — 혼자인 선택지는 같은 줄끼리 다시 묶는다
    for key in [k for k, g in groups.items() if k[0] == "c" and len(g["marks"]) == 1]:
        m = groups.pop(key)["marks"][0]
        groups.setdefault(("r", round((m["y0"] + m["y1"]) / 12)), {"cell": None, "marks": []})["marks"].append(m)
    out = []
    wide = None
    for g in groups.values():
        ms = sorted(g["marks"], key=lambda m: (round(m["y0"] / 6), m["x0"]))
        if len(ms) < 2:
            continue
        c = g["cell"]
        if c is not None:
            region = {"x0": c.x0, "y0": c.y0, "x1": c.x1, "y1": c.y1}
        else:
            xs = [m["x0"] for m in ms] + [w.x0 for m in ms for w in m["_words"]]
            xe = [m["x1"] for m in ms] + [w.x1 for m in ms for w in m["_words"]]
            region = {"x0": min(xs) - 2, "y0": min(m["y0"] for m in ms) - 2, "x1": max(xe) + 2, "y1": max(m["y1"] for m in ms) + 2}
        used = {id(w) for m in ms for w in m["_words"]}
        # 이름: 왼쪽 라벨 칸 → 같은 칸 안 첫 선택지 앞의 라벨 글자 → 없으면 '선택'
        label = ""
        if c is not None:
            lefts = [d for d in cells if d is not c and abs(d.x1 - c.x0) < 4
                     and min(d.y1, c.y1) - max(d.y0, c.y0) > 0.5 * min(d.y1 - d.y0, c.y1 - c.y0)]
            if lefts and _labelish(max(lefts, key=lambda d: d.x1).text):
                label = re.sub(r"\s+", " ", max(lefts, key=lambda d: d.x1).text).strip()
        first = ms[0]
        if not label:
            fx = min([first["x0"]] + [w.x0 for w in first["_words"]])
            before = sorted((w for w in page.words if id(w) not in used and _same_line(w.cy, (first["y0"] + first["y1"]) / 2, 10)
                             and w.x1 <= fx + 1 and w.x0 >= region["x0"] - (0 if c is not None else 160)), key=lambda w: w.x0)
            txt = " ".join(w.text for w in before).strip().rstrip(":：").strip()
            if _labelish(txt):
                label = txt
                if c is None:
                    region["x0"] = min(region["x0"], before[0].x0 - 2)
            used.update(id(w) for w in before)
        # 줄 끝의 '기타 [____]' — 네모 없는 마지막 라벨 + 오른쪽 적는 칸
        other, other_rect = "", None
        last = ms[-1]
        lx = max([last["x1"]] + [w.x1 for w in last["_words"]])
        tail = sorted((w for w in page.words if id(w) not in used and _same_line(w.cy, (last["y0"] + last["y1"]) / 2, 10)
                       and w.x0 >= lx - 1 and w.x1 <= region["x1"] + 1), key=lambda w: w.x0)
        other_mark = None
        if tail and _labelish(tail[0].text) and len(tail) <= 2:
            other = tail[0].text.strip()
            t0 = tail[0]           # 네모가 없는 선택지 — PDF 에는 글자에 동그라미
            other_mark = {"label": other, "x0": round(t0.x0, 1), "y0": round(t0.y0, 1), "x1": round(t0.x1, 1),
                          "y1": round(t0.y1, 1), "circle": True}
            if wide is None:
                wide = _wide_rects(pdf_path, page.page_no)
            # 적는 칸은 '기타' 바로 오른쪽 — 표 선이 그 칸을 옆 칸으로 나누어도(칸 밖이어도) 찾는다
            cand = [r for r in wide if 0 <= r[0] - tail[0].x1 + 2 < 30 and _same_line((r[1] + r[3]) / 2, tail[0].cy, 12)]
            if cand:
                r = min(cand, key=lambda r: r[0])
                other_rect = {"x0": round(r[0], 1), "y0": round(r[1], 1), "x1": round(r[2], 1), "y1": round(r[3], 1)}
            elif region["x1"] - tail[0].x1 < 30:
                other_rect = None              # 적을 자리가 없다 — 선택지 '기타'만
            else:
                other_rect = {"x0": round(tail[0].x1 + 2, 1), "y0": round(tail[0].y0 - 2, 1),
                              "x1": round(region["x1"] - 2, 1), "y1": round(tail[0].y1 + 2, 1)}
        out.append({"label": label, "region": {k: round(v, 1) for k, v in region.items()},
                    "options": [m["label"] for m in ms] + ([other] if other else []),
                    "marks": [{k: m[k] for k in ("label", "x0", "y0", "x1", "y1", "glyph") if k in m} for m in ms]
                             + ([other_mark] if other_mark else []),
                    "other": other, "other_rect": other_rect, "page": page.page_no})
    return out


# ---------------------------------------------------------------- 항목 하나의 유형·필수 추론(라벨만 보고)

def infer_field(box: dict, printed: str = "") -> dict:
    """box["form"] 에 비어 있는 값만 채운다(사람이 정한 값은 그대로). 반환: box["form"]."""
    f = box.setdefault("form", {})
    mode = box.get("mode") or "text"
    label = box_label(box)
    if mode == "title":
        return f
    if mode == "table":
        if "col_types" not in f:
            from core.numeric import looks_numeric_field
            cols = [str(c) for c in (box.get("columns") or [])]
            f["col_types"] = {c: "number" for c in cols if looks_numeric_field(c)}
        return f
    if mode in ("image", "check"):
        if mode == "check" and "group" not in f:
            m = re.match(r"^(.+?)_(.+)$", re.sub(r"^P\d+_", "", str(box.get("field") or "")))
            if m:
                f["group"] = m.group(1)
                f.setdefault("label", m.group(2))
        return f
    if "type" not in f:
        if mode == "number":
            f["type"] = "number"
        elif _DATETIME_RE.search(_n(label)):
            f["type"] = "datetime"
        elif _DATE_RE.search(_n(label)):
            f["type"] = "date"
        elif _TIME_RE.search(_n(label)):
            f["type"] = "time"
        elif _WEATHER_RE.match(label.strip()) and not f.get("options"):
            f["type"], f["options"], f["other"] = "choice", list(WEATHER), "직접 입력"
        else:
            f["type"] = "text"
    if "unit" not in f:
        m = _UNIT_RE.search(label)
        if m:
            f["unit"] = m.group(1)
    if "multiline" not in f and f.get("type") == "text":
        tall = (float(box.get("y1", 0)) - float(box.get("y0", 0))) >= 45
        f["multiline"] = bool(_LONG_RE.search(label) or tall)
    if f.get("type") == "choice" and "multiple" not in f:
        f["multiple"] = bool(_MULTI_RE.search(label + " " + printed))
    if "required" not in f:
        f["required"] = bool(_REQUIRED_RE.match(label.strip()))
    return f


def ensure_required(boxes: list[dict]) -> None:
    """필수 항목이 하나도 없으면 첫 글·날짜 입력 항목을 필수로(빈 기록이 쌓이지 않게)."""
    live = [b for b in boxes if not (b.get("form") or {}).get("skip") and (b.get("mode") or "text") not in ("title",)]
    if any((b.get("form") or {}).get("required") for b in live):
        return
    for b in sorted(live, key=lambda z: z.get("order", 0)):
        f = b.get("form") or {}
        if (b.get("mode") or "text") in ("text", "bold", "number") and f.get("type") in ("text", "date", "number", "choice"):
            f["required"] = True
            return


def enrich_light(boxes: list[dict]) -> list[dict]:
    """사람이 다듬은 템플릿용 — 박스 구성은 그대로 두고 유형·필수만 채운다(이미 form 이 있으면 그 값 우선).
    필수는 기록을 구분하는 라벨(조사지역·조사일자…)에만 — '첫 항목 필수'(ensure_required)는 자동으로 만든 양식에만 쓴다."""
    out = copy.deepcopy(boxes)
    for b in out:
        infer_field(b)
    return out


# ---------------------------------------------------------------- 자동 제안 박스 → 입력 양식(구성까지 다듬기)

def _center_in(b: dict, r: dict, pad: float = 1.5) -> bool:
    cx, cy = (float(b["x0"]) + float(b["x1"])) / 2, (float(b["y0"]) + float(b["y1"])) / 2
    return r["x0"] - pad <= cx <= r["x1"] + pad and r["y0"] - pad <= cy <= r["y1"] + pad


def _caption_above(page, b: dict) -> str:
    """칸 바로 위(표 밖)의 짧은 제목 — '현장 사진'."""
    ws = sorted((w for w in page.words if 0 <= b["y0"] - w.y1 <= 30 and w.x1 > b["x0"] - 2 and w.x0 < b["x1"]),
                key=lambda w: (-w.y1, w.x0))
    if not ws:
        return ""
    line = [w for w in ws if abs(w.cy - ws[0].cy) < 3]
    txt = " ".join(w.text for w in sorted(line, key=lambda w: w.x0)).strip()
    return txt if _labelish(txt) else ""


def auto_form(boxes: list[dict], doc, pdf_path: str) -> dict:
    """자동 제안 박스 + 문서 → {boxes, title, choices, dropped} — 휴대전화 입력 양식으로 다듬은 박스."""
    boxes = copy.deepcopy(boxes)
    pages = {p.page_no: p for p in doc.pages}
    title = ""
    for b in boxes:
        page = pages.get(int(b.get("page", 0)))
        if b.get("mode") == "title":
            t = printed_text(page, b)
            if t:
                b.setdefault("form", {})["label"] = t          # 휴대전화 화면의 쪽 머리글
                title = title or t
        elif b.get("mode") == "table" and re.sub(r"^P\d+_", "", str(b.get("field") or "")) in ("표", "") and page is not None:
            cap = _caption_above(page, b)                       # '관찰 기록' 처럼 표 위의 제목을 이름으로
            if cap:
                b["field"] = cap
                b.setdefault("form", {})["label"] = cap
    # ① 고르기 목록
    choices: list[dict] = []
    for p in doc.pages:
        try:
            choices.extend(detect_choices(pdf_path, p))
        except Exception:  # noqa: BLE001
            continue
    group_labels: set[str] = set()
    new_boxes: list[dict] = []
    pairs: list[tuple] = []          # (고르기 박스, '기타 내용' 박스의 new_boxes 위치) — 이름을 유일하게 한 뒤 show_if 를 다시 잇는다
    for g in choices:
        reg = g["region"]
        inside = [b for b in boxes if int(b.get("page", 0)) == g["page"] and b.get("mode") not in ("title", "table")
                  and (_center_in(b, reg) or (g["other_rect"] and _center_in(b, g["other_rect"])))]
        label = g["label"]
        if not label:      # 칸 이름을 못 찾으면 그 칸 박스의 라벨(앵커)
            label = next((str((b.get("anchor") or {}).get("label") or "") for b in inside if (b.get("anchor") or {}).get("label")), "") or "선택"
        boxes = [b for b in boxes if not any(b is x for x in inside)]
        group_labels.add(_n(label))
        nb = {"field": label, "page": g["page"], **reg, "mode": "text", "use_anchor": False, "suggested": True,
              "anchor": {"label": label, "relation": "right"} if g["label"] else None,
              "form": {"type": "choice", "label": label, "options": g["options"], "marks": g["marks"],
                       "multiple": False, "required": False}}
        if g["other"]:
            nb["form"]["other_option"] = g["other"]
        new_boxes.append(nb)
        if g["other"] and g["other_rect"]:
            pairs.append((nb, len(new_boxes)))
            new_boxes.append({"field": f"{label}_{g['other']}", "page": g["page"], **g["other_rect"], "mode": "text",
                              "use_anchor": False, "suggested": True, "anchor": None,
                              "form": {"type": "text", "label": f"{label} — {g['other']} 내용", "required": False,
                                       "multiline": False,
                                       "hint": f"'{g['other']}'를 고른 경우 적어 주세요",
                                       "show_if": {"field": label, "value": g["other"]}}})
    # ② 라벨이 인쇄된 칸 걸러내기
    labels = {_n((b.get("anchor") or {}).get("label")) for b in boxes if (b.get("anchor") or {}).get("label")}
    labels |= group_labels
    labels.discard("")
    dropped: list[str] = []
    kept: list[dict] = []
    for b in boxes:
        mode = b.get("mode") or "text"
        page = pages.get(int(b.get("page", 0)))
        txt = printed_text(page, b) if page is not None and mode not in ("title", "table", "image") else ""
        if txt and _labelish(txt) and (_n(txt) in labels or _n(txt) == _n(b.get("field"))):
            dropped.append(f"{b.get('field')} ({txt})")
            continue
        name = re.sub(r"^P\d+_", "", str(b.get("field") or "")).strip()
        if mode in ("text", "number", "bold") and name in _UNNAMED and not txt:
            w, h = float(b["x1"]) - float(b["x0"]), float(b["y1"]) - float(b["y0"])
            if w >= 80 and h >= 80 and page is not None:          # 이름 없는 큰 빈칸 = 사진 칸
                cap = _caption_above(page, b) or "사진"
                b["mode"], b["field"] = "image", cap
                b.setdefault("form", {})["label"] = cap
            else:
                b.setdefault("form", {})["skip"] = True
        b["_printed"] = txt
        kept.append(b)
    boxes = kept + new_boxes
    # ③ 유형·필수
    for b in boxes:
        infer_field(b, b.pop("_printed", ""))
    boxes.sort(key=lambda b: (int(b.get("page", 0)), float(b.get("y0", 0)), float(b.get("x0", 0))))
    for i, b in enumerate(boxes, start=1):
        b["order"] = i
    # 박스 이름 유일하게(두 번째부터 '이름 (2)' — forms.dedup_boxes 와 같은 규칙) → 조건 항목이 엉뚱한 질문을 가리키지 않게
    seen: dict[str, int] = {}
    for b in boxes:
        f = str(b.get("field") or "항목").strip() or "항목"
        if f in seen:
            seen[f] += 1
            b["field"] = f"{f} ({seen[f]})"
        else:
            seen[f] = 1
    for choice_box, idx in pairs:
        new_boxes[idx]["form"]["show_if"]["field"] = choice_box["field"]
    ensure_required(boxes)
    return {"boxes": boxes, "title": title, "choices": len(choices), "dropped": dropped}


# ---------------------------------------------------------------- 양식 정의(휴대전화 페이지)로 옮길 값

_TYPES = {"text", "number", "date", "time", "datetime", "choice", "check", "image", "table", "title"}


def definition_attrs(box: dict, base_type: str) -> dict:
    """box["form"] → 양식 정의 항목에 더할 값(검사·정리). skip 이면 None 대신 {'skip': True}."""
    f = box.get("form") or {}
    if f.get("skip"):
        return {"skip": True}
    out: dict = {}
    t = str(f.get("type") or base_type)
    if base_type in ("image", "table", "title", "check"):
        t = base_type                                    # 박스 유형이 정하는 것은 바꾸지 않는다
    out["type"] = t if t in _TYPES else base_type
    if str(f.get("label") or "").strip():
        out["label"] = str(f["label"]).strip()[:60]
    if f.get("required") and out["type"] not in ("title", "check"):
        out["required"] = True
    if out["type"] == "choice":
        opts = [str(o).strip()[:40] for o in (f.get("options") or []) if str(o).strip()]
        opts = list(dict.fromkeys(opts))[:40]
        if len(opts) < 1:
            out["type"] = "text"
        else:
            out["options"] = opts
            out["multiple"] = bool(f.get("multiple"))
            if str(f.get("other") or "").strip():
                out["other"] = str(f["other"]).strip()[:20]
            if f.get("marks"):
                out["inline"] = True        # 종이에 '도보 □ 차량 □' 로 인쇄된 선택지 — 양식 모양에서도 그렇게
    for k in ("unit", "hint", "group"):
        if str(f.get(k) or "").strip():
            out[k] = str(f[k]).strip()[:60]
    if "multiline" in f and out["type"] == "text":      # 정해 두지 않으면 휴대전화 화면이 이름 길이로 판단
        out["multiline"] = bool(f["multiline"])
    if out["type"] == "table" and isinstance(f.get("col_types"), dict):
        ct = {str(k): "number" for k, v in f["col_types"].items() if v == "number"}
        if ct:
            out["col_types"] = ct
    si = f.get("show_if")
    if isinstance(si, dict) and si.get("field") and si.get("value"):
        out["show_if"] = {"field": str(si["field"]), "value": str(si["value"])}
    return out
