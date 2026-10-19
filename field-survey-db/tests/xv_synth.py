"""종이 원본 대조 시험용 — 빈 양식 PDF 에 '손으로 쓴 것처럼' 값을 적고 스캔·사진처럼 비틀어 원본 그림을 만든다.

글씨: 휴먼편지체(한컴 오피스와 함께 깔리는 손글씨 느낌 글꼴)가 있으면 그것, 없으면 PyMuPDF 내장 한글 글꼴.
값은 view(쪽 비율 칸 자리)로 칸 안에 적는다 — 칸 왼쪽 6% · 세로 가운데, 칸 높이의 55% 크기, 파란 펜.
비틀기: 회전(도) · 원근(모서리 이동 비율) · 흐림 · 잡음 · JPEG 압축. 사진처럼 하려면 어두운 바탕 위에 종이를 놓는다.
"""
from __future__ import annotations

import math
import os
import random

PEN = (0.08, 0.16, 0.55)
HAND_FONT = r"C:\Windows\Fonts\HMFMPYUN.TTF"


def _font_args():
    if os.path.exists(HAND_FONT):
        return {"fontname": "hand", "fontfile": HAND_FONT}
    return {"fontname": "korea"}


def fill_pdf(blank_pdf: str, out_pdf: str, view: dict, fields: list[dict], values: dict, *, seed: int = 0) -> None:
    """빈 양식에 값을 적은 PDF. values: {항목: 값} — 체크 True, 고르기 [선택지], 표 [{열: 값}]."""
    import fitz
    rnd = random.Random(seed)
    doc = fitz.open(blank_pdf)
    fa = _font_args()
    byk = {f["key"]: f for f in fields}
    for k, v in values.items():
        it = (view.get("items") or {}).get(k)
        f = byk.get(k)
        if not it or not f:
            continue
        page = doc[int(it["p"])]
        W, H = page.rect.width, page.rect.height

        def write(r, text):
            x0, y0, x1, y1 = r[0] * W, r[1] * H, r[2] * W, r[3] * H
            size = max(7.0, min(14.0, (y1 - y0) * 0.55))
            x = x0 + (x1 - x0) * 0.06 + rnd.uniform(0, 3)
            y = (y0 + y1) / 2 + size * 0.35 + rnd.uniform(-1, 1)
            page.insert_text((x, y), str(text), fontsize=size, color=PEN, **fa)

        def tick(r):
            x0, y0, x1, y1 = r[0] * W, r[1] * H, r[2] * W, r[3] * H
            w, h = x1 - x0, y1 - y0
            sh = page.new_shape()
            sh.draw_polyline([(x0 + w * 0.1, y0 + h * 0.5), (x0 + w * 0.4, y1 - h * 0.05), (x1 + w * 0.15, y0 - h * 0.25)])
            sh.finish(color=PEN, width=1.6, closePath=False)
            sh.commit()

        def ring(r):
            x0, y0, x1, y1 = r[0] * W, r[1] * H, r[2] * W, r[3] * H
            sh = page.new_shape()
            sh.draw_oval(fitz.Rect(x0 - 4, y0 - 3, x1 + 4, y1 + 3))
            sh.finish(color=PEN, width=1.4)
            sh.commit()

        t = f["type"]
        if t == "check":
            if v is True:
                tick(it.get("sq") or it["r"])
        elif t == "choice" and it.get("marks"):
            for m in it["marks"]:
                if m["label"] in (v if isinstance(v, list) else [v]):
                    (ring if m.get("circle") else tick)(m["r"])
        elif t == "table" and it.get("cells"):
            cols = f.get("columns") or ["값"]
            for ri, row in enumerate(v or []):
                if ri >= len(it["cells"]["rows"]):
                    break
                ry = it["cells"]["rows"][ri]
                for ci, c in enumerate(cols):
                    s = str(row.get(c, "") or "")
                    if s and ci < len(it["cells"]["cols"]):
                        cx = it["cells"]["cols"][ci]
                        write([cx[0], ry[0], cx[1], ry[1]], s)
        else:
            s = ", ".join(v) if isinstance(v, list) else str(v)
            if s:
                write(it["r"], s)
    doc.save(out_pdf)
    doc.close()


def render(pdf: str, page: int = 0, dpi: int = 200):
    import cv2
    import fitz
    import numpy as np
    doc = fitz.open(pdf)
    pix = doc[page].get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    doc.close()
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def distort(img, *, angle: float = 0.0, persp: float = 0.0, blur: float = 0.0, noise: float = 0.0,
            jpeg: int = 0, photo: bool = False, seed: int = 0):
    """비튼 그림과 참 변환 T(원래 그림 픽셀 → 비튼 그림 픽셀, 3×3)."""
    import cv2
    import numpy as np
    rng = np.random.default_rng(seed)
    h, w = img.shape[:2]
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    jit = (rng.uniform(-1, 1, (4, 2)) * persp * np.array([w, h])).astype(np.float32)
    dst = src + jit
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    ctr = np.array([w / 2, h / 2], np.float32)
    dst = ((dst - ctr) @ np.array([[c, s], [-s, c]], np.float32).T) + ctr
    if photo:                                       # 어두운 책상 위 종이 — 둘레를 넓힌다
        dst = dst * 0.78 + np.array([w * 0.11, h * 0.09], np.float32)
        T = cv2.getPerspectiveTransform(src, dst)
        out = cv2.warpPerspective(img, T, (w, h), borderMode=cv2.BORDER_CONSTANT, borderValue=(48, 52, 58))
        grad = np.linspace(0.85, 1.05, w, dtype=np.float32)[None, :, None]
        out = np.clip(out.astype(np.float32) * grad, 0, 255).astype(np.uint8)
    else:
        T = cv2.getPerspectiveTransform(src, dst)
        out = cv2.warpPerspective(img, T, (w, h), borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    if blur:
        out = cv2.GaussianBlur(out, (0, 0), blur)
    if noise:
        out = np.clip(out.astype(np.float32) + rng.normal(0, noise, out.shape), 0, 255).astype(np.uint8)
    if jpeg:
        ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, jpeg])
        out = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    return out, T.astype(np.float64)
