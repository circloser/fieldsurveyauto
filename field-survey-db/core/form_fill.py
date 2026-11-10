"""디지털 입력 기록 → 현장조사표 PDF.

템플릿과 함께 저장된 양식 PDF 위에, 박스 자리마다 기록값을 써 넣는다(기록 하나 = 양식 한 벌, 여러 기록은 이어 붙임).
  · 글·숫자: 칸에 맞춰 글자 크기를 9→5pt 로 줄여 가며 넣고, 한 줄이면 세로 가운데. 그래도 넘치면 들어간 만큼만
  · 체크: 칸 가운데 √   · 사진: 칸 비율에 맞춰 축소 삽입
  · 표(여러 행): 양식의 칸 선을 찾아 머리글 아래 줄부터 채우고, 줄이 모자라면 남는 기록은 표 아래에 작은 글씨로 덧붙인다
  · 각 기록의 첫 쪽 아래에 '오토다타 디지털 입력 · 기록 번호 · 기록 시각 · 보낸 사람 · 위치' 를 작게 남긴다
  · 템플릿의 양식 PDF 가 값이 인쇄된 '작성 예시'면 칸 안의 예시 값·√·사진을 흰색으로 덮고 쓴다(빈 양식이면 그대로)
글꼴은 PyMuPDF 에 든 CJK(Droid Sans Fallback) — 한글·√ 모두 있어 따로 설치할 것이 없다. 저장할 때 쓴 글자만 남겨(subset) 파일을 작게 한다.
  · 체크 박스 안에 인쇄된 작은 네모(□)가 있으면 그 위에 √ 를 찍는다(라벨과 네모가 한 박스일 때)
  · 고르기 목록(box["form"]["marks"], core/form_auto)은 고른 선택지의 네모에 √, 네모 없는 선택지는 글자에 동그라미
"""
from __future__ import annotations

import json
import os

INK = (0.10, 0.22, 0.58)        # 진한 파랑 — 인쇄된 양식 글자와 구분
GRAY = (0.45, 0.45, 0.45)
SIZE_MAX, SIZE_MIN = 9.0, 5.0


def _fmt(v) -> str:
    if v is None or v is False:
        return ""
    if v is True:
        return "√"
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    if isinstance(v, list) and all(isinstance(x, (str, int, float)) for x in v):
        return ", ".join(str(x).strip() for x in v if str(x).strip())
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return str(v).strip()


def _write_text(page, font, rect, text: str, *, size_max: float = SIZE_MAX, size_min: float = SIZE_MIN,
                align: int = 0) -> bool:
    """칸(rect)에 글을 넣는다 — 크기를 줄여 가며 맞추고, 한 줄이면 세로 가운데. 반환: 전부 들어갔는가."""
    import fitz
    text = text.strip()
    if not text:
        return True
    box = fitz.Rect(rect.x0 + 1.5, rect.y0 + 1.0, rect.x1 - 1.5, rect.y1 - 1.0)
    if box.is_empty or box.width < 6 or box.height < 5:      # 너무 작은 박스 — 최소 크기로 늘려 쓴다
        box = fitz.Rect(rect.x0, rect.y0, rect.x0 + max(rect.width, 24), rect.y0 + max(rect.height, 8))
    fs = size_max
    last = None
    while fs >= size_min:
        target = box
        if "\n" not in text and font.text_length(text, fontsize=fs) <= box.width:
            lh = fs * 1.3
            y0 = box.y0 + max(0.0, (box.height - lh) / 2)
            target = fitz.Rect(box.x0, y0, box.x1, max(box.y1, y0 + lh + 1))
        tw = fitz.TextWriter(page.rect, color=INK)
        try:
            rest = tw.fill_textbox(target, text, font=font, fontsize=fs, align=align)
        except (ValueError, RuntimeError):
            rest = [text]
        if not rest:
            tw.write_text(page)
            return True
        last = tw
        fs -= 0.5
    if last is not None:
        last.write_text(page)         # 최소 크기로 들어간 만큼만
    return False


def _clear(page, rect, *, words: bool = True, photo: bool = False) -> None:
    """양식 PDF 가 '작성 예시'(값이 이미 인쇄됨)라면 칸 안을 흰색으로 덮고 쓴다 — 빈 양식이면 덮을 게 없어 그대로.
    칸 선을 지우지 않게 안쪽만 덮는다. 스캔(쪽 전체가 그림) 양식은 판단할 수 없어 덮지 않는다."""
    import fitz
    inset = fitz.Rect(rect.x0 + 1.2, rect.y0 + 1.2, rect.x1 - 1.2, rect.y1 - 1.2)
    if inset.is_empty or inset.width < 3 or inset.height < 3:
        return
    hit = words and bool(page.get_text("words", clip=inset))
    if not hit and photo:                      # 칸 안에 들어 있는 그림(예시 사진) — 쪽 전체 스캔 그림은 제외
        for info in page.get_images(full=True):
            for r in page.get_image_rects(info[0]):
                r = fitz.Rect(r)
                if r.get_area() > 0 and (r & inset).get_area() >= 0.5 * r.get_area():
                    hit = True
                    break
            if hit:
                break
    if hit:
        page.draw_rect(inset, color=None, fill=(1, 1, 1), overlay=True)


def _check_square(page, rect):
    """박스 안에 인쇄된 작은 네모(체크 칸)가 있으면 그 자리 — '도보 □' 처럼 라벨과 네모가 한 박스일 때 네모 위에 √."""
    import fitz
    best = None
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001
        return None
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        r = fitz.Rect(r)
        if 5 <= r.width <= 22 and 5 <= r.height <= 22 and abs(r.width - r.height) <= 6 and rect.contains(r):
            if best is None or r.width * r.height < best.width * best.height:
                best = r
    return best


def _draw_check(page, font, rect) -> None:
    import fitz
    sq = _check_square(page, rect)
    if sq is not None:
        rect = fitz.Rect(sq.x0 - 1, sq.y0 - 1, sq.x1 + 1, sq.y1 + 1)
    fs = max(6.0, min(12.0, rect.height * 0.7, rect.width * 0.9))
    w = font.text_length("√", fontsize=fs)
    x = rect.x0 + max(0.0, (rect.width - w) / 2)
    y = rect.y0 + (rect.height + fs * 0.7) / 2
    tw = fitz.TextWriter(page.rect, color=INK)
    tw.append(fitz.Point(x, y), "√", font=font, fontsize=fs)
    tw.write_text(page)


_MARK_CHARS = set("√✓✔VvOo○●◯xX✗✘")
_CHECKS = set("√✓✔")
_FILLED_SQ = set("■☑☒▣◼◾")


def _clear_marks(page, rect, chars=None) -> None:
    """칸 안의 표시 글자(√·V·O…)만 흰색으로(작성 예시에 찍힌 표시) — 인쇄된 라벨 글자는 남긴다."""
    import fitz
    chars = chars or _MARK_CHARS
    for w in page.get_text("words", clip=rect):
        t = str(w[4] or "")
        if t and set(t) <= chars:
            page.draw_rect(fitz.Rect(w[0] - 0.5, w[1] - 0.5, w[2] + 0.5, w[3] + 0.5), color=None, fill=(1, 1, 1), overlay=True)


def _unfill_squares(page, rect) -> None:
    """칠한 글자 네모(■ 등 — 작성 예시의 '고름')를 빈 네모로 — 고른 것처럼 보이지 않게."""
    import fitz
    for w in page.get_text("words", clip=rect):
        t = str(w[4] or "")
        if t and set(t) <= _FILLED_SQ:
            b = fitz.Rect(w[0], w[1], w[2], w[3])
            side = min(b.width / max(1, len(t)), b.height) * 0.8
            page.draw_rect(fitz.Rect(b.x0 - 0.5, b.y0 - 0.5, b.x1 + 0.5, b.y1 + 0.5), color=None, fill=(1, 1, 1), overlay=True)
            cx, cy = b.x0 + b.width / (2 * max(1, len(t))), (b.y0 + b.y1) / 2
            page.draw_rect(fitz.Rect(cx - side / 2, cy - side / 2, cx + side / 2, cy + side / 2), color=(0, 0, 0), width=0.6, overlay=True)


def _photo_caption(page, font, rect, g: dict) -> None:
    """사진 칸 아래쪽 띠에 촬영 위치(EXIF GPS)·촬영 시각 — 사진은 띠 위에 들어간다."""
    import fitz
    alt = f" · {round(g['alt'])}m" if isinstance(g.get("alt"), (int, float)) else ""
    text = f"{g['lat']:.6f}, {g['lon']:.6f}{alt}" + (f" · {g['t']}" if g.get("t") else "")
    band = fitz.Rect(rect.x0 + 1, rect.y1 - min(10.0, max(7.0, rect.height * 0.12)), rect.x1 - 1, rect.y1 - 1)
    page.draw_rect(band, color=None, fill=(1, 1, 1), overlay=True)
    fs = min(6.5, max(4.5, band.height * 0.72))
    while fs > 4.5 and font.text_length(text, fontsize=fs) > band.width - 2:
        fs -= 0.25
    tw = fitz.TextWriter(page.rect, color=INK)
    w = font.text_length(text, fontsize=fs)
    tw.append(fitz.Point(band.x0 + max(1.0, (band.width - w) / 2), band.y1 - (band.height - fs * 0.8) / 2 - 0.3), text, font=font, fontsize=fs)
    tw.write_text(page)


def photo_gps_of(entry: dict, field: str) -> dict | None:
    """기록의 사진 촬영 위치 — current_records 가 사진 출처를 따라 붙인 photo_gps(없으면 meta.photo_gps). 형식이 틀리면 None."""
    pg = entry.get("photo_gps")
    if not isinstance(pg, dict):
        pg = (entry.get("meta") or {}).get("photo_gps") if isinstance(entry.get("meta"), dict) else None
    g = pg.get(field) if isinstance(pg, dict) else None
    if not isinstance(g, dict):
        return None
    try:
        lat, lon = float(g.get("lat")), float(g.get("lon"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    out = {"lat": lat, "lon": lon}
    try:
        if g.get("alt") is not None and g.get("alt") != "":
            out["alt"] = float(g["alt"])
    except (TypeError, ValueError):
        pass
    if isinstance(g.get("t"), str) and g["t"].strip():
        out["t"] = g["t"].strip()[:25]
    return out


def _fill_choice(page, font, marks: list[dict], value) -> None:
    """고르기 목록 — 고른 선택지의 네모에 √(네모가 없는 '기타' 같은 선택지는 글자에 동그라미)."""
    import fitz
    chosen = value if isinstance(value, list) else [value]
    picked = {"".join(str(x).split()) for x in chosen if x not in (None, "", False)}
    for m in marks:
        if m.get("text"):                                # 묶음의 글 칸 — √ 없이 그 칸에 글(그 칸의 박스가 채운다)
            continue
        try:
            r = fitz.Rect(float(m["x0"]), float(m["y0"]), float(m["x1"]), float(m["y1"]))
        except (KeyError, TypeError, ValueError):
            continue
        if m.get("cell"):                                # 묶은 칸 전체가 자리 — 인쇄된 라벨은 두고 예시 표시만 덮는다
            sq = _check_square(page, r)                  # 칸 안에 인쇄된 네모가 있으면 그 안의 표시(√·V·O·■), 없으면 √ 만(O·X 라벨 칸을 지우지 않게)
            if sq is not None:
                r = sq
                _clear_marks(page, fitz.Rect(sq.x0 - 1, sq.y0 - 1, sq.x1 + 1, sq.y1 + 1))
            else:
                _clear_marks(page, r, _CHECKS)
            _unfill_squares(page, r)
        elif not m.get("circle") and not m.get("glyph"):   # 글자 네모(□맑음)는 네모 자체가 글자라 덮으면 사라진다
            _clear(page, r)                              # 작성 예시의 √ 가 남지 않게(그려진 네모 안쪽만)
        if "".join(str(m.get("label", "")).split()) not in picked:
            continue
        if m.get("circle"):
            page.draw_oval(fitz.Rect(r.x0 - 3, r.y0 - 2, r.x1 + 3, r.y1 + 2), color=INK, width=0.9, overlay=True)
        else:
            _draw_check(page, font, fitz.Rect(r.x0 - 1, r.y0 - 1, r.x1 + 1, r.y1 + 1))


def _table_grid(pdf_path: str, page_no: int, rect, header_rows: int) -> list[list]:
    """박스 안의 표 칸(선 기준)을 줄별로 — 머리글 줄은 뺀다. 못 찾으면 빈 목록."""
    import fitz
    try:
        from core.pdf_pipeline import page_cells
        cells = page_cells(pdf_path, page_no)
    except Exception:  # noqa: BLE001
        return []
    inside = [c for c in cells
              if rect.x0 - 2 <= (c.x0 + c.x1) / 2 <= rect.x1 + 2 and rect.y0 - 2 <= (c.y0 + c.y1) / 2 <= rect.y1 + 2
              and (c.x1 - c.x0) >= 6 and (c.y1 - c.y0) >= 5]
    rows: list[list] = []
    for c in sorted(inside, key=lambda z: (round(z.y0), z.x0)):
        if rows and abs(rows[-1][0].y0 - c.y0) <= 3:
            rows[-1].append(c)
        else:
            rows.append([c])
    grid = [[fitz.Rect(c.x0, c.y0, c.x1, c.y1) for c in sorted(r, key=lambda z: z.x0)] for r in rows]
    return grid[header_rows:] if len(grid) > header_rows else []


def _fill_table(page, font, pdf_path: str, page_no: int, rect, box: dict, value, warnings: list[str],
                seq) -> None:
    import fitz
    cols = [str(c) for c in (box.get("columns") or []) if str(c).strip()] or ["값"]
    rows = [r for r in (value or []) if isinstance(r, dict)] if isinstance(value, list) else []
    if not rows:
        return
    header_rows = int(box.get("header_rows", 1) or 1)
    grid = _table_grid(pdf_path, page_no, rect, header_rows)
    if not grid:                                   # 칸 선이 없는 양식 — 머리글 한 줄 아래를 고르게 나눠 쓴다
        n = max(len(rows), 1)
        top = rect.y0 + rect.height / (n + 1)
        rh = (rect.y1 - top) / n
        cw = rect.width / len(cols)
        grid = [[fitz.Rect(rect.x0 + j * cw, top + i * rh, rect.x0 + (j + 1) * cw, top + (i + 1) * rh)
                 for j in range(len(cols))] for i in range(n)]
    for cells in grid:                          # 예시 값이 인쇄된 표라면 데이터 줄 전체를 비운다
        for cell in cells:
            _clear(page, cell)
    for i, r in enumerate(rows[:len(grid)]):
        cells = grid[i]
        for j, c in enumerate(cols):
            if j < len(cells):
                _write_text(page, font, cells[j], _fmt(r.get(c)), size_max=8.0)
    extra = rows[len(grid):]
    if extra:
        lines = [" · ".join(f"{c} {_fmt(r.get(c))}" for c in cols if _fmt(r.get(c))) for r in extra]
        y1 = min(page.rect.y1 - 18, rect.y1 + 9 * len(lines) + 4)
        _write_text(page, font, fitz.Rect(rect.x0, rect.y1 + 1, rect.x1, y1), "\n".join(lines),
                    size_max=6.5, size_min=5.0)
        warnings.append(f"기록 {seq} '{box.get('field')}': 표 {len(rows)}줄 중 {len(extra)}줄은 양식 칸이 모자라 "
                        f"표 아래에 작은 글씨로 적었습니다.")


def _footer(page, font, text: str) -> None:
    import fitz
    r = fitz.Rect(page.rect.x0 + 24, page.rect.y1 - 15, page.rect.x1 - 24, page.rect.y1 - 3)
    tw = fitz.TextWriter(page.rect, color=GRAY)
    try:
        tw.fill_textbox(r, text, font=font, fontsize=6.5)
        tw.write_text(page)
    except (ValueError, RuntimeError):
        pass


def _is_checked(v) -> bool:
    return v is True or str(v).strip().lower() in ("true", "1", "√", "v", "o", "예", "yes")


PROV = {"자": (0.05, 0.52, 0.60), "인": (0.10, 0.39, 0.67), "대": (0.18, 0.60, 0.27), "고": (0.94, 0.50, 0.0), "확": (0.44, 0.28, 0.91)}
PROV_LEGEND = "칸 출처 — 자: 기기·외부 자료로 자동 · 인: 조사자 링크 인증 · 대: 종이 원본과 대조해 맞음 · 고: 대조 뒤 고침 · 확: 대조 뒤 쓴 값 확인"


def _prov_mark(page, font, rect, label: str) -> None:
    """칸 오른쪽 위 모서리에 출처 표시(작은 색 네모 + 한 글자) — 증빙판 PDF."""
    import fitz
    color = PROV.get(label)
    if not color:
        return
    r = fitz.Rect(rect.x1 - 8.2, rect.y0 + 0.6, rect.x1 - 0.6, rect.y0 + 8.2)
    page.draw_rect(r, color=color, fill=color, width=0)
    tw = fitz.TextWriter(page.rect, color=(1, 1, 1))
    try:
        tw.append((r.x0 + 1.15, r.y1 - 1.55), label, font=font, fontsize=5.6)
        tw.write_text(page)
    except (ValueError, RuntimeError):
        pass


def _proof_page(out, font, item: dict) -> None:
    """종이 원본 대조 증빙 쪽 — 펴 놓은 원본 그림 위에 같은 칸 좌표로 대조 결과를 그린다.
    item: {title, image(경로), marks: [(r[0~1 비율], 출처 글자)]}"""
    import fitz
    page = out.new_page(width=595, height=842)
    tw = fitz.TextWriter(page.rect, color=(0.1, 0.1, 0.1))
    tw.append((28, 30), item.get("title", "종이 원본 대조"), font=font, fontsize=10)
    tw.write_text(page)
    try:
        with open(item["image"], "rb") as f:
            data = f.read()
        im = fitz.open(stream=data, filetype="jpg")
        iw, ih = im[0].rect.width, im[0].rect.height
        im.close()
    except Exception:  # noqa: BLE001
        return
    box = fitz.Rect(28, 40, 567, 812)
    k = min(box.width / iw, box.height / ih)
    ir = fitz.Rect(box.x0, box.y0, box.x0 + iw * k, box.y0 + ih * k)
    page.insert_image(ir, stream=data)
    for r, lab in item.get("marks") or []:
        color = PROV.get(lab)
        if not color:
            continue
        rr = fitz.Rect(ir.x0 + r[0] * ir.width, ir.y0 + r[1] * ir.height, ir.x0 + r[2] * ir.width, ir.y0 + r[3] * ir.height)
        page.draw_rect(rr, color=color, width=1.6 if lab in ("고", "확") else 0.8)
        _prov_mark(page, font, rr, lab)
    _footer(page, font, PROV_LEGEND)


def fill_pdf(template_pdf: str, boxes: list[dict], entries: list[dict], out_path: str, *,
             photo_path=None, gps: bool = False, footer: bool = True, provenance=None, appendix=None) -> dict:
    """entries 하나마다 양식 전체 쪽을 복사해 값을 써 넣고 한 파일로 저장. photo_path(entry, field) → 파일 경로.
    증빙판: provenance(entry) → {항목: 출처 글자(자·인·대·고·확)} 를 칸 모서리에, appendix(entry) → [종이 원본 대조 쪽]."""
    import fitz
    from core.forms import local_time

    font = fitz.Font("cjk")
    tpl = fitz.open(template_pdf)
    n_pages = tpl.page_count
    out = fitz.open()
    warnings: list[str] = []
    ordered = sorted(boxes, key=lambda b: b.get("order", 0))
    kept = {str(b.get("field")) for b in boxes if not (b.get("form") or {}).get("skip")}   # 양식에 든 항목(조건 항목의 기준이 빠졌으면 조건을 보지 않는다)
    for e in entries:
        start = out.page_count
        out.insert_pdf(tpl)
        values = e.get("values") or {}
        prov = (provenance(e) if provenance else None) or {}
        for b in ordered:
            pno = int(b.get("page", 0) or 0)
            mode = b.get("mode") or "text"
            key = b.get("field")
            if pno >= n_pages or mode == "title" or key is None:
                continue
            fm = b.get("form") or {}
            if "grouped" in fm and fm.get("skip"):     # 다른 칸의 묶음('하나만 고르기')에 들어간 √ 칸 — 묶음이 그 칸에 √ 를 찍으니 건드리지 않는다(글 칸은 제 값을 쓴다)
                continue
            si = fm.get("show_if") if fm.get("pick") else None
            if isinstance(si, dict) and str(si.get("field")) in kept:   # 묶음의 글 칸 — 그 선택지를 고르지 않은 기록이면 쓰지 않는다
                sv = values.get(si.get("field"))
                if si.get("value") not in (sv if isinstance(sv, list) else [sv]):
                    continue
            page = out[start + pno]
            try:
                rect = fitz.Rect(float(b["x0"]), float(b["y0"]), float(b["x1"]), float(b["y1"]))
            except (KeyError, TypeError, ValueError):
                continue
            v = values.get(key)
            marks = (b.get("form") or {}).get("marks") or []
            if marks and mode not in ("check", "image", "table"):
                _fill_choice(page, font, marks, v)
                continue
            if mode == "check":
                _clear(page, rect)                      # 예시로 찍힌 √ 가 남지 않게
                if _is_checked(v):
                    _draw_check(page, font, rect)
            elif mode == "image":
                p = photo_path(e, key) if photo_path else None
                _clear(page, rect, photo=True)          # 예시 사진이 남지 않게
                if p and os.path.exists(p):
                    g = photo_gps_of(e, key)            # 촬영 위치가 있으면 사진 아래 띠에 글로(사진은 띠 위에)
                    band = min(10.0, max(7.0, rect.height * 0.12)) if g and rect.height >= 30 else 0.0
                    try:
                        page.insert_image(fitz.Rect(rect.x0 + 1, rect.y0 + 1, rect.x1 - 1, rect.y1 - 1 - band),
                                          filename=p, keep_proportion=True)
                        if band:
                            _photo_caption(page, font, rect, g)
                    except Exception as ex:  # noqa: BLE001
                        warnings.append(f"기록 {e.get('seq')} '{key}': 사진을 넣지 못했습니다({ex})")
            elif mode == "table":
                _fill_table(page, font, template_pdf, pno, rect, b, v, warnings, e.get("seq"))
            else:
                text = _fmt(v)
                if text:
                    _clear(page, rect)                  # 값이 있으면 예시 값을 덮고 쓴다(없으면 양식 그대로)
                if text and not _write_text(page, font, rect, text):
                    warnings.append(f"기록 {e.get('seq')} '{key}': 값이 길어 칸에 일부만 들어갔습니다.")
            if prov.get(key):
                _prov_mark(page, font, rect, prov[key])
        if footer:
            g = ((e.get("meta") or {}).get("gps") or {}) if gps else {}
            if not isinstance(g, dict):
                g = {}                                   # 형식이 틀린 위치는 꼬리말에서 뺀다
            loc = f" · 위치 {g.get('lat')}, {g.get('lon')}" if g.get("lat") is not None else ""
            who = str((e.get("meta") or {}).get("sender") or "").strip()[:40]      # 휴대전화에 적어 둔 보낸 사람
            who = f" · 보낸 사람 {who}" if who else ""
            _footer(out[start], font,
                    f"오토다타 디지털 입력 · 기록 {e.get('seq')} · {local_time(e.get('created', ''))}{who}{loc}"
                    + (" · " + PROV_LEGEND if prov else ""))
        for item in (appendix(e) if appendix else None) or []:
            _proof_page(out, font, item)
    try:
        out.subset_fonts()                     # CJK 글꼴 전체(3MB)가 아니라 쓴 글자만 넣는다(fontTools)
    except Exception:  # noqa: BLE001
        pass
    out.save(out_path, garbage=4, deflate=True)
    pages = out.page_count
    out.close()
    tpl.close()
    return {"path": out_path, "pages": pages, "entries": len(entries), "warnings": warnings}
