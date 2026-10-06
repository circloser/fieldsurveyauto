"""디지털 입력 양식의 '조사표 보며 입력' — 종이 조사표 그림 + 입력 칸 자리.

휴대전화 입력 화면은 양식 쪽 그림(축소판, 핀치 줌)을 보여 주고, 칸을 누르면 아래 입력 창에서 그 항목을 쓴다.
여기서는 이 PC 의 템플릿(양식 PDF + 박스)으로
  · 쪽 그림(PNG, 32색 · 가로 1240px — 한 쪽 수십 KB)을 만들고
      작성 예시 양식이면 입력 칸 안에 인쇄된 예시 값·√·사진을 흰색으로 덮는다(입력 값과 섞여 보이지 않게, 라벨 칸은 그대로)
  · 양식 정의에 넣을 칸 자리 view 를 만든다(쪽 크기에 대한 비율 0~1 — 그림 크기와 무관)
      view = {pages: [{page, w, h}], items: {key: {p, r:[x0,y0,x1,y1], cells?:{rows:[[y0,y1]], cols:[[x0,x1]]}, marks?:[{label, r, circle?}]}}}
그림은 웹(양식마다 Durable Object)에 따로 올라가고, 휴대전화는 한 번 받아 브라우저에 보관한다.
"""
from __future__ import annotations

import io

PAGE_PX = 1240          # 쪽 그림 가로 픽셀(A4 약 150dpi) — 확대해도 글자가 읽히고 한 쪽 수십 KB
COLORS = 32             # 팔레트 PNG 색 수 — 양식(선·글자·옅은 칸 색)은 32색이면 원본과 구별이 안 된다
MAX_PAGES = 30          # 이보다 쪽이 많으면 그림 없이 목록 입력만
_MARKS = set("√✓✔VvOo○●■☑▣◼◉")


def _nr(x0, y0, x1, y1, w, h) -> list[float]:
    return [round(max(0.0, min(1.0, x0 / w)), 4), round(max(0.0, min(1.0, y0 / h)), 4),
            round(max(0.0, min(1.0, x1 / w)), 4), round(max(0.0, min(1.0, y1 / h)), 4)]


def _blank_examples(page, pdf_path: str, pno: int, boxes: list[dict]) -> None:
    """작성 예시 양식이면 입력 칸 안의 예시 값·√·사진을 덮는다(빈 양식이면 덮을 것이 없어 그대로)."""
    import fitz
    from core.form_fill import _clear, _table_grid
    words = page.get_text("words")
    for b in boxes:
        mode = b.get("mode") or "text"
        if mode == "title":
            continue
        try:                                         # 박스 하나가 이상해도 나머지 칸은 덮는다
            r = fitz.Rect(float(b["x0"]), float(b["y0"]), float(b["x1"]), float(b["y1"]))
            marks = (b.get("form") or {}).get("marks") or []
            if marks:                                # 고르기 목록 — 그려진 네모 안의 √ 만
                for m in marks:
                    if m.get("circle") or m.get("glyph"):
                        continue
                    _clear(page, fitz.Rect(float(m["x0"]), float(m["y0"]), float(m["x1"]), float(m["y1"])))
            elif mode == "check":                    # 체크 — 라벨은 두고 √ 같은 표시 글자만
                for w in words:
                    if w[4].strip() and set(w[4].strip()) <= _MARKS and r.contains(fitz.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)):
                        page.draw_rect(fitz.Rect(w[0] - 0.5, w[1] - 0.5, w[2] + 0.5, w[3] + 0.5), color=None, fill=(1, 1, 1), overlay=True)
            elif mode == "table":                    # 표 — 머리글 아래 데이터 칸
                for row in _table_grid(pdf_path, pno, r, int(b.get("header_rows", 1) or 1)):
                    for cell in row:
                        _clear(page, cell)
            else:
                _clear(page, r, photo=(mode == "image"))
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
            try:
                _blank_examples(page, str(pdf_path), pno, pboxes)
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
            try:
                it["marks"] = [{"label": str(m.get("label", "")), "r": _nr(float(m["x0"]), float(m["y0"]), float(m["x1"]), float(m["y1"]), w, h),
                                **({"circle": True} if m.get("circle") else {})} for m in marks]
            except (KeyError, TypeError, ValueError):
                pass                                   # 네모 자리가 이상하면 표시 없이(값은 칸에 글로)
        view["items"][k] = it
    if not view["items"]:
        return None, []
    return view, images
