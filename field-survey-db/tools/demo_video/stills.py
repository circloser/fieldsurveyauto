# -*- coding: utf-8 -*-
"""내려받은 결과물(PDF · 엑셀)을 그림(PNG)으로 — still 배치에서 보여 주려고.

    from tools.demo_video.stills import pdf_to_png, xlsx_to_png
    png = pdf_to_png("조사표.pdf", "build/demo_video/takes/s30/stills/a.png", page=0, dpi=150)
    png = xlsx_to_png("결과.xlsx", "…/b.png", sheet=0, max_rows=28, max_cols=12, title="조사 결과.xlsx")

엑셀 그림은 표 계산 프로그램 화면처럼(열 머리글 A·B·C, 줄 번호, 시트 탭) 그린 것이지 실제 엑셀 창을 찍은 것은 아니다.
출력 경로는 ASCII 여야 한다(입력 파일 이름은 한글이어도 된다).
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path

from PIL import Image, ImageDraw

from .compose import fit_text, font, rgb, text_w


def pdf_to_png(pdf, out, page: int = 0, dpi: int = 150) -> Path:
    import fitz
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(str(pdf))
    try:
        pix = doc[min(page, len(doc) - 1)].get_pixmap(dpi=dpi, alpha=False)
        Image.frombytes("RGB", (pix.width, pix.height), pix.samples).save(str(out))
    finally:
        doc.close()
    return out


def _cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return f"{v:.10g}"
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        s = v.isoformat(sep=" ") if isinstance(v, _dt.datetime) else v.isoformat()
        return s[:-9] if s.endswith(" 00:00:00") else s
    return str(v).replace("\r", " ").replace("\n", " ")


def _col_name(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def xlsx_to_png(xlsx, out, sheet: str | int | None = None, max_rows: int = 28, max_cols: int = 12, title: str | None = None,
                max_width: int = 1780) -> Path:
    """엑셀 시트 하나를 표 그림으로. sheet = 시트 이름 또는 순번(없으면 첫 시트). 수식 칸은 저장된 계산값을, 없으면 수식을 보여 준다."""
    from openpyxl import load_workbook
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb = load_workbook(str(xlsx), data_only=True)
    wbf = load_workbook(str(xlsx), data_only=False)
    names = wb.sheetnames
    name = names[sheet] if isinstance(sheet, int) else (sheet if sheet in names else names[0])
    ws, wsf = wb[name], wbf[name]
    nrows, ncols = min(max_rows, max(1, ws.max_row)), min(max_cols, max(1, ws.max_column))
    f, fb, fh = font(20, 500), font(20, 700), font(17, 600)
    row_h, head_h, num_w = 34, 30, 54
    widths = []
    for c in range(ncols):
        letter = _col_name(c)
        dim = ws.column_dimensions.get(letter)
        w = (dim.width if dim is not None and dim.width else 9.0) * 11.0 + 12
        longest = 0.0
        for r in range(1, nrows + 1):
            v = ws.cell(r, c + 1).value
            if v is None:
                v = wsf.cell(r, c + 1).value
            longest = max(longest, text_w(_cell_text(v), fb))
        widths.append(int(min(380, max(70, w, min(longest + 22, 380)))))
    total = num_w + sum(widths)
    if total > max_width:                       # 넓으면 열을 고르게 줄인다
        k = (max_width - num_w) / sum(widths)
        widths = [max(60, int(w * k)) for w in widths]
        total = num_w + sum(widths)
    title_h, tab_h = 46, 40
    W, H = total + 2, title_h + head_h + nrows * row_h + tab_h + 2
    im = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W, title_h), fill=rgb("#1f7244"))
    d.text((16, title_h / 2), fit_text(title or Path(str(xlsx)).name, font(21, 650), W - 32), font=font(21, 650), fill=(255, 255, 255), anchor="lm")
    y0 = title_h
    d.rectangle((0, y0, W, y0 + head_h), fill=rgb("#f1f3f4"))
    d.rectangle((0, y0, num_w, y0 + head_h + nrows * row_h), fill=rgb("#f1f3f4"))
    x = num_w
    xs = []
    for c, w in enumerate(widths):
        xs.append(x)
        d.text((x + w / 2, y0 + head_h / 2), _col_name(c), font=fh, fill=rgb("#5f6368"), anchor="mm")
        x += w
    merged = {}
    for rng in ws.merged_cells.ranges:
        if rng.min_row <= nrows and rng.min_col <= ncols:
            merged[(rng.min_row, rng.min_col)] = (min(rng.max_row, nrows), min(rng.max_col, ncols))
            for r in range(rng.min_row, min(rng.max_row, nrows) + 1):
                for c in range(rng.min_col, min(rng.max_col, ncols) + 1):
                    if (r, c) != (rng.min_row, rng.min_col):
                        merged[(r, c)] = None
    grid = rgb("#d5d9dd")
    for r in range(1, nrows + 1):
        y = y0 + head_h + (r - 1) * row_h
        d.text((num_w / 2, y + row_h / 2), str(r), font=fh, fill=rgb("#5f6368"), anchor="mm")
        for c in range(1, ncols + 1):
            span = merged.get((r, c), (r, c))
            if span is None:
                continue
            x0, x1 = xs[c - 1], xs[span[1] - 1] + widths[span[1] - 1]
            y1 = y0 + head_h + span[0] * row_h
            cell = ws.cell(r, c)
            fill = None
            try:
                if cell.fill is not None and cell.fill.patternType == "solid":
                    argb = cell.fill.fgColor.rgb
                    if isinstance(argb, str) and len(argb) == 8 and argb[2:].upper() != "000000":
                        fill = rgb("#" + argb[2:])
            except Exception:  # noqa: BLE001
                fill = None
            d.rectangle((x0, y, x1, y1), fill=fill or (255, 255, 255), outline=grid)
            v = cell.value
            if v is None:
                v = wsf.cell(r, c).value
            s = _cell_text(v)
            if not s:
                continue
            bold = bool(cell.font is not None and cell.font.b)
            ff = fb if bold else f
            s = fit_text(s, ff, x1 - x0 - 14)
            ink = rgb("#202124")
            try:                                   # 글자색: 칸에 정한 색, 없으면 바탕이 어두울 때 흰색
                argb = cell.font.color.rgb if cell.font is not None and cell.font.color is not None else None
                if isinstance(argb, str) and len(argb) == 8:
                    ink = rgb("#" + argb[2:])
                elif fill and (fill[0] * 299 + fill[1] * 587 + fill[2] * 114) / 1000 < 140:
                    ink = (255, 255, 255)
            except Exception:  # noqa: BLE001
                pass
            num = isinstance(v, (int, float)) and not isinstance(v, bool)
            align = getattr(cell.alignment, "horizontal", None)
            if align in ("center", "centerContinuous"):
                d.text(((x0 + x1) / 2, (y + y1) / 2), s, font=ff, fill=ink, anchor="mm")
            elif num or align == "right":
                d.text((x1 - 8, (y + y1) / 2), s, font=ff, fill=ink, anchor="rm")
            else:
                d.text((x0 + 8, (y + y1) / 2), s, font=ff, fill=ink, anchor="lm")
    d.line((num_w, y0, num_w, y0 + head_h + nrows * row_h), fill=rgb("#bcc1c6"))
    d.line((0, y0 + head_h, W, y0 + head_h), fill=rgb("#bcc1c6"))
    ty = H - tab_h
    d.rectangle((0, ty, W, H), fill=rgb("#f1f3f4"))
    d.line((0, ty, W, ty), fill=rgb("#bcc1c6"))
    tx = 12
    for n in names:
        label = fit_text(n, fh, 220)
        tw = int(text_w(label, fh)) + 28
        if tx + tw > W - 10:
            d.text((tx, ty + tab_h / 2), "…", font=fh, fill=rgb("#5f6368"), anchor="lm")
            break
        if n == name:
            d.rectangle((tx, ty, tx + tw, H - 6), fill=(255, 255, 255), outline=rgb("#bcc1c6"))
            d.line((tx, H - 7, tx + tw, H - 7), fill=rgb("#1f7244"), width=3)
            d.text((tx + tw / 2, ty + tab_h / 2 - 3), label, font=fh, fill=rgb("#1f7244"), anchor="mm")
        else:
            d.text((tx + tw / 2, ty + tab_h / 2 - 3), label, font=fh, fill=rgb("#5f6368"), anchor="mm")
        tx += tw + 4
    d.rectangle((0, 0, W - 1, H - 1), outline=rgb("#bcc1c6"))
    im.save(str(out))
    return out
