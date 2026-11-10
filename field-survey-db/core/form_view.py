"""디지털 입력 양식의 '조사표 보며 입력' — 종이 조사표 그림 + 입력 칸 자리.

휴대전화 입력 화면은 양식 쪽 그림(축소판, 핀치 줌)을 보여 주고, 칸을 누르면 아래 입력 창에서 그 항목을 쓴다.
여기서는 이 PC 의 템플릿(양식 PDF + 박스)으로
  · 쪽 그림(PNG, 32색 · 가로 1240px — 한 쪽 수십 KB)을 만들고
      작성 예시 양식이면 입력 칸 안에 인쇄된 예시 값·√·사진을 흰색으로 덮는다(입력 값과 섞여 보이지 않게)
      — 칸 전체가 아니라 '값 같은 단어'만 하나씩 덮는다. 박스가 라벨 칸에 잘못 놓여도 라벨·그림이 사라지지 않게
        라벨(박스 이름·앵커·열 머리글·선택지와 같은 글자), '※ …'·'- …' 안내 줄, '(웅덩이, 펌프)' 같은 예시 괄호,
        '라벨 :' 앞부분, 단위('( cm)' 'mm' '년 월 일'), 옅은 회색 글자는 남기고, 그림·사진은 사진 칸 안에서만 덮는다.
        예시로 칠해 둔 글자 네모(■ ☑ ▣)는 같은 크기의 빈 네모로 바꾼다.
  · 양식 정의에 넣을 칸 자리 view 를 만든다(쪽 크기에 대한 비율 0~1 — 그림 크기와 무관)
      view = {pages: [{page, w, h}], items: {key: {p, r:[x0,y0,x1,y1], cells?:{rows:[[y0,y1]], cols:[[x0,x1]]}, marks?:[{label, r, circle?}]}}}
그림은 웹(양식마다 Durable Object)에 따로 올라가고, 휴대전화는 한 번 받아 브라우저에 보관한다.
"""
from __future__ import annotations

import io
import re

PAGE_PX = 1240          # 쪽 그림 가로 픽셀(A4 약 150dpi) — 확대해도 글자가 읽히고 한 쪽 수십 KB
COLORS = 32             # 팔레트 PNG 색 수 — 양식(선·글자·옅은 칸 색)은 32색이면 원본과 구별이 안 된다
MAX_PAGES = 30          # 이보다 쪽이 많으면 그림 없이 목록 입력만
_MARKS = set("√✓✔VvOo○●■☑▣◼◉")
_FILLED = set("■☑▣◼")   # 예시로 '고른' 글자 네모 — 빈 네모(□)로 바꿔 그린다
_PUNCT = "()[]（）{}<>:：/~,.·・;'\"-–−_|+=*"
_UNIT_WORD = re.compile(r"^[\s()\[\]（）:：/~,.·\-]*(㎡|㎥|㎝|㎜|㎞|cm2|m2|m3|cm|mm|km|m|kg|g|ha|℃|°C|°|%|"
                        r"개체|마리|개|명|회|분|시간|초|년|월|일|시)?[\s()\[\]（）:：/~,.·\-]*$", re.I)
_NUM_HEAD = re.compile(r"^([(\[（]*)(\d[\d.,:\-~/°˚′″'\"]*)(.*)$")
_COLON = re.compile(r"^([:：]|[^\d:：]*[가-힣A-Za-z)）][^\d:：]*[:：])")     # 쌍점 하나 또는 '라벨:' 로 시작
_SQUARES = "□■☐☑▣◼◻"


def _nr(x0, y0, x1, y1, w, h) -> list[float]:
    return [round(max(0.0, min(1.0, x0 / w)), 4), round(max(0.0, min(1.0, y0 / h)), 4),
            round(max(0.0, min(1.0, x1 / w)), 4), round(max(0.0, min(1.0, y1 / h)), 4)]


def _key(s) -> str:
    """이름 비교용 — 'P1_' 접두어·'(2)' 같은 중복 번호·빈칸을 뗀다."""
    t = re.sub(r"^P\d+_", "", str(s or "").strip())
    t = re.sub(r"\s*\(\d+\)$", "", t)
    return re.sub(r"\s+", "", t)


def static_names(boxes: list[dict], definition: dict | None = None) -> set[str]:
    """양식에 인쇄된 라벨로 볼 글자 — 박스 이름·라벨·앵커 라벨·표 열 머리글·√ 자리 이름(선택지)."""
    out: set[str] = set()
    for b in boxes:
        f = b.get("form") or {}
        for t in (b.get("field"), f.get("label"), (b.get("anchor") or {}).get("label"),
                  *(b.get("columns") or []), *[m.get("label") for m in (f.get("marks") or []) if isinstance(m, dict)]):
            for part in re.split(r"_|—", str(t or "")):
                k = _key(part)
                if k:
                    out.add(k)
    for fd in (definition or {}).get("fields", []):
        for t in (fd.get("label"), *(fd.get("columns") or [])):
            k = _key(t)
            if k:
                out.add(k)
    return out


def _page_words(page) -> list[list[dict]]:
    """쪽의 단어를 줄별로 — 빈칸이나 벌어진 글자 사이(다른 칸)에서 끊고, 글자마다 자리·글자 색을 둔다.
    단어 = {text, chars:[(글자, (x0,y0,x1,y1))], rect, gray}"""
    import fitz
    lines: list[list[dict]] = []
    for b in page.get_text("rawdict").get("blocks", []):
        for ln in b.get("lines", []):
            line: list[dict] = []
            cur = None
            for s in ln.get("spans", []):
                col = int(s.get("color", 0) or 0) & 0xFFFFFF
                r_, g_, b_ = col >> 16, (col >> 8) & 255, col & 255
                gray = min(r_, g_, b_) >= 150 and max(r_, g_, b_) - min(r_, g_, b_) <= 40   # 옅은 회색 안내 글자
                size = float(s.get("size", 10) or 10)
                for ch in s.get("chars", []):
                    c = ch.get("c", "")
                    if not c.strip():
                        cur = None
                        continue
                    bb = tuple(ch["bbox"])
                    if cur is not None and (bb[0] - cur["chars"][-1][1][2] > size * 0.4 or gray != cur["gray"]):
                        cur = None
                    if cur is None:
                        cur = {"chars": [], "gray": gray}
                        line.append(cur)
                    cur["chars"].append((c, bb))
            for w in line:
                w["text"] = "".join(c for c, _ in w["chars"])
                w["rect"] = fitz.Rect(min(bb[0] for _, bb in w["chars"]), min(bb[1] for _, bb in w["chars"]),
                                      max(bb[2] for _, bb in w["chars"]), max(bb[3] for _, bb in w["chars"]))
            if line:
                lines.append(line)
    return lines


def _label_word(t: str, names: set[str]) -> bool:
    """라벨 글자인가 — 박스 이름·앵커 등과 같거나 그 안에 든 글자(숫자만인 값은 아님)."""
    k = re.sub(r"\s+", "", t).strip(_PUNCT)
    if not k:
        return True                                   # 괄호·쌍점 같은 부호만
    if not re.search(r"[가-힣A-Za-z]", k):
        return False
    if k in names:
        return True
    return len(k) >= 2 and bool(re.search(r"[가-힣]", k)) and any(k in n for n in names)


def _word_roles(line: list[dict], names: set[str], local: set[str]) -> list[str]:
    """줄의 단어마다 'keep'(라벨·안내·단위) / 'value'(덮음) / 'part'(앞부분 라벨·뒷부분 값 — 값만 덮음)."""
    text = " ".join(w["text"] for w in line).strip()
    roles = ["value"] * len(line)
    if text.startswith(("※", "-", "–", "−")) or (re.fullmatch(r"[(（].*[)）]", text) and not re.search(r"\d", text)):
        return ["keep"] * len(line)                   # '※ …'·'- …' 안내 줄, '(웅덩이, 펌프)' 같은 예시 괄호
    colon = [i for i, w in enumerate(line) if _COLON.match(w["text"])]      # '17:20' 같은 시각의 쌍점은 아님
    if colon:                                         # '라벨 : 값' — 첫 쌍점 앞은 라벨, 뒤 쌍점 바로 앞의 한글 낱말도 라벨
        for i in range(colon[0]):
            roles[i] = "keep"
        for k in colon[1:]:
            j = k - 1
            while j >= 0 and j not in colon and re.fullmatch(r"[가-힣()（）]+", line[j]["text"]):
                roles[j] = "keep"
                j -= 1
    for i, w in enumerate(line):
        t = w["text"]
        if roles[i] == "keep":
            continue
        nxt = line[i + 1]["text"] if i + 1 < len(line) else ""
        if (w["gray"] or _UNIT_WORD.match(t) or _label_word(t, names) or re.sub(r"\s+", "", t).strip(_PUNCT) in local
                or (re.fullmatch(r"[(（][가-힣\s,·]+[)）]?", t))                    # '(보명칭)' '(눈)' 같은 괄호 안내
                or (re.fullmatch(r"[가-힣]+", t) and nxt.startswith(("(", "（")))):  # '유 (  )' '비 (눈)' 인쇄된 선택지
            roles[i] = "keep"
        elif i in colon or _NUM_HEAD.match(t):
            roles[i] = "part"                         # '개체수:4' → '4', '27.0㎜)' → '27.0' 만
    for i in range(1, len(line) - 1):                 # '청취 및 기타' — 라벨 사이의 한 글자
        if roles[i] == "value" and re.fullmatch(r"[가-힣]", line[i]["text"]) and roles[i - 1] == roles[i + 1] == "keep":
            roles[i] = "keep"
    # 값 낱말이 라벨처럼 보이는 낱말보다 많은 줄은 작성된 문장('5월 8일 사전 조사, 둥지 관찰 …') — 통째로 덮는다
    n_val = roles.count("value")
    n_lab = sum(1 for w, r in zip(line, roles) if r == "keep" and re.search(r"[가-힣]", w["text"]) and not _UNIT_WORD.match(w["text"]))
    if n_val >= 2 and n_val >= n_lab and not colon:
        return ["value"] * len(line)
    return roles


def _value_chars(t: str) -> list[int]:
    """'part' 단어에서 덮을 글자 위치 — '개체수:4' → '4', '27.0㎜)' → '27.0', '(15' → '15'."""
    m = _COLON.match(t)
    if m:
        rest = t[m.end():]
        return [] if _UNIT_WORD.match(rest) else list(range(m.end(), len(t)))
    m = _NUM_HEAD.match(t)
    if m:
        a, b = len(m.group(1)), len(m.group(1)) + len(m.group(2))
        return list(range(a, b)) if _UNIT_WORD.match(m.group(3)) else list(range(a, len(t)))
    return list(range(len(t)))


def _unfill_glyph(page, bb) -> None:
    """칠해진 글자 네모(■ 등) → 흰색으로 덮고 같은 크기의 빈 네모."""
    import fitz
    r = fitz.Rect(bb)
    sq = None
    try:
        z = 6
        pix = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=r, alpha=False, colorspace=fitz.csGRAY)
        dark = [(i % pix.width, i // pix.width) for i, v in enumerate(pix.samples) if v < 110]
        if dark:
            xs, ys = [p[0] for p in dark], [p[1] for p in dark]
            sq = fitz.Rect(r.x0 + min(xs) / z, r.y0 + min(ys) / z, r.x0 + (max(xs) + 1) / z, r.y0 + (max(ys) + 1) / z)
    except Exception:  # noqa: BLE001
        sq = None
    if sq is None or sq.width < 2 or sq.height < 2:
        side = min(r.width, r.height) * 0.75
        sq = fitz.Rect(r.x0 + (r.width - side) / 2, r.y0 + (r.height - side) / 2,
                       r.x0 + (r.width + side) / 2, r.y0 + (r.height + side) / 2)
    page.draw_rect(fitz.Rect(r.x0 - 0.3, r.y0, r.x1 + 0.3, r.y1), color=None, fill=(1, 1, 1), overlay=True)
    lw = max(0.35, sq.width * 0.06)
    page.draw_rect(fitz.Rect(sq.x0 + lw / 2, sq.y0 + lw / 2, sq.x1 - lw / 2, sq.y1 - lw / 2),
                   color=(0, 0, 0), width=lw, overlay=True)


_CHECKS = set("√✓✔")


def _cover_marks(page, lines: list[list[dict]], area, chars=None) -> None:
    """칸(area) 안의 √·V·O 같은 표시 글자만 흰색으로 — 인쇄된 라벨은 남긴다(체크 칸, 묶은 칸의 고르기 자리)."""
    import fitz
    chars = chars or _MARKS
    for ln in lines:
        for w in ln:
            t = w["text"]
            if t and set(t) <= chars and area.contains(fitz.Point((w["rect"].x0 + w["rect"].x1) / 2, (w["rect"].y0 + w["rect"].y1) / 2)):
                page.draw_rect(fitz.Rect(w["rect"].x0 - 0.5, w["rect"].y0 - 0.5, w["rect"].x1 + 0.5, w["rect"].y1 + 0.5),
                               color=None, fill=(1, 1, 1), overlay=True)


def _cover_words(page, lines: list[list[dict]], area, names: set[str], local: set[str] = frozenset()) -> None:
    """칸(area) 안의 '값 같은 단어'만 흰색으로 — 칸 선이 지워지지 않게 칸 안쪽으로 자른다."""
    import fitz
    inset = fitz.Rect(area.x0 + 1.0, area.y0 + 1.0, area.x1 - 1.0, area.y1 - 1.0)
    if inset.is_empty:
        return
    for line in lines:
        inside = [i for i, w in enumerate(line) if area.contains(fitz.Point((w["rect"].x0 + w["rect"].x1) / 2,
                                                                             (w["rect"].y0 + w["rect"].y1) / 2))]
        if not inside:
            continue
        sub = [line[i] for i in inside]
        for w, role in zip(sub, _word_roles(sub, names, local)):
            if w["text"][0] in _SQUARES:               # '■수직형' — 인쇄된 선택지, 칠한 네모만 빈 네모로
                if w["text"][0] in _FILLED:
                    _unfill_glyph(page, w["chars"][0][1])
                continue
            if role == "keep":
                continue
            idx = range(len(w["chars"])) if role == "value" else _value_chars(w["text"])
            for i in idx:
                if i >= len(w["chars"]):
                    continue
                c, bb = w["chars"][i]
                if c in _FILLED:
                    _unfill_glyph(page, bb)
                    continue
                py = (bb[3] - bb[1]) * 0.18              # 글꼴에 따라 글자 획이 글자 상자 위아래로 조금 나온다
                cr = fitz.Rect(bb[0] - 0.6, bb[1] - py, bb[2] + 0.6, bb[3] + py) & inset
                if not cr.is_empty:
                    page.draw_rect(cr, color=None, fill=(1, 1, 1), overlay=True)


def _blank_examples(page, pdf_path: str, pno: int, boxes: list[dict], names: set[str] | None = None) -> None:
    """작성 예시 양식이면 입력 칸 안의 예시 값·√·사진을 덮는다(빈 양식이면 덮을 것이 없어 그대로).
    names: 라벨로 남길 글자(static_names) — 주지 않으면 이 박스들로 만든다."""
    import fitz
    from core.form_fill import _clear, _table_grid
    lines = _page_words(page)
    names = static_names(boxes) if names is None else names

    def glyphs_in(rect):
        return [bb for ln in lines for w in ln for c, bb in w["chars"]
                if c in _FILLED and rect.contains(fitz.Point((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2))]

    for b in boxes:
        mode = b.get("mode") or "text"
        if mode == "title":
            continue
        try:                                         # 박스 하나가 이상해도 나머지 칸은 덮는다
            r = fitz.Rect(float(b["x0"]), float(b["y0"]), float(b["x1"]), float(b["y1"]))
            f = b.get("form") or {}
            marks = f.get("marks") or []
            if marks:                                # 고르기 목록 — 그려진 네모(또는 √ 칸) 안의 √ 만, 칠한 글자 네모는 빈 네모로
                for m in marks:
                    if m.get("text"):                    # 묶음의 글 칸 — 그 칸의 박스가 글 칸으로 덮는다
                        continue
                    mr = fitz.Rect(float(m["x0"]), float(m["y0"]), float(m["x1"]), float(m["y1"]))
                    if m.get("cell"):                    # 묶은 칸 전체가 자리 — 인쇄된 라벨은 두고 예시 표시만(칠한 네모는 빈 네모로)
                        from core.form_fill import _check_square
                        sq = _check_square(page, mr)     # 인쇄된 네모가 있으면 그 안의 표시, 없으면 √ 만(O·X 라벨 칸을 지우지 않게)
                        if sq is not None:
                            _cover_marks(page, lines, fitz.Rect(sq.x0 - 1, sq.y0 - 1, sq.x1 + 1, sq.y1 + 1))
                        else:
                            _cover_marks(page, lines, mr, _CHECKS)
                        for bb in glyphs_in(mr):
                            _unfill_glyph(page, bb)
                    elif m.get("glyph"):
                        for bb in glyphs_in(fitz.Rect(mr.x0 - 1, mr.y0 - 1, mr.x1 + 1, mr.y1 + 1))[:1]:
                            _unfill_glyph(page, bb)
                    elif not m.get("circle"):
                        _clear(page, mr)
                if not any(isinstance(m, dict) and m.get("cell") for m in marks):   # 묶은 칸은 칸 사이(다른 칸)까지 덮지 않게
                    _cover_words(page, lines, r, names)     # 선택지 이름(=라벨)은 남기고 '(순서: 1 )' 의 1 같은 값만
            elif mode == "check":                    # 체크 — 라벨은 두고 √ 같은 표시 글자만(칠한 네모는 빈 네모로)
                _cover_marks(page, lines, r)
                for bb in glyphs_in(r):
                    _unfill_glyph(page, bb)
            elif mode == "table":                    # 표 — 머리글 아래 데이터 칸의 값 단어
                for row in _table_grid(pdf_path, pno, r, int(b.get("header_rows", 1) or 1)):
                    for cell in row:
                        _cover_words(page, lines, cell, names)
            elif mode == "image":                    # 사진 칸 — 예시 사진·글자를 통째로(그림을 덮는 곳은 여기뿐)
                _clear(page, r, photo=True)
            else:
                # 박스에 딸린 선택지(날씨 목록 등)가 칸 안에 둘 이상 인쇄돼 있으면 '맑음 / 흐림 / 비' 인쇄 목록 — 남긴다
                opts = {_key(o) for o in (f.get("options") or []) if _key(o)}
                local = opts if sum(1 for ln in lines for w in ln if _key(w["text"]) in opts
                                    and r.contains(fitz.Point((w["rect"].x0 + w["rect"].x1) / 2,
                                                              (w["rect"].y0 + w["rect"].y1) / 2))) >= 2 else set()
                _cover_words(page, lines, r, names, local)
        except (KeyError, TypeError, ValueError, RuntimeError):
            continue


MAX_BYTES = 1700 * 1024   # 웹이 받는 쪽 그림 한 장 한도(worker MAX_PAGE_BYTES 1800KB 보다 조금 작게)


def _png(pix, colors: int = COLORS) -> bytes:
    from PIL import Image
    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    q = im.quantize(colors=colors, method=Image.Quantize.MEDIANCUT)
    buf = io.BytesIO()
    q.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _page_png(page) -> bytes | None:
    """쪽 그림 — 사진이 많은 스캔 쪽처럼 너무 크면 색 수·크기를 줄여 다시, 그래도 크면 None(목록 입력)."""
    import fitz
    for width, colors in ((PAGE_PX, COLORS), (PAGE_PX, 16), (1000, 16), (840, 12)):
        z = width / page.rect.width
        data = _png(page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False), colors)
        if len(data) <= MAX_BYTES:
            return data
    return None


def _table_cells(pdf_path: str, pno: int, b: dict, w: float, h: float, ncols: int) -> dict | None:
    """표 박스의 데이터 칸 격자(머리글 아래 줄들 × 열) — 칸 선이 없으면 None(휴대전화는 표를 한 칸으로)."""
    import fitz
    from core.form_fill import _table_grid
    r = fitz.Rect(float(b["x0"]), float(b["y0"]), float(b["x1"]), float(b["y1"]))
    grid = _table_grid(pdf_path, pno, r, int(b.get("header_rows", 1) or 1))
    grid = [row for row in grid if len(row) == ncols]
    if not grid:
        return None
    rows = [[round(row[0].y0 / h, 4), round(row[0].y1 / h, 4)] for row in grid]
    cols = [[round(c.x0 / w, 4), round(c.x1 / w, 4)] for c in grid[0]]
    return {"rows": rows, "cols": cols}


def build_view(pdf_path: str, boxes: list[dict], definition: dict) -> tuple[dict | None, list[tuple[int, bytes, str]]]:
    """양식 PDF + 박스(dedup 한 스냅숏) + 양식 정의 → (view, [(쪽 번호, 그림, mime)]). 못 만들면 (None, [])."""
    import fitz
    fields = {f["key"]: f for f in definition.get("fields", [])}
    key = lambda b: str(b.get("field") or "").strip()   # noqa: E731 — 양식 정의의 key 와 같은 규칙(앞뒤 빈칸 없음)
    mine = [b for b in boxes if key(b) in fields and fields[key(b)].get("type") != "title"]
    pnos = sorted({int(b.get("page", 0) or 0) for b in mine})
    if not pnos or len(pnos) > MAX_PAGES:
        return None, []
    try:
        doc = fitz.open(str(pdf_path))
    except Exception:  # noqa: BLE001
        return None, []
    view: dict = {"pages": [], "items": {}}
    images: list[tuple[int, bytes, str]] = []
    sizes: dict[int, tuple[float, float]] = {}
    squares: dict[str, list[float]] = {}            # 체크 박스 안에 인쇄된 네모(□) — 휴대전화가 √ 를 그 자리에
    cell_sq: dict[tuple[str, int], list[float]] = {}  # 칸을 묶은 고르기(cell 자리) — 그 칸 안에 인쇄된 네모가 있으면 √ 를 그 네모에
    names = static_names(boxes, definition)          # 덮지 않을 라벨 글자(모든 쪽의 박스 이름·앵커·열 머리글·선택지)
    try:
        for pno in pnos:
            if pno >= doc.page_count:
                continue
            page = doc[pno]
            if page.rotation % 360:
                # 돌려 놓은 쪽: 글자·선 좌표는 돌리기 전 기준인데 그림은 돌아간 채로 그려져 칸 자리가 어긋난다 → 목록 입력
                return None, []
            w, h = page.rect.width, page.rect.height
            pboxes = [b for b in boxes if int(b.get("page", 0) or 0) == pno and key(b) in fields]
            for b in pboxes:
                if (b.get("mode") or "") == "check":
                    try:
                        from core.form_fill import _check_square
                        sq = _check_square(page, fitz.Rect(float(b["x0"]), float(b["y0"]), float(b["x1"]), float(b["y1"])))
                    except Exception:  # noqa: BLE001
                        sq = None
                    if sq is not None:
                        squares[key(b)] = _nr(sq.x0, sq.y0, sq.x1, sq.y1, w, h)
                for j, m in enumerate((b.get("form") or {}).get("marks") or []):
                    if not (isinstance(m, dict) and m.get("cell")) or m.get("text"):
                        continue
                    try:
                        from core.form_fill import _check_square
                        sq = _check_square(page, fitz.Rect(float(m["x0"]), float(m["y0"]), float(m["x1"]), float(m["y1"])))
                    except Exception:  # noqa: BLE001
                        sq = None
                    if sq is not None:
                        cell_sq[(key(b), j)] = _nr(sq.x0, sq.y0, sq.x1, sq.y1, w, h)
            try:
                _blank_examples(page, str(pdf_path), pno, pboxes, names)
            except Exception:  # noqa: BLE001
                pass                                   # 덮기에 실패해도 그림은 만든다
            png = _page_png(page)
            if png is None:                            # 줄여도 너무 큰 쪽 — 그림 없이 목록 입력
                return None, []
            images.append((pno, png, "image/png"))
            sizes[pno] = (w, h)
            view["pages"].append({"page": pno, "w": round(w, 1), "h": round(h, 1)})
    finally:
        doc.close()
    for b in mine:
        pno = int(b.get("page", 0) or 0)
        if pno not in sizes:
            continue
        w, h = sizes[pno]
        k = key(b)
        f = fields[k]
        it: dict = {"p": pno, "r": _nr(float(b["x0"]), float(b["y0"]), float(b["x1"]), float(b["y1"]), w, h)}
        if f.get("type") == "table":
            try:
                cells = _table_cells(str(pdf_path), pno, b, w, h, len(f.get("columns") or []))
            except Exception:  # noqa: BLE001
                cells = None
            if cells:
                it["cells"] = cells
        if k in squares:
            it["sq"] = squares[k]
        marks = (b.get("form") or {}).get("marks") or []
        if marks and f.get("type") == "choice":
            if all(isinstance(m, dict) and m.get("text") for m in marks):
                continue                               # 글 칸만 묶은 묶음 — 종이에 따로 자리가 없다(쓰는 칸을 누르면 그 선택지)
            try:
                it["marks"] = [{"label": str(m.get("label", "")),
                                "r": cell_sq.get((k, j)) or _nr(float(m["x0"]), float(m["y0"]), float(m["x1"]), float(m["y1"]), w, h),
                                **({"circle": True} if m.get("circle") else {})} for j, m in enumerate(marks) if not m.get("text")]
            except (KeyError, TypeError, ValueError):
                pass                                   # 네모 자리가 이상하면 표시 없이(값은 칸에 글로)
        view["items"][k] = it
    if not view["items"]:
        return None, []
    return view, images
