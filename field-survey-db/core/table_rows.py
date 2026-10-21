"""표(여러 행) 추출 — 머리글 한 줄 + 데이터 여러 줄인 표를 '데이터 행마다 한 건'으로 뽑는다.

예) 담당자 현황 제출서: [기관명 | 관리 하천명 | 담당부서 | 직위 | 성명 | 연락처 | 이메일] 아래 3~4줄.
    → 줄마다 엑셀 한 행(열 = 머리글). 세로로 합쳐진 칸(기관명이 여러 줄에 걸침)은 걸친 줄마다 채운다.

격자(칸) 찾기:
· 글자 PDF: 표 선(pdfplumber) → 칸 사각형(합쳐진 칸은 큰 사각형 하나)
· 스캔본:   이미지에서 긴 가로·세로 선을 찾아 격자를 만들고, 칸 사이에 선이 없으면 합쳐진 칸으로 본다
칸 글자는 페이지 단어(OCR 포함) 가운데 칸 안에 중심이 든 것들.
"""
from __future__ import annotations

import re
import statistics

from core.normalize import normalize
from core.pdf_reader import Cell, PdfPage, Word, detect_cells

TABLE_MARK = "__table__"        # 추출 결과에서 표 값을 구분하는 표시


# ---------- 격자(칸) 찾기 ----------

def _cluster(vals: list[float], tol: float) -> list[float]:
    """가까운 값들을 하나로(중앙값) — 선·칸 경계 좌표 정리."""
    out: list[list[float]] = []
    for v in sorted(vals):
        if out and v - out[-1][-1] <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [sorted(g)[len(g) // 2] for g in out]


def _line_positions(mask, axis: int, min_frac: float, tol_px: int = 3) -> list[int]:
    """선 마스크에서 긴 선의 위치들(px). axis=1: 가로선(행 방향 합산), axis=0: 세로선."""
    import numpy as np
    prof = mask.sum(axis=axis)
    need = min_frac * mask.shape[axis]
    idx = np.where(prof >= need)[0].tolist()
    if not idx:
        return []
    return [int(v) for v in _cluster([float(i) for i in idx], tol_px)]


def _trim_rows(ys: list[int], xs: list[int], vb) -> list[int]:
    """표 위·아래에 붙은 '표가 아닌 가로선'(제목 밑줄 등)을 뗀다 —
    첫/끝 줄 띠에 세로선이 거의 없으면 그 경계선은 표 밖이다."""
    def has_cols(y0: int, y1: int) -> bool:
        if y1 - y0 < 4:
            return False
        hit = 0
        for x in xs:
            band = vb[y0 + 1:y1 - 1, max(0, x - 3):x + 4]
            if band.size and band.any(axis=1).mean() >= 0.5:
                hit += 1
        return hit >= max(2, int(0.3 * len(xs)))
    ys = list(ys)
    while len(ys) >= 2 and not has_cols(ys[0], ys[1]):
        ys.pop(0)
    while len(ys) >= 2 and not has_cols(ys[-2], ys[-1]):
        ys.pop()
    return ys


def image_grid(pdf_path: str, page_no: int, region: tuple[float, float, float, float] | None = None,
               dpi: int = 150, min_frac: float = 0.2) -> list[Cell]:
    """이미지(스캔)에서 표 격자 → 칸 사각형들(pt, 글자 없음). 선이 2×2 미만이면 [].
    가로선은 영역 너비의 20%만 넘으면 줄 경계로 본다(합쳐진 칸 옆의 짧은 구분선도 줄) —
    칸 사이에 선이 없는 곳은 합쳐진 칸으로 묶이므로 짧은 선이 많아도 안전하다."""
    import cv2
    import fitz
    import numpy as np

    doc = fitz.open(pdf_path)
    try:
        page = doc[page_no]
        clip = fitz.Rect(*region) if region else page.rect
        pix = page.get_pixmap(dpi=dpi, clip=clip, colorspace=fitz.csGRAY)
    finally:
        doc.close()
    gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    if gray.size == 0:
        return []
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)
    H, W = bw.shape
    kh = max(15, W // 20)
    kv = max(15, H // 20)
    hmask = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (kh, 1)))
    vmask = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, kv)))
    hb = hmask > 0
    vb = vmask > 0
    ys = _line_positions(hb, axis=1, min_frac=min_frac)
    xs = _line_positions(vb, axis=0, min_frac=max(min_frac, 0.3))

    # 한 줄 안에서만 쓰는 짧은 칸 구분선 — 표 높이의 30%에 못 미쳐 위에서 빠진다
    # (실제 사례: 저어새 조사표 스캔의 첫 줄 '조사지역|칠산도|날짜|…', 둥지 현황의 작은 줄들이 한 칸으로 합쳐짐).
    # 가장 낮은 줄 높이에 맞춘 세로 커널로 다시 찾아, 그 줄 띠를 80% 이상 채우고 위·아래 가로선에 모두 닿는
    # 선만 칸 경계로 더한다 — 사진 테두리(칸 여백 안쪽이라 가로선에 안 닿음)·글자 획(줄 높이보다 짧음)은 제외.
    vs = None
    gaps = [b - a for a, b in zip(ys, ys[1:]) if b - a >= 12]
    if gaps and max(10, int(min(gaps) * 0.6)) < kv:
        kv2 = max(10, int(min(gaps) * 0.6))
        vs = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, kv2))) > 0

    def short_vline(x: int, ya: int, yb: int) -> bool:    # 줄 띠(ya..yb, 가로선 위치)를 채우고 양끝이 닿나
        if vs is None or yb - ya < 12:
            return False
        xa, xb = max(0, x - 3), x + 4
        mid = vs[ya + 2:yb - 1, xa:xb]
        return (bool(mid.size) and mid.any(axis=1).mean() >= 0.8
                and bool(vs[max(0, ya - 1):ya + 5, xa:xb].any()) and bool(vs[max(0, yb - 4):yb + 2, xa:xb].any()))

    if vs is not None and len(ys) >= 2:
        extra: list[float] = []
        for ya, yb in zip(ys, ys[1:]):
            if yb - ya < 12:
                continue
            cand = np.where(vs[ya + 2:yb - 1].mean(axis=0) >= 0.8)[0]
            extra += [c for c in _cluster([float(i) for i in cand], 3) if short_vline(int(c), ya, yb)]
        if extra:
            xs = [int(v) for v in _cluster([float(x) for x in xs] + extra, 4)]
    if len(ys) < 2 or len(xs) < 2:
        return []
    ys = _trim_rows(ys, xs, vb if vs is None else (vb | vs))
    if len(ys) < 2:
        return []
    s = 72.0 / dpi
    ox, oy = (clip.x0, clip.y0)
    nr, nc = len(ys) - 1, len(xs) - 1

    def has_hline(y: int, xa: int, xb: int) -> bool:      # (xa..xb) 구간에 가로선이 있나
        band = hb[max(0, y - 3):y + 4, xa:xb]
        return band.any(axis=0).mean() >= 0.5 if band.size else False

    def has_vline(x: int, ya: int, yb: int) -> bool:
        band = vb[ya:yb, max(0, x - 3):x + 4]
        if band.size and band.any(axis=1).mean() >= 0.5:
            return True
        return short_vline(x, ya - 2, yb + 2)

    # 합쳐진 칸: 사이에 선이 없으면 같은 묶음(union-find)
    parent = list(range(nr * nc))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for r in range(nr):
        for c in range(nc):
            if r + 1 < nr and not has_hline(ys[r + 1], xs[c] + 2, xs[c + 1] - 2):
                union(r * nc + c, (r + 1) * nc + c)
            if c + 1 < nc and not has_vline(xs[c + 1], ys[r] + 2, ys[r + 1] - 2):
                union(r * nc + c, r * nc + c + 1)
    groups: dict[int, list[tuple[int, int]]] = {}
    for r in range(nr):
        for c in range(nc):
            groups.setdefault(find(r * nc + c), []).append((r, c))
    cells: list[Cell] = []
    for members in groups.values():
        r0 = min(m[0] for m in members)
        r1 = max(m[0] for m in members)
        c0 = min(m[1] for m in members)
        c1 = max(m[1] for m in members)
        cells.append(Cell(ox + xs[c0] * s, oy + ys[r0] * s, ox + xs[c1 + 1] * s, oy + ys[r1 + 1] * s))
    return cells


def _cell_lines(page: PdfPage, cell: Cell) -> list[str]:
    """칸 안 글자를 '줄' 단위로. 이메일이 줄바꿈으로 끊긴 것은 앞줄에 이어 붙인다.

    합쳐진 칸(여러 행에 걸친 칸)에 값이 여러 줄 들어 있으면 줄마다 다른 행의 값이므로,
    행에 나눠 담을 수 있게 줄을 살려 둔다.
    """
    ws = [w for w in page.words if cell.x0 <= w.cx <= cell.x1 and cell.y0 <= w.cy <= cell.y1
          and (w.text or "").strip()]
    if not ws:
        return []
    gap = max(3.0, statistics.median(w.y1 - w.y0 for w in ws) * 0.6)
    rows: dict[int, list[Word]] = {}
    for w in ws:
        rows.setdefault(round(w.cy / gap), []).append(w)
    lines: list[str] = []
    for k in sorted(rows):
        out = ""
        for w in sorted(rows[k], key=lambda w: w.x0):
            t = w.text.strip()
            if not out:
                out = t
            elif out.endswith("@") or t.startswith("@") or (("@" in out) and re.match(r"^[\w.]+$", t)):
                out += t
            else:
                out += " " + t
        out = normalize(out)
        if not out:
            continue
        # 앞줄이 이메일인데 이 줄이 그 뒤쪽('@korea.kr' 또는 'kr')이면 한 값으로 이어 붙인다
        if lines and (out.startswith("@") or lines[-1].endswith("@")
                      or ("@" in lines[-1] and re.fullmatch(r"[\w.\-]+", out))):
            lines[-1] += out
        else:
            lines.append(out)
    return lines


_SEP_END = re.compile(r"[,·、;]\s*$")


def join_lines(lines: list[str]) -> str:
    """칸의 여러 줄을 한 값으로.

    · 앞줄이 쉼표로 끝나면 '나열'(예: '김철수,' / '이영희') → '김철수, 이영희' 으로 합친다.
      담당자가 두 줄로 적힌 칸은 두 사람이 공동으로 맡는다는 뜻이므로 한 값으로 둔다.
    · 그렇지 않으면 한 값이 줄바꿈된 것(예: '건설과' / '하천팀') → 공백으로 잇는다.
    """
    out = ""
    for t in lines:
        if not out:
            out = t
        elif _SEP_END.search(out):
            out = _SEP_END.sub("", out).rstrip() + ", " + t   # '김철수 ,' → '김철수, …'
        else:
            out += " " + t
    return normalize(out)


def _fill_cell(page: PdfPage, cell: Cell) -> None:
    """칸에 글자(text)와 줄 목록(lines)을 채운다."""
    cell.lines = _cell_lines(page, cell)          # type: ignore[attr-defined]
    cell.text = join_lines(cell.lines)


def _cell_text(page: PdfPage, cell: Cell) -> str:
    """칸 안 단어들을 읽기 순서로 — 줄이 바뀌어도 이어 붙이되 이메일(@)은 띄지 않는다."""
    return join_lines(_cell_lines(page, cell))


def cells_in_region(pdf_path: str, page: PdfPage, region: tuple[float, float, float, float] | None,
                    ) -> list[Cell]:
    """영역 안의 표 칸들(글자 포함). 글자 PDF는 표 선으로, 없으면(스캔) 이미지 격자로."""
    x0, y0, x1, y1 = region if region else (0, 0, page.width, page.height)
    # 이미지 격자를 먼저 쓴다 — 글자 PDF도 선을 그대로 렌더하므로 정확하고,
    # pdfplumber 는 세로로 합쳐진 칸(기관명이 여러 줄에 걸침)을 빠뜨린다.
    cells: list[Cell] = []
    try:
        cells = image_grid(pdf_path, page.page_no, region)
    except Exception:  # noqa: BLE001
        cells = []
    if not cells and not getattr(page, "ocr", False):
        try:
            cells = [c for c in detect_cells(pdf_path, page.page_no)
                     if c.x0 >= x0 - 3 and c.y0 >= y0 - 3 and c.x1 <= x1 + 3 and c.y1 <= y1 + 3]
        except Exception:  # noqa: BLE001
            cells = []
    for c in cells:
        _fill_cell(page, c)
    return cells


# ---------- 칸 → 머리글·행 ----------

def table_rows(cells: list[Cell], header_rows: int = 1, tol: float = 3.0,
               ) -> tuple[list[str], list[dict]]:
    """칸들 → (열 이름들, 데이터 행들). 첫 header_rows 줄이 머리글.
    세로로 걸친 칸은 걸친 줄마다 같은 값. 전부 빈 줄은 뺀다."""
    if not cells:
        return [], []
    ys = _cluster([c.y0 for c in cells] + [c.y1 for c in cells], tol)
    xs = _cluster([c.x0 for c in cells] + [c.x1 for c in cells], tol)
    nr, nc = len(ys) - 1, len(xs) - 1
    if nr < 1 or nc < 1:
        return [], []

    def idx(bounds, v0, v1):
        return [k for k in range(len(bounds) - 1) if bounds[k] >= v0 - tol and bounds[k + 1] <= v1 + tol]

    grid: dict[tuple[int, int], str] = {}
    spans: set[tuple[int, int]] = set()          # 세로로 걸친 칸이 채운 자리(빈 줄 판정에서 제외)
    for c in cells:
        rs = idx(ys, c.y0, c.y1)
        # 여러 행에 걸친 칸은 걸친 행마다 같은 값 — 그 칸의 값이 그 행들 전체에 해당하기 때문.
        # (담당자가 두 줄로 적혀 있으면 '두 사람이 공동 담당' → 쉼표로 한 값으로 합쳐 반복한다)
        for r in rs:
            for k in idx(xs, c.x0, c.x1):
                grid[(r, k)] = c.text
                if len(rs) > 1:
                    spans.add((r, k))
    cols: list[str] = []
    for k in range(nc):
        name = " ".join(t for t in (grid.get((r, k), "") for r in range(header_rows)) if t).strip()
        name = name or f"열{k + 1}"
        if name in cols:
            name = f"{name}({k + 1})"
        cols.append(name)
    rows: list[dict] = []
    for r in range(header_rows, nr):
        vals = [grid.get((r, k), "") for k in range(nc)]
        own = [v for k, v in enumerate(vals) if (r, k) not in spans]
        if not any(v.strip() for v in (own or vals)):
            continue                              # 걸친 칸 값만 있는 빈 줄은 뺀다
        rows.append(dict(zip(cols, vals)))
    return cols, rows


def extract_table(page: PdfPage, box: dict, pdf_path: str | None,
                  columns: list[str] | None = None) -> tuple[list[str], list[dict]]:
    """표 박스 하나 → (열 이름, 행들). columns(템플릿에서 정한 열 이름)가 열 수와 맞으면 그걸 쓴다."""
    if not pdf_path:
        return list(columns or []), []
    bx0, by0, bx1, by1 = (float(box["x0"]), float(box["y0"]), float(box["x1"]), float(box["y1"]))
    # 입력 쪽에서 표가 위아래로 밀려 있어도(양식마다 여백 다름) 박스와 가장 많이 겹치는 표를 쓴다 —
    # 박스 영역만 자르면 머리글 위 테두리가 잘려 첫 데이터 줄이 머리글로 오인될 수 있다
    cells: list[Cell] = []
    try:
        best, best_ov = None, 0.0
        for cs in find_tables(pdf_path, page):
            tx0, ty0 = min(c.x0 for c in cs), min(c.y0 for c in cs)
            tx1, ty1 = max(c.x1 for c in cs), max(c.y1 for c in cs)
            ov = max(0.0, min(bx1, tx1) - max(bx0, tx0)) * max(0.0, min(by1, ty1) - max(by0, ty0))
            if ov > best_ov:
                best, best_ov = cs, ov
        if best is not None and best_ov >= 0.5 * max(1.0, (bx1 - bx0) * (by1 - by0)):
            cells = best
    except Exception:  # noqa: BLE001
        cells = []
    if not cells:
        pad = 4.0   # 박스가 표 테두리에 딱 붙어 있어도 바깥 선이 잘리지 않게
        region = (max(0.0, bx0 - pad), max(0.0, by0 - pad),
                  min(page.width, bx1 + pad), min(page.height, by1 + pad))
        cells = cells_in_region(pdf_path, page, region)
    if not cells:
        return list(columns or []), []
    cols, rows = table_rows(cells, header_rows=int(box.get("header_rows", 1) or 1))
    if columns and len(columns) == len(cols):
        rows = [dict(zip(columns, r.values())) for r in rows]
        cols = list(columns)
    return cols, rows


# ---------- 자동 제안(디자이너) ----------

def _labelish(t: str) -> bool:
    from core.pdf_pipeline import _looks_like_label
    return _looks_like_label(t)


def find_tables(pdf_path: str, page: PdfPage) -> list[list[Cell]]:
    """페이지의 표들(칸 묶음). 글자 PDF는 pdfplumber 표 단위, 스캔은 이미지 격자(가로선 묶음)."""
    tables: list[list[Cell]] = []
    if not getattr(page, "ocr", False):
        # 글자 PDF: 표 영역은 pdfplumber 로 찾고, 칸은 이미지 격자로(합쳐진 칸 보존)
        try:
            import pdfplumber
            with pdfplumber.open(pdf_path) as pdf:
                if page.page_no < len(pdf.pages):
                    for t in pdf.pages[page.page_no].find_tables():
                        cs = [Cell(*c) for c in t.cells if c]
                        if not cs:
                            continue
                        bbox = (min(c.x0 for c in cs) - 2, min(c.y0 for c in cs) - 2,
                                max(c.x1 for c in cs) + 2, max(c.y1 for c in cs) + 2)
                        try:
                            grid = image_grid(pdf_path, page.page_no, bbox)
                        except Exception:  # noqa: BLE001
                            grid = []
                        tables.append(grid or cs)
        except Exception:  # noqa: BLE001
            tables = []
    if not tables:
        # 스캔: 긴 가로선들을 세로 간격으로 묶어 표 영역을 나눈 뒤 영역마다 격자
        try:
            import cv2
            import fitz
            import numpy as np
            doc = fitz.open(pdf_path)
            try:
                pix = doc[page.page_no].get_pixmap(dpi=100, colorspace=fitz.csGRAY)
            finally:
                doc.close()
            gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
            bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)
            W = bw.shape[1]
            hmask = cv2.morphologyEx(bw, cv2.MORPH_OPEN,
                                     cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, W // 8), 1)))
            hb = hmask > 0
            ys = _line_positions(hb, axis=1, min_frac=0.15)
            s = 72.0 / 100
            # 가로선 묶음(간격이 페이지 높이 35% 넘게 벌어지면 다른 표 — 합쳐진 큰 칸도 한 표)
            groups: list[list[int]] = []
            for y in ys:
                if groups and y - groups[-1][-1] <= bw.shape[0] * 0.35:
                    groups[-1].append(y)
                else:
                    groups.append([y])
            for g in groups:
                if len(g) < 2:
                    continue
                rows = hb[g[0]:g[-1] + 1]
                xs_on = np.where(rows.any(axis=0))[0]
                if xs_on.size == 0:
                    continue
                region = (max(0.0, xs_on.min() * s - 4), max(0.0, g[0] * s - 4),
                          min(page.width, xs_on.max() * s + 4), min(page.height, g[-1] * s + 4))
                cs = image_grid(pdf_path, page.page_no, region)
                if cs:
                    tables.append(cs)
        except Exception:  # noqa: BLE001
            pass
    for cs in tables:
        for c in cs:
            if not c.text:
                _fill_cell(page, c)
    return tables


def _ink_fraction(pdf_path: str, page_no: int, cells: list[Cell], dpi: int = 100) -> list[float]:
    """칸마다 진한 픽셀 비율(0~1) — 칸 안쪽(가장자리 15% 제외). 굵은 머리글 글자는 높고
    빈 칸·가는 값 글자는 낮다(회색 음영 칸도 점무늬로 스캔되면 조금 올라간다)."""
    import fitz
    import numpy as np

    doc = fitz.open(pdf_path)
    try:
        pix = doc[page_no].get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
    finally:
        doc.close()
    g = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    s = dpi / 72.0
    out = []
    for c in cells:
        w, h = (c.x1 - c.x0) * s, (c.y1 - c.y0) * s
        x0, x1 = int(c.x0 * s + w * 0.15), int(c.x1 * s - w * 0.15)
        y0, y1 = int(c.y0 * s + h * 0.15), int(c.y1 * s - h * 0.15)
        patch = g[max(0, y0):max(0, y1), max(0, x0):max(0, x1)]
        out.append(float((patch <= 100).mean()) if patch.size else 0.0)
    return out


_ROWNO_HEAD = re.compile(r"^(no\.?|번호|순번|연번|#|n\.?)$", re.I)


def _int_or_none(t: str):
    t = (t or "").strip().rstrip(".")
    return int(t) if re.fullmatch(r"\d{1,3}", t) else None


def embedded_lists(cs: list[Cell], tol: float = 3.0) -> list[dict]:
    """큰 표 안에 든 목록형 표 — 조사표 한 쪽이 선으로 이어져 표 하나로 잡히면(위 정보 칸 + 아래 목록) 첫 줄을 머리글로 볼 수 없다.

    같은 칸 배치(칸 경계가 같은 줄)가 머리글 1줄 + 데이터 2줄 이상 이어지는 띠를 찾고,
      · 머리글이 되풀이되면(No.|종명|개체수|비고|No.|종명|개체수|비고) 좌우로 나란한 목록 — 되풀이마다 따로
      · 묶음의 첫 열이 줄 번호(1, 2, 3… 이어지는 수 · 머리글 No./번호/순번)면 인쇄된 번호라 입력 열에서 뺀다
      · 번호 열이 없으면 데이터 칸의 절반 이상이 비었거나 수일 때만(라벨·값 칸이 번갈아 있는 서식과 구분)
    실제 사례: SCE 연계 종적조사표 어류 현장 조사표 — '대권역…' 정보 칸과 어류 목록(1~15·16~30), 전장 격자가 한 표.
    돌려주는 것: [{columns, x0, y0, x1, y1, rows: 데이터 줄 수, numbers: (첫 번호, 끝 번호) | None, cover_x0: 번호 열까지 덮는 왼쪽}]"""
    if len(cs) < 9:
        return []
    ys = _cluster([c.y0 for c in cs] + [c.y1 for c in cs], tol)
    xs = _cluster([c.x0 for c in cs] + [c.x1 for c in cs], tol)

    def xi(v):
        return min(range(len(xs)), key=lambda k: abs(xs[k] - v))

    bands = []                                      # 줄 띠마다 그 띠 하나만 차지하는 칸(왼쪽부터)과 칸 배치
    for r in range(len(ys) - 1):
        row = sorted((c for c in cs if abs(c.y0 - ys[r]) <= tol and abs(c.y1 - ys[r + 1]) <= tol), key=lambda c: c.x0)
        bands.append((row, tuple((xi(c.x0), xi(c.x1)) for c in row)))
    out: list[dict] = []
    r = 0
    while r < len(bands):
        row, sig = bands[r]
        e = r + 1
        while e < len(bands) and bands[e][1] == sig and sig:
            e += 1
        if e - r >= 3 and len(row) >= 2:            # 머리글 + 데이터 2줄 이상
            head = [normalize(c.text or "").strip() for c in row]
            data = [bands[k][0] for k in range(r + 1, e)]
            hh = ys[r + 1] - ys[r]
            dh = statistics.median(ys[k + 1] - ys[k] for k in range(r + 1, e))
            # 사진 칸 격자(사진 제목 줄 + 큰 사진 칸)·√ 고르기 줄('계단식 | √')은 목록이 아니다
            photo_like = dh > 40 or dh > 2.5 * max(hh, 1.0)
            mark_head = any(re.fullmatch(r"[√✓✔VvOo○●□■☑]", h) for h in head)
            if all(head) and all(len(h) <= 12 for h in head) and not any(re.search(r"\d{2,}", h) for h in head) \
                    and not photo_like and not mark_head:
                n = len(head)
                period = next((p for p in range(1, n) if n % p == 0
                               and all(re.sub(r"\W", "", head[i]).lower() == re.sub(r"\W", "", head[i % p]).lower() for i in range(n))), n)
                for g in range(n // period):
                    lo, hi = g * period, g * period + period
                    first = [_int_or_none(d[lo].text) for d in data]
                    seq = sum(1 for a, b in zip(first, first[1:]) if a is not None and b is not None and b == a + 1)
                    numbered = (_ROWNO_HEAD.match(head[lo]) is not None or seq >= 0.6 * (len(data) - 1)) and seq >= max(1, 0.6 * (len(data) - 1))
                    start = lo + 1 if numbered else lo
                    if hi - start < 2:
                        continue
                    def plain(c):
                        t = (c.text or "").strip()
                        return not t or re.fullmatch(r"[\d.,\-~/ ]+", t) is not None
                    # 번호 열이 없으면 열마다 데이터 칸의 절반 이상이 비었거나 수여야 한다 — 한 열이라도 글자(라벨·선택지 이름)로
                    # 차 있으면 라벨·값이 번갈아 있는 서식(조사지역 | 값 | 조사일자 | 값)이나 선택지 줄일 수 있다
                    if not numbered and any(sum(1 for d in data if plain(d[k])) < 0.5 * len(data) for k in range(start, hi)):
                        continue
                    nums = [x for x in first if x is not None] if numbered else []
                    out.append({"columns": head[start:hi], "x0": row[start].x0, "y0": row[start].y0,
                                "x1": row[hi - 1].x1, "y1": data[-1][hi - 1].y1, "rows": len(data),
                                "numbers": (nums[0], nums[-1]) if nums else None, "cover_x0": row[lo].x0})
            r = e
        else:
            r += 1
    return out


def suggest_table_boxes(pdf_path: str, page: PdfPage) -> list[dict]:
    """머리글 한 줄 + 데이터 줄들인 '목록형 표'를 표 박스로 제안(열 3개 이상).

    항목–값 서식(이름표 칸과 값 칸이 번갈아 있는 조사표)과 구분:
    · 머리글 줄만 음영(회색)이고 데이터 칸은 흰색이면 목록형 표(가장 확실한 단서)
    · 이름표 칸마다 음영이 있으면(줄마다 회색 칸) 항목–값 서식 → 제외
    · 음영이 전혀 없으면 글자로 판단: 머리글이 짧은 이름표(숫자 없음)이고 데이터 줄이 2줄 이상이며
      비어 있는 줄(채우라고 남긴 줄)이나 숫자 값(전화·수치)이 있을 때만."""
    out: list[dict] = []
    for cs in find_tables(pdf_path, page):
        cols, rows = table_rows(cs)
        if len(cols) < 3:
            continue
        if not _list_table(pdf_path, page, cs, cols, rows):
            for t in embedded_lists(cs):            # 표 전체는 목록이 아니어도 그 안에 목록 표가 들어 있을 수 있다
                rng = f" {t['numbers'][0]}~{t['numbers'][1]}" if t["numbers"] else ""
                # 이름은 머리글로('종명 목록 1~15') — 표 위 칸은 같은 큰 표의 정보 칸이라 제목으로 쓰지 않는다
                name = f"{t['columns'][0]} 목록{rng}"
                out.append({"field": name, "page": page.page_no, "mode": "table", "columns": t["columns"], "header_rows": 1,
                            "x0": t["x0"], "y0": t["y0"], "x1": t["x1"], "y1": t["y1"],
                            "use_anchor": False, "suggested": True, "anchor": None,
                            "form": {"label": name, **({"hint": f"번호{rng}"} if rng else {})},
                            "_cover": [t["cover_x0"], t["y0"], t["x1"], t["y1"]]})   # 번호 열까지 — 그 칸들은 따로 박스를 만들지 않게
            continue
        out.append({
            "field": "표", "page": page.page_no, "mode": "table", "columns": cols,
            "x0": min(c.x0 for c in cs), "y0": min(c.y0 for c in cs),
            "x1": max(c.x1 for c in cs), "y1": max(c.y1 for c in cs),
            "use_anchor": False, "suggested": True, "anchor": None,
        })
    return out


def _list_table(pdf_path: str, page: PdfPage, cs: list[Cell], cols: list[str], rows: list[dict]) -> bool:
    """표 전체가 목록형 표(머리글 한 줄 + 데이터 줄들)인가 — suggest_table_boxes 의 판정(위 설명)."""
    ys = _cluster([c.y0 for c in cs] + [c.y1 for c in cs], 3.0)
    n_data = len(ys) - 2           # 머리글 한 줄 제외
    if n_data < 1:
        return False
    real = [c for c in cols if not c.startswith("열")]
    if len(real) < max(2, int(0.6 * len(cols))) or any(re.search(r"\d", c) for c in real) \
            or any(len(c) > 12 for c in real):
        return False
    try:
        ink = _ink_fraction(pdf_path, page.page_no, cs)
    except Exception:  # noqa: BLE001
        ink = [0.0] * len(cs)
    top = ys[0]
    head_idx = [i for i, c in enumerate(cs) if abs(c.y0 - top) <= 3.0 and (c.y1 - top) <= (ys[1] - top) + 3.0]
    data_idx = [i for i in range(len(cs)) if i not in head_idx]
    hd = (sum(ink[i] for i in head_idx) / len(head_idx)) if head_idx else 0.0
    dd = (sum(ink[i] for i in data_idx) / len(data_idx)) if data_idx else 0.0
    blank_rows = n_data - len(rows)
    digit_rows = sum(1 for r in rows if any(re.search(r"\d{2,}", v) for v in r.values()))
    if len(head_idx) >= 3 and hd >= 0.03 and hd >= 4 * max(dd, 0.003):
        return True            # 머리글 줄만 굵은 글씨·음영, 데이터 칸은 가볍다 → 목록형 표
    if hd >= 0.03 and dd >= 0.6 * hd and n_data < 3:
        return False           # 줄마다 굵은 이름표 칸 → 항목–값 서식
    return n_data >= 2 and (blank_rows >= 1 or digit_rows >= 1)


# ---------- 추출 결과 펼치기 ----------

def is_table_value(v) -> bool:
    return isinstance(v, dict) and bool(v.get(TABLE_MARK))


def explode_rows(row: dict, fields: list[str]) -> tuple[list[dict], list[str]]:
    """표 값이 든 한 건 → 표 행 수만큼 여러 건. 열 이름은 표 열로 바꿔 넣는다.
    표가 둘 이상이면 순서대로 짝지어(짧은 쪽은 빈칸) 한 행에 놓는다."""
    tables = {k: v for k, v in row.items() if is_table_value(v)}
    if not tables:
        return [row], list(fields)
    base = {k: v for k, v in row.items() if not is_table_value(v)}
    fields2: list[str] = []
    colmap: dict[str, list[tuple[str, str]]] = {}      # 표 필드 → [(표 열, 출력 열)]
    taken = set(f for f in fields if f not in tables) | set(base)
    for f in fields:
        if f in tables:
            pairs = []
            for c in tables[f].get("columns", []):
                name = c if c not in taken else f"{f}_{c}"
                taken.add(name)
                pairs.append((c, name))
                fields2.append(name)
            colmap[f] = pairs
        else:
            fields2.append(f)
    for f in tables:
        if f not in colmap:            # fields 목록에 없는 표 필드도 펼친다
            pairs = []
            for c in tables[f].get("columns", []):
                name = c if c not in taken else f"{f}_{c}"
                taken.add(name)
                pairs.append((c, name))
                fields2.append(name)
            colmap[f] = pairs
    n = max([len(t.get("rows", [])) for t in tables.values()] + [1])
    out: list[dict] = []
    for i in range(n):
        r = dict(base)
        for f, t in tables.items():
            src = t.get("rows", [])
            tr = src[i] if i < len(src) else {}
            for c, name in colmap[f]:
                r[name] = tr.get(c, "")
        out.append(r)
    return out, fields2
