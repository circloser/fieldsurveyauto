# -*- coding: utf-8 -*-
"""take t2_flow2 의 정지 그림 만들기(장면 보조 모듈 — 장면이 아니다).

  ① originals3.png      examples 의 작성예시_01~03.pdf 1쪽을 나란히 · 쪽 아래 파일 이름 · 관찰 기록에 적힌 줄에 테두리와 '3줄·2줄·4줄'
  ② excel_full.png      이 take 에서 내려받은 xlsx 를 Excel 이 그린 그대로(열 너비 맞춤 + 메모 펼침) — 시트 전체
     excel_zoom.png     같은 구도를 확대용 해상도로(끝 배율에서 1:1) + 현장사진 열 2~4행으로 가는 배율·위치
  ③ compare_02.png      원본 작성예시_02.pdf 위쪽과 엑셀의 머리글·5·6행을 잘라 붙인 대조 그림(양쪽 '13:00'에 같은 색 테두리)

모든 그림은 2:1(1920×960 의 배수)이고 바탕이 합성 도구의 무대 색과 같다 — `studio.layout("still", image=…, fit="cover")` 로
화면 영역에 그대로 놓인다. 왼쪽 위(36,22)~(…,58)에는 합성이 이름표를 그리므로 그 아래(y ≥ 70)부터 쓴다.

엑셀 → PDF 는 build/demo_video/map_extract/excel_preview.py 의 export_pdf 를 그대로 쓴다(새 Excel 인스턴스 · 읽기 전용 ·
저장 안 함 · 새 인스턴스가 아니면 손대지 않고 멈춤). Excel 창은 띄우지 않는다.

    python -m tools.demo_video.scenes._t2_stills <내려받은 xlsx> <출력 폴더>      # 그림만 따로 만들어 보기
"""
from __future__ import annotations

import bisect
import sys
from pathlib import Path

import fitz
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1920, 960
TOP = 70                                   # 합성이 그리는 왼쪽 위 이름표(y 22~58) 아래
CALLOUT = (194, 37, 92)                    # 화면 강조 테두리와 같은 색(#c2255c)
INK = (30, 33, 38)
EDGE = (197, 205, 191)                     # 종이 테두리(#c5cdbf)
STAGE_TOP, STAGE_BOTTOM = (241, 244, 238), (226, 232, 220)      # 합성 도구의 무대 바탕(#f1f4ee → #e2e8dc)
FONTS = Path(r"C:\Windows\Fonts")
ROOT = Path(__file__).resolve().parents[3]                     # field-survey-db
MAP_EXTRACT = ROOT / "build" / "demo_video" / "map_extract"

# 예제 조사표(595×842pt)의 자리 — examples/template_boxes.json 과 같은 값
FORM_CROP = (40.0, 30.0, 555.0, 772.0)     # 쪽 여백을 조금 잘라 낸 범위
TABLE_X = (60.0, 535.0)                    # 관찰 기록 표의 좌우
ROW0_Y, ROW_H, ROWS = 244.0, 24.0, 5       # 표의 첫 자료 줄 위쪽 · 줄 높이 · 줄 수


def font(size: float, bold: bool = True) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / ("malgunbd.ttf" if bold else "malgun.ttf")), max(6, int(round(size))))


# ---------------------------------------------------------------- 그리기 도우미
def stage(k: float = 1.0) -> Image.Image:
    """무대 바탕(위에서 아래로 옅은 회녹색 그러데이션) — k 배 크기."""
    w, h = int(round(W * k)), int(round(H * k))
    t, b = np.array(STAGE_TOP, np.float32), np.array(STAGE_BOTTOM, np.float32)
    ramp = np.linspace(0, 1, h, dtype=np.float32)[:, None, None]
    return Image.fromarray(np.ascontiguousarray(np.broadcast_to(t + (b - t) * ramp, (h, w, 3)).astype(np.uint8)), "RGB")


def paper(canvas: Image.Image, x: int, y: int, w: int, h: int, k: float = 1.0, radius: float = 3) -> None:
    """종이 한 장 — 흰 바탕 · 옅은 테두리 · 아래로 떨어지는 그림자(합성 도구의 card_shadow 와 같은 느낌)."""
    blur, off = max(2, int(round(20 * k))), int(round(12 * k))
    pad = blur * 2 + off
    sh = Image.new("L", (w + 2 * pad, h + 2 * pad), 0)
    ImageDraw.Draw(sh).rounded_rectangle((pad, pad + off, pad + w - 1, pad + off + h - 1), radius=int(round(radius * k)), fill=66)
    sh = sh.filter(ImageFilter.GaussianBlur(blur))
    canvas.paste(Image.new("RGB", sh.size, (0, 0, 0)), (x - pad, y - pad), sh)
    bw = max(1, int(round(k)))
    ImageDraw.Draw(canvas).rectangle((x - bw, y - bw, x + w - 1 + bw, y + h - 1 + bw), fill=(255, 255, 255), outline=EDGE, width=bw)


def render(page, clip, px_per_pt: float) -> Image.Image:
    """PDF 쪽의 clip(pt) 범위를 px_per_pt 배율로."""
    pix = page.get_pixmap(matrix=fitz.Matrix(px_per_pt, px_per_pt), clip=fitz.Rect(*clip), alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def callout(canvas: Image.Image, box, k: float = 1.0, width: float = 4, radius: float = 10) -> None:
    """강조 테두리 — box(안쪽 범위) 바깥으로 테두리와 옅은 번짐. 화면의 강조 테두리와 같은 색."""
    bw, glow, rad = max(2, int(round(width * k))), max(2, int(round(6 * k))), int(round(radius * k))
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    m = bw + glow
    ov = Image.new("RGBA", (x1 - x0 + 2 * m, y1 - y0 + 2 * m), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    d.rounded_rectangle((0, 0, ov.width - 1, ov.height - 1), radius=rad + m, outline=CALLOUT + (44,), width=glow)
    d.rounded_rectangle((glow, glow, ov.width - 1 - glow, ov.height - 1 - glow), radius=rad + bw, outline=CALLOUT + (255,), width=bw)
    canvas.paste(ov, (x0 - m, y0 - m), ov)


def tag(canvas: Image.Image, xy, text: str, size: float = 28, fill=CALLOUT, fg=(255, 255, 255), anchor: str = "lt",
        pad=(15, 8), radius: float = 10) -> tuple[int, int, int, int]:
    """글자 딱지(둥근 네모 + 굵은 글자). anchor: l·m·r + t·m·b — xy 가 딱지의 어느 점인가. → 딱지 범위"""
    f = font(size)
    tw = int(round(f.getlength(text)))
    asc, desc = f.getmetrics()
    w, h = tw + 2 * pad[0], asc + desc + 2 * pad[1]
    x = xy[0] - {"l": 0, "m": w / 2, "r": w}[anchor[0]]
    y = xy[1] - {"t": 0, "m": h / 2, "b": h}[anchor[1]]
    x, y = int(round(x)), int(round(y))
    sh = Image.new("L", (w + 40, h + 40), 0)
    ImageDraw.Draw(sh).rounded_rectangle((20, 24, 20 + w - 1, 24 + h - 1), radius=int(radius), fill=70)
    sh = sh.filter(ImageFilter.GaussianBlur(6))
    canvas.paste(Image.new("RGB", sh.size, (0, 0, 0)), (x - 20, y - 20), sh)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((x, y, x + w - 1, y + h - 1), radius=int(radius), fill=fill)
    d.text((x + pad[0], y + pad[1]), text, font=f, fill=fg)
    return x, y, x + w, y + h


def file_chip(canvas: Image.Image, cx: float, y: int, name: str, size: float = 25) -> None:
    """파일 이름표(흰 알약 + 빨간 문서 그림 + 이름) — 가운데가 cx."""
    f = font(size)
    tw = int(round(f.getlength(name)))
    asc, desc = f.getmetrics()
    icon_w, gap, px, py = 19, 12, 18, 7
    w, h = px + icon_w + gap + tw + px, asc + desc + 2 * py
    x = int(round(cx - w / 2))
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((x, y, x + w - 1, y + h - 1), radius=h // 2, fill=(255, 255, 255), outline=EDGE, width=1)
    ix, iy, ih, fold = x + px, y + 9, h - 18, 6
    d.polygon([(ix, iy), (ix + icon_w - fold, iy), (ix + icon_w, iy + fold), (ix + icon_w, iy + ih), (ix, iy + ih)], fill=(229, 72, 77))
    d.polygon([(ix + icon_w - fold, iy), (ix + icon_w, iy + fold), (ix + icon_w - fold, iy + fold)], fill=(246, 178, 180))
    d.text((x + px + icon_w + gap, y + py - 1), name, font=f, fill=INK)


# ---------------------------------------------------------------- ① 원본 3장
def filled_rows(page) -> int:
    """관찰 기록 표에 값이 적힌 줄 수(종명 칸에 글자가 있는 줄)."""
    rows = set()
    for x0, y0, x1, y1, text, *_ in page.get_text("words"):
        yc = (y0 + y1) / 2
        if TABLE_X[0] <= x0 < 160 and ROW0_Y < yc < ROW0_Y + ROW_H * ROWS and text.strip():
            rows.add(int((yc - ROW0_Y) // ROW_H))
    return len(rows)


def make_originals(examples: Path, out: Path) -> dict:
    """작성예시_01~03.pdf 1쪽을 나란히 — 쪽 아래 파일 이름, 관찰 기록에 적힌 줄에 테두리와 'n줄'."""
    canvas = stage()
    chip_h, gap_y, bottom = 47, 11, 12
    ph = H - TOP - gap_y - chip_h - bottom
    s = ph / (FORM_CROP[3] - FORM_CROP[1])
    pw = int(round((FORM_CROP[2] - FORM_CROP[0]) * s))
    gap = (W - 3 * pw) / 4.0
    counts = []
    for i in range(3):
        name = f"작성예시_{i + 1:02d}.pdf"
        doc = fitz.open(str(Path(examples) / name))
        try:
            page = doc[0]
            img = render(page, FORM_CROP, s)
            n = filled_rows(page)
        finally:
            doc.close()
        counts.append(n)
        x, y = int(round(gap + i * (pw + gap))), TOP
        paper(canvas, x, y, img.width, img.height)
        canvas.paste(img, (x, y))
        # 적힌 줄(자료 줄만) 둘레에 테두리
        bx0 = x + (TABLE_X[0] - FORM_CROP[0]) * s - 3
        bx1 = x + (TABLE_X[1] - FORM_CROP[0]) * s + 3
        by0 = y + (ROW0_Y - FORM_CROP[1]) * s - 2
        by1 = y + (ROW0_Y + ROW_H * n - FORM_CROP[1]) * s + 2
        callout(canvas, (bx0, by0, bx1, by1), width=4, radius=7)
        tag(canvas, (bx1 + 12, (by0 + by1) / 2), f"{n}줄", size=30, anchor="rm")
        file_chip(canvas, x + img.width / 2, y + img.height + gap_y, name)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(str(out))
    return {"path": out, "rows": counts, "page_px": (pw, int(round(ph))), "px_per_pt": round(s, 3)}


# ---------------------------------------------------------------- ② 엑셀 → PDF → 시트의 자리
def excel_to_pdf(xlsx: Path, pdf: Path) -> dict:
    """내려받은 xlsx 를 새 Excel 인스턴스로 PDF 한 쪽에(가로 · 한 쪽 너비 · 눈금선 · 행열 머리글 · 열 너비 맞춤 · 메모 펼침).
    조사 때 검증한 excel_preview.export_pdf 를 그대로 부른다(안전장치 포함)."""
    if str(MAP_EXTRACT) not in sys.path:
        sys.path.insert(0, str(MAP_EXTRACT))
    import excel_preview  # noqa: E402 — build/demo_video/map_extract/excel_preview.py
    pdf = Path(pdf)
    pdf.parent.mkdir(parents=True, exist_ok=True)
    return excel_preview.export_pdf(Path(xlsx).resolve(), pdf.resolve(), gridlines=True, headings=True, notes=True, autofit=True)


def _cluster(vals: list[float], tol: float = 1.0) -> list[float]:
    out: list[list[float]] = []
    for v in sorted(vals):
        if out and v - out[-1][-1] < tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(g) / len(g) for g in out]


def _col_name(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_sheet(pdf: Path) -> dict:
    """Excel 이 내보낸 PDF 에서 시트의 자리(pt)를 읽는다 — 열·행 경계(눈금선), 머리글 이름, 주황 칸, 메모 상자."""
    doc = fitz.open(str(pdf))
    try:
        page = doc[0]
        words = page.get_text("words")
        vx, hy, fills = [], [], []
        for d in page.get_drawings():
            if d.get("fill"):
                fills.append((tuple(d["fill"]), fitz.Rect(d["rect"])))
            for it in d["items"]:
                if it[0] == "l":
                    a, b = it[1], it[2]
                    if abs(a.x - b.x) < 0.05 and abs(a.y - b.y) > 2:
                        vx.append(a.x)
                    elif abs(a.y - b.y) < 0.05 and abs(a.x - b.x) > 2:
                        hy.append(a.y)
                elif it[0] == "re":
                    r = it[1]
                    if r.width < 1.5 and r.height > 2:
                        vx.append((r.x0 + r.x1) / 2)
                    elif r.height < 1.5 and r.width > 2:
                        hy.append((r.y0 + r.y1) / 2)
        xs, ys = _cluster(vx), _cluster(hy)
        if len(xs) < 4 or len(ys) < 4:
            raise RuntimeError(f"엑셀 PDF 에서 눈금선을 찾지 못했습니다(세로 {len(xs)} · 가로 {len(ys)})")
        # 눈금선: xs[0] 왼쪽 끝 · xs[1] 줄 번호 칸의 오른쪽 · 그 뒤로 열마다 오른쪽 경계 / ys[0] 위쪽 끝 · ys[1] 열 글자 줄의 아래 · 그 뒤로 줄마다
        letters = [_col_name(i) for i in range(len(xs) - 2)]
        cols = {c: (xs[i + 1], xs[i + 2]) for i, c in enumerate(letters)}
        rows = {n: (ys[n], ys[n + 1]) for n in range(1, len(ys) - 1)}
        chars = [(ch["bbox"], ch["c"]) for blk in page.get_text("rawdict")["blocks"] for ln in blk.get("lines", [])
                 for sp in ln["spans"] for ch in sp["chars"]]
        seen_letters = sorted({c for (x0, y0, x1, y1), c in chars if (y0 + y1) / 2 < ys[1] and (x0 + x1) / 2 > xs[1] and c.isalpha()})
        seen_rows = sorted({int(w[4]) for w in words if (w[0] + w[2]) / 2 < xs[1] and (w[1] + w[3]) / 2 > ys[1] and w[4].isdigit()})
        if len(letters) <= 26 and seen_letters != letters:
            raise RuntimeError(f"엑셀 PDF 의 열 글자와 눈금선 수가 맞지 않습니다: 글자 {seen_letters} · 눈금선으로 센 열 {len(letters)}")
        if seen_rows != sorted(rows):
            raise RuntimeError(f"엑셀 PDF 의 줄 번호와 눈금선 수가 맞지 않습니다: 번호 {seen_rows} · 눈금선으로 센 줄 {len(rows)}")
        r1 = rows[1]
        parts: dict[str, list] = {}
        for (x0, y0, x1, y1), c in chars:
            xc, yc = (x0 + x1) / 2, (y0 + y1) / 2
            if r1[0] < yc < r1[1] and xc > xs[1]:
                i = bisect.bisect_right(xs, xc) - 2
                if 0 <= i < len(letters):
                    parts.setdefault(letters[i], []).append((x0, c))
        heads = {c: " ".join("".join(ch for _, ch in sorted(v)).split()) for c, v in parts.items()}
        near = lambda f, t: all(abs(a - b) < 0.035 for a, b in zip(f[:3], t))          # noqa: E731
        orange = [r for f, r in fills if near(f, (1.0, 0.914, 0.847))]
        notes = [r for f, r in fills if near(f, (1.0, 1.0, 0.882))]
        images = [page.get_image_bbox(im) for im in page.get_images(full=True)]
        return {"page": (page.rect.width, page.rect.height), "pages": len(doc), "xs": xs, "ys": ys, "cols": cols, "rows": rows,
                "letters": letters, "heads": heads, "sheet": (xs[0], ys[0], xs[-1], ys[-1]),
                "orange": [tuple(r) for r in orange], "notes": [tuple(r) for r in notes],
                "images": [tuple(r) for r in images if r.width > 12 and r.height > 12]}
    finally:
        doc.close()


def col_of(g: dict, name: str) -> str:
    """머리글 이름(띄어쓰기 무시)으로 열 글자를 찾는다."""
    want = name.replace(" ", "")
    for c in g["letters"]:
        if g["heads"].get(c, "").replace(" ", "") == want:
            return c
    raise KeyError(f"엑셀에 '{name}' 열이 없습니다: {g['heads']}")


# ---------------------------------------------------------------- ② 받은 엑셀 — 전체 · 확대용
def excel_layout(g: dict) -> dict:
    """시트 전체를 화면 영역(1920×960)에 놓는 자리 — 폭에 맞추고 이름표 아래에 둔다."""
    sx0, sy0, sx1, sy1 = g["sheet"]
    clip = (sx0 - 0.6, sy0 - 0.6, sx1 + 0.6, sy1 + 0.6)
    wpt, hpt = clip[2] - clip[0], clip[3] - clip[1]
    f = min((W - 2 * 20) / wpt, (H - TOP - 22) / hpt)
    w, h = wpt * f, hpt * f
    x0 = (W - w) / 2
    y0 = TOP + max(0.0, (H - TOP - 22 - h) * 0.25)
    return {"clip": clip, "f": f, "x0": x0, "y0": y0, "w": w, "h": h}


def excel_canvas(page, lay: dict, k: float = 1.0) -> Image.Image:
    """시트 전체 그림 — k 배 크기(같은 구도)."""
    canvas = stage(k)
    img = render(page, lay["clip"], lay["f"] * k)
    x, y = int(round(lay["x0"] * k)), int(round(lay["y0"] * k))
    paper(canvas, x, y, img.width, img.height, k)
    canvas.paste(img, (x, y))
    return canvas


def photo_zoom(g: dict, lay: dict, photo_col: str, rows=(2, 4)) -> dict:
    """현장사진 열의 rows 줄로 가는 확대 — 왼쪽은 사진 열 바로 앞 열부터, 오른쪽은 시트 끝까지, 아래는 rows 끝 줄까지
    (그 아래 사진 없는 줄은 구도 밖). → 배율 z, 가운데에 올 지점 pan(0~1), 확대했을 때 보이는 범위(1배 화면 좌표)."""
    letters = g["letters"]
    i = letters.index(photo_col)
    left_col = letters[max(0, i - 1)]
    px = lambda x: lay["x0"] + (x - lay["clip"][0]) * lay["f"]          # noqa: E731
    py = lambda y: lay["y0"] + (y - lay["clip"][1]) * lay["f"]          # noqa: E731
    xl = max(0.0, px(g["cols"][left_col][0]) - 10)
    xr = min(float(W), px(g["sheet"][2]) + 14)
    bottom = py(g["rows"][rows[1]][1]) - 2.0           # 끝 줄의 아래 눈금선 바로 위(다음 줄의 빈 사진 테두리가 걸치지 않게)
    z = max(W / (xr - xl), H / bottom)                 # 아래가 rows 끝 줄을 넘지 않게(위는 화면 맨 위까지)
    ww, wh = W / z, H / z
    right = min(float(W), xr)
    left = max(0.0, right - ww)
    top = max(0.0, bottom - wh)
    return {"z": z, "pan": ((left + ww / 2) / W, (top + wh / 2) / H), "window": (left, top, left + ww, top + wh),
            "from_col": left_col}


def make_excel_views(pdf: Path, out_dir: Path, photo_header: str = "현장사진") -> dict:
    """엑셀 PDF → excel_full.png(1920×960) · excel_zoom.png(끝 배율 해상도) + 확대 값."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    g = parse_sheet(pdf)
    lay = excel_layout(g)
    col = col_of(g, photo_header)
    zm = photo_zoom(g, lay, col)
    hz = int(round(H * zm["z"]))
    k = hz / H                                          # 확대용 그림의 배율(끝 배율과 같다 → 멈춘 화면이 1:1)
    doc = fitz.open(str(pdf))
    try:
        page = doc[0]
        full = out_dir / "excel_full.png"
        excel_canvas(page, lay, 1.0).save(str(full))
        zoom = out_dir / "excel_zoom.png"
        big = excel_canvas(page, lay, k)
        if big.size != (2 * hz, hz):
            big = big.crop((0, 0, 2 * hz, hz)) if big.width >= 2 * hz and big.height >= hz else big.resize((2 * hz, hz), Image.LANCZOS)
        big.save(str(zoom))
    finally:
        doc.close()
    return {"full": full, "zoom_image": zoom, "zoom": k, "pan": zm["pan"], "window": zm["window"], "photo_col": col,
            "from_col": zm["from_col"], "geom": g, "layout": lay,
            "font_px": round(_main_font_pt(pdf) * lay["f"], 1)}


def _main_font_pt(pdf: Path) -> float:
    doc = fitz.open(str(pdf))
    try:
        sizes: dict[float, int] = {}
        for b in doc[0].get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                for sp in ln.get("spans", []):
                    if sp["text"].strip():
                        sizes[round(sp["size"], 2)] = sizes.get(round(sp["size"], 2), 0) + len(sp["text"])
        return max(sizes.items(), key=lambda kv: kv[1])[0] if sizes else 0.0
    finally:
        doc.close()


# ---------------------------------------------------------------- ③ 원본과 엑셀 대조
def make_compare(excel_pdf: Path, original_pdf: Path, out: Path, value: str = "13:00", upto: str = "행동") -> dict:
    """왼쪽 위: 원본 조사표의 위쪽(조사지역 ~ 관찰 기록에 적힌 줄) · 오른쪽 아래: 엑셀의 머리글 줄과 주황 칸이 있는 줄들
    (왼쪽 끝 ~ upto 열, 없으면 메모가 끝나는 열까지). 양쪽의 value('13:00')에 같은 색 테두리."""
    g = parse_sheet(excel_pdf)
    canvas = stage()
    left_x, right_x, bottom_y, gap = 40, W - 40, H - 28, 30
    # ---- 엑셀 띠: 열 글자 줄 + 1행(머리글 줄) + 주황 칸이 있는 줄들
    if not g["orange"]:
        raise RuntimeError("엑셀 PDF 에서 주황 칸을 찾지 못했습니다")
    hit_rows = sorted({r for r, (y0, y1) in g["rows"].items() for o in g["orange"] if y0 - 0.5 <= (o[1] + o[3]) / 2 <= y1 + 0.5})
    sx0, sy0, sx1, _sy1 = g["sheet"]
    y_a = (sy0 - 0.6, g["rows"][1][1] + 0.45)
    y_b = (g["rows"][hit_rows[0]][0] - 0.45, g["rows"][hit_rows[-1]][1] + 0.6)
    need_right = max([o[2] for o in g["orange"]] + [nr[2] for nr in g["notes"]]) + 0.5
    try:
        need_right = max(need_right, g["cols"][col_of(g, upto)][1] - 0.2)
    except KeyError:
        pass
    edge = next((x for x in g["xs"] if x >= need_right), sx1)
    last_col = next((c for c in g["letters"] if abs(g["cols"][c][1] - edge) < 0.3), g["letters"][-1])
    x_l, x_r = sx0 - 0.6, edge + 0.6
    f_r = 1700.0 / (x_r - x_l)
    doc = fitz.open(str(excel_pdf))
    try:
        page = doc[0]
        img_a = render(page, (x_l, y_a[0], x_r, y_a[1]), f_r)
        img_b = render(page, (x_l, y_b[0], x_r, y_b[1]), f_r)
    finally:
        doc.close()
    wr, hr = max(img_a.width, img_b.width), img_a.height + img_b.height
    xr, yr = right_x - wr, bottom_y - hr
    # ---- 원본(작성예시_02.pdf): 제목 아래부터 적힌 줄 끝까지
    yl = TOP + 4
    doc = fitz.open(str(original_pdf))
    try:
        page = doc[0]
        n = max(1, filled_rows(page))
        crop = (46.0, 68.5, 549.0, ROW0_Y + ROW_H * n + 1.3)
        s_l = min(1100.0 / (crop[2] - crop[0]), (yr - gap - yl) / (crop[3] - crop[1]))
        img_l = render(page, crop, s_l)
        hit = [w for w in page.get_text("words") if w[4] == value and w[1] < 200]
        if not hit:
            raise RuntimeError(f"원본 조사표에서 '{value}' 를 찾지 못했습니다")
        vx0, vy0, vx1, vy1 = hit[0][:4]
    finally:
        doc.close()
    xl = left_x
    paper(canvas, xl, yl, img_l.width, img_l.height)
    canvas.paste(img_l, (xl, yl))
    box_l = (xl + (vx0 - crop[0] - 6) * s_l, yl + (vy0 - crop[1] - 3.5) * s_l, xl + (vx1 - crop[0] + 6) * s_l, yl + (vy1 - crop[1] + 3.5) * s_l)
    callout(canvas, box_l, width=4, radius=8)
    tag(canvas, (xl + 14, yl + 9), "원본 조사표", size=26, fill=INK, anchor="lt", pad=(14, 6))
    # ---- 엑셀 띠 붙이기
    paper(canvas, xr, yr, wr, hr)
    canvas.paste(img_a, (xr, yr))
    canvas.paste(img_b, (xr, yr + img_a.height))
    ox0, oy0 = min(o[0] for o in g["orange"]), min(o[1] for o in g["orange"])
    ox1, oy1 = max(o[2] for o in g["orange"]), max(o[3] for o in g["orange"])
    box_r = (xr + (ox0 - x_l) * f_r, yr + img_a.height + (oy0 - y_b[0]) * f_r, xr + (ox1 - x_l) * f_r, yr + img_a.height + (oy1 - y_b[0]) * f_r)
    callout(canvas, box_r, width=4, radius=6)
    tag(canvas, (xr + wr, yr - 12), "엑셀", size=26, fill=INK, anchor="rb", pad=(14, 6))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(str(out))
    return {"path": out, "rows": hit_rows, "left": (xl, yl, img_l.width, img_l.height), "right": (xr, yr, wr, hr),
            "px_per_pt": (round(s_l, 3), round(f_r, 3)), "last_col": last_col, "orange_cells": len(g["orange"]), "notes": len(g["notes"])}


# ---------------------------------------------------------------- 한꺼번에(장면에서 부른다)
def make_excel_stills(xlsx: Path | None, examples: Path, out_dir: Path, pdf: Path | None = None) -> dict:
    """내려받은 xlsx → 엑셀 PDF → 전체 · 확대용 · 대조 그림. Excel 은 한 번만 띄운다(pdf 를 주면 띄우지 않고 그 PDF 로)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    info = {}
    if pdf is None:
        pdf = out_dir / "excel_sheet.pdf"
        info = excel_to_pdf(xlsx, pdf)
    views = make_excel_views(pdf, out_dir)
    cmp_ = make_compare(pdf, Path(examples) / "작성예시_02.pdf", out_dir / "compare_02.png")
    return {"excel": info, "pdf": Path(pdf), **views, "compare": cmp_["path"], "compare_info": cmp_}


if __name__ == "__main__":
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    ex = ROOT / "examples"
    o = make_originals(ex, out / "originals3.png")
    print("originals:", o)
    r = make_excel_stills(None, ex, out, pdf=src) if src.suffix.lower() == ".pdf" else make_excel_stills(src, ex, out)
    g = r.pop("geom")
    print("excel:", {k: v for k, v in r["excel"].items() if k.startswith(("excel_pids", "t_", "used", "sheets", "shapes", "comments"))})
    print("heads:", g["heads"])
    print("pages:", g["pages"], "orange:", g["orange"], "notes:", g["notes"])
    print("views:", {k: r[k] for k in ("full", "zoom_image", "zoom", "pan", "window", "photo_col", "from_col", "font_px")})
    print("compare:", r["compare_info"])
