# -*- coding: utf-8 -*-
"""합성 — 녹화한 take(들)를 30fps 1920×1080 프레임으로 그려 H.264 mp4 로 만든다.

  출력 시각 → (take, 원본 시각) 대응(잘라 낸 구간·배속 반영) → 쪽마다 그 시각 이전의 가장 최근 프레임 →
  배치(pc · split · phone · still · card)에 따라 붙이고 → 커서·누름 물결·터치·파일 이름표·대화 상자를 덧그리고 →
  아래 120px 자막 띠(자막 최대 2줄 + 왼쪽 단계 표시) + 배속 표시.
  바뀐 것이 없으면 앞 프레임(같은 배열)을 그대로 돌려줘 인코더가 색 변환을 건너뛴다.
  장면 사이 0.4초 교차 전환, 배치 0.3초·자막 0.2초 페이드, 영상 맨 끝 1초 정지.

    python tools/demo_video/compose.py --takes s10_intro,s20_flow1 --out build/demo_video/out/demo.mp4
"""
from __future__ import annotations

import bisect
import json
import math
import sys
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tools.demo_video"

from .common import BAND_H, FPS, H, ROOT, SCREEN_H, TAKES, W, log, move_point, read_len, read_time  # noqa: E402
from .encode import DEFAULT_BITRATE, DEFAULT_QUALITY, MIN_QUALITY, EncodeError, H264Writer, probe, psnr, read_frames  # noqa: E402

XFADE = 0.4            # 장면 사이 교차 전환
LAYOUT_FADE = 0.3
CAPTION_FADE = 0.2
TAIL = 1.0             # 영상 맨 끝 정지
PRETENDARD = ROOT / "static" / "fonts" / "PretendardVariable.woff2"
MALGUN = Path(r"C:\Windows\Fonts")


def bgr(hexcolor: str) -> tuple[int, int, int]:
    h = hexcolor.lstrip("#")
    return int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16)


def rgb(hexcolor: str) -> tuple[int, int, int]:
    h = hexcolor.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


INK, LIME, GREEN, CALLOUT = "#1e2126", "#7dc242", "#4e9f2f", "#c2255c"
BAND_BG, BAND_LINE = "#15181c", "#2b3037"
STAGE_TOP, STAGE_BOTTOM = "#f1f4ee", "#e2e8dc"


# ---------------------------------------------------------------- 글꼴 · 글자 그림
@lru_cache(maxsize=64)
def font(size: int, weight: int = 600) -> ImageFont.FreeTypeFont:
    try:
        f = ImageFont.truetype(str(PRETENDARD), size)
        try:
            f.set_variation_by_axes([weight])
        except Exception:  # noqa: BLE001
            pass
        return f
    except Exception:  # noqa: BLE001
        for name in (("malgunbd.ttf",) if weight >= 600 else ("malgun.ttf",)) + ("malgun.ttf", "arial.ttf"):
            try:
                return ImageFont.truetype(str(MALGUN / name), size)
            except OSError:
                continue
        return ImageFont.load_default()


def text_w(text: str, f) -> float:
    return f.getlength(text)


def fit_text(text: str, f, max_w: float) -> str:
    """넘치면 끝을 … 로 줄인다."""
    if text_w(text, f) <= max_w:
        return text
    while len(text) > 1 and text_w(text + "…", f) > max_w:
        text = text[:-1]
    return text.rstrip() + "…"


def wrap_text(text: str, f, max_w: float) -> list[str]:
    """공백에서만 줄을 바꾼다(한글 어절이 끊기지 않게). 한 어절이 너무 길면 글자에서 끊는다."""
    out: list[str] = []
    for para in str(text).split("\n"):
        line = ""
        for word in para.split(" "):
            trial = (line + " " + word) if line else word
            if text_w(trial, f) <= max_w:
                line = trial
                continue
            if line:
                out.append(line)
            while text_w(word, f) > max_w and len(word) > 1:
                k = len(word)
                while k > 1 and text_w(word[:k], f) > max_w:
                    k -= 1
                out.append(word[:k])
                word = word[k:]
            line = word
        out.append(line)
    return out


def to_bgra(im: Image.Image) -> np.ndarray:
    a = np.asarray(im.convert("RGBA"))
    return np.ascontiguousarray(a[:, :, [2, 1, 0, 3]])


def blit(dst: np.ndarray, spr: np.ndarray, x: float, y: float, opacity: float = 1.0) -> None:
    """BGRA 그림을 dst(BGR) 위에 알파 합성(가장자리는 잘라 낸다)."""
    x, y = int(round(x)), int(round(y))
    h, w = spr.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(dst.shape[1], x + w), min(dst.shape[0], y + h)
    if x1 <= x0 or y1 <= y0 or opacity <= 0:
        return
    s = spr[y0 - y:y1 - y, x0 - x:x1 - x]
    roi = dst[y0:y1, x0:x1]
    a = s[:, :, 3:4].astype(np.float32) * (opacity / 255.0)
    roi[:] = (s[:, :, :3].astype(np.float32) * a + roi.astype(np.float32) * (1.0 - a) + 0.5).astype(np.uint8)


def scale_sprite(spr: np.ndarray, k: float) -> np.ndarray:
    if abs(k - 1.0) < 1e-3:
        return spr
    w, h = max(1, int(round(spr.shape[1] * k))), max(1, int(round(spr.shape[0] * k)))
    pm = spr.astype(np.float32)
    pm[:, :, :3] *= pm[:, :, 3:4] / 255.0                    # 미리 곱한 알파로 줄여야 가장자리가 안 번진다
    r = cv2.resize(pm, (w, h), interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR)
    a = np.maximum(r[:, :, 3:4], 1e-3)
    r[:, :, :3] = r[:, :, :3] / a * 255.0
    return np.clip(r + 0.5, 0, 255).astype(np.uint8)


def shadowed(im: Image.Image, radius: int = 14, offset: tuple[int, int] = (0, 6), alpha: float = 0.28, pad: int | None = None) -> tuple[Image.Image, int]:
    """그림자 달린 그림과 여백 크기."""
    pad = pad if pad is not None else radius * 2 + max(abs(offset[0]), abs(offset[1]))
    w, h = im.size
    out = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    sh = Image.new("L", out.size, 0)
    sh.paste(im.getchannel("A").point(lambda v: int(v * alpha)), (pad + offset[0], pad + offset[1]))
    sh = sh.filter(ImageFilter.GaussianBlur(radius))
    out.putalpha(sh)
    out.alpha_composite(im, (pad, pad))
    return out, pad


# ---------------------------------------------------------------- 작은 그림들(커서 · 이름표 · 대화 상자 …)
@lru_cache(maxsize=16)
def cursor_sprite(k: float, pressed: bool = False) -> tuple[np.ndarray, int, int]:
    """화살표 커서(BGRA)와 끝점 위치(그림 안 좌표)."""
    hgt = 34.0 * k * (0.88 if pressed else 1.0)
    ss = 4
    u = hgt / 19.0 * ss
    pts = [(0, 0), (0, 16.3), (3.9, 12.6), (6.4, 18.6), (8.9, 17.5), (6.5, 11.6), (11.8, 11.6)]
    pad = int(4 * ss)
    im = Image.new("RGBA", (int(13 * u) + 2 * pad, int(20 * u) + 2 * pad), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    poly = [(pad + x * u, pad + y * u) for x, y in pts]
    d.polygon(poly, fill=(255, 255, 255, 255))
    d.line(poly + [poly[0]], fill=(20, 22, 26, 255), width=max(2, int(round(1.45 * ss * max(0.8, k)))), joint="curve")
    im = im.resize((max(1, im.width // ss), max(1, im.height // ss)), Image.LANCZOS)
    out, p2 = shadowed(im, radius=max(1, int(2.5 * k)), offset=(int(round(1 * k)), int(round(2 * k))), alpha=0.38, pad=int(6 * k) + 2)
    tip = pad // ss + p2
    return to_bgra(out), tip, tip


_EXT_COLOR = {".pdf": "#e5484d", ".xlsx": "#2f9e44", ".xls": "#2f9e44", ".hwpx": "#2f6fed", ".hwp": "#2f6fed", ".jpg": "#f08c00",
              ".png": "#f08c00", ".csv": "#2f9e44"}


@lru_cache(maxsize=32)
def chip_sprite(label: str, n: int, k: float) -> np.ndarray:
    """파일 이름표(끌어 놓는 파일)."""
    s = 1.5 * k
    f = font(max(10, int(round(15 * s))), 600)
    label = fit_text(label, f, 330 * s)
    tw = int(math.ceil(text_w(label, f)))
    ih, pad = int(34 * s), int(11 * s)
    icon_w = int(15 * s)
    w = pad + icon_w + int(9 * s) + tw + pad
    im = Image.new("RGBA", (w, ih), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, w - 1, ih - 1), radius=int(9 * s), fill=(255, 255, 255, 250), outline=rgb("#c9d1c4") + (255,), width=max(1, int(round(s * 0.8))))
    ext = Path(label.replace("…", "")).suffix.lower() if "." in label else ""
    col = rgb(_EXT_COLOR.get(ext, "#6b7480"))
    ix, iy, ihh = pad, int(7 * s), ih - int(14 * s)
    fold = int(5 * s)
    d.polygon([(ix, iy), (ix + icon_w - fold, iy), (ix + icon_w, iy + fold), (ix + icon_w, iy + ihh), (ix, iy + ihh)], fill=col + (255,))
    d.polygon([(ix + icon_w - fold, iy), (ix + icon_w, iy + fold), (ix + icon_w - fold, iy + fold)], fill=(255, 255, 255, 150))
    d.text((pad + icon_w + int(9 * s), ih / 2), label, font=f, fill=rgb(INK) + (255,), anchor="lm")
    if n > 1:
        bf = font(max(9, int(round(12 * s))), 700)
        bt = f"{n}"
        r = int(11 * s)
        bim = Image.new("RGBA", (w + r, ih + r), (0, 0, 0, 0))
        bim.alpha_composite(im, (0, r))
        bd = ImageDraw.Draw(bim)
        bd.ellipse((w - r, 0, w + r - 1, 2 * r - 1), fill=rgb(CALLOUT) + (255,))
        bd.text((w, r), bt, font=bf, fill=(255, 255, 255, 255), anchor="mm")
        im = bim
    out, _ = shadowed(im, radius=int(7 * s), offset=(0, int(4 * s)), alpha=0.3)
    return to_bgra(out)


@lru_cache(maxsize=16)
def dialog_sprite(kind: str, message: str, value: str | None, accept: bool, pressed: bool, px: float, narrow: bool) -> np.ndarray:
    """브라우저 대화 상자(alert · confirm · prompt)를 닮은 상자. px = CSS 픽셀 하나의 그림 픽셀 수."""
    wcss = 300 if narrow else 450
    w = int(wcss * px)
    pad = int(22 * px)
    fh, fb, fbtn = font(max(9, int(13 * px)), 500), font(max(10, int(15 * px)), 500), font(max(10, int(14 * px)), 650)
    lines = wrap_text(message or "", fb, w - 2 * pad)[:7]
    lh = int(23 * px)
    body_h = len(lines) * lh
    inp_h = int(34 * px) if kind == "prompt" else 0
    btn_h, btn_w = int(34 * px), int(78 * px)
    hgt = pad + int(20 * px) + int(12 * px) + body_h + (int(14 * px) + inp_h if inp_h else 0) + int(20 * px) + btn_h + pad
    im = Image.new("RGBA", (w, hgt), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, w - 1, hgt - 1), radius=int(12 * px), fill=(255, 255, 255, 255), outline=rgb("#c9cdd2") + (255,), width=max(1, int(px * 0.8)))
    y = pad
    d.text((pad, y), "127.0.0.1 내용:", font=fh, fill=rgb("#5f6368") + (255,))
    y += int(20 * px) + int(12 * px)
    for ln in lines:
        d.text((pad, y), ln, font=fb, fill=rgb("#202124") + (255,))
        y += lh
    if inp_h:
        y += int(14 * px)
        d.rounded_rectangle((pad, y, w - pad, y + inp_h), radius=int(5 * px), outline=rgb("#1a73e8") + (255,), width=max(1, int(1.6 * px)), fill=(255, 255, 255, 255))
        d.text((pad + int(10 * px), y + inp_h / 2), value or "", font=fb, fill=rgb("#202124") + (255,), anchor="lm")
        y += inp_h
    y += int(20 * px)
    bx = w - pad - btn_w
    names = ["확인"] if kind == "alert" else ["취소", "확인"]
    for name in reversed(names):
        primary = name == "확인"
        chosen = pressed and ((name == "확인") == accept)
        if primary:
            d.rounded_rectangle((bx, y, bx + btn_w, y + btn_h), radius=int(17 * px), fill=rgb("#0842a0" if chosen else "#0b57d0") + (255,))
            d.text((bx + btn_w / 2, y + btn_h / 2), name, font=fbtn, fill=(255, 255, 255, 255), anchor="mm")
        else:
            d.rounded_rectangle((bx, y, bx + btn_w, y + btn_h), radius=int(17 * px), fill=rgb("#d3e3fd" if chosen else "#ffffff") + (255,),
                                outline=rgb("#747775") + (255,), width=max(1, int(px * 0.8)))
            d.text((bx + btn_w / 2, y + btn_h / 2), name, font=fbtn, fill=rgb("#0b57d0") + (255,), anchor="mm")
        bx -= btn_w + int(10 * px)
    out, _ = shadowed(im, radius=int(16 * px), offset=(0, int(8 * px)), alpha=0.3)
    return to_bgra(out)


@lru_cache(maxsize=8)
def badge_sprite(text: str) -> np.ndarray:
    f = font(27, 700)
    tw = int(math.ceil(text_w(text, f)))
    w, h = tw + 44, 52
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=26, fill=(21, 24, 28, 225))
    d.text((w / 2, h / 2 - 1), text, font=f, fill=(255, 255, 255, 255), anchor="mm")
    out, _ = shadowed(im, radius=8, offset=(0, 3), alpha=0.25)
    return to_bgra(out)


@lru_cache(maxsize=32)
def label_sprite(text: str, active: bool = False) -> np.ndarray:
    f = font(21, 650)
    tw = int(math.ceil(text_w(text, f)))
    w, h = tw + 54, 36
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=18, fill=(rgb(GREEN) if active else (255, 255, 255)) + (255,),
                        outline=(rgb(GREEN) if active else rgb("#cdd5c8")) + (255,), width=1)
    d.ellipse((15, h / 2 - 5, 25, h / 2 + 5), fill=((255, 255, 255) if active else rgb(LIME)) + (255,))
    d.text((36, h / 2 - 1), text, font=f, fill=((255, 255, 255) if active else rgb("#3a4048")) + (255,), anchor="lm")
    return to_bgra(im)


@lru_cache(maxsize=8)
def device_frame(sw: int, sh: int, bezel: int) -> tuple[np.ndarray, int]:
    """휴대전화 기기 테두리(화면 자리는 뚫려 있다)와 그림자 여백."""
    w, h = sw + 2 * bezel, sh + 2 * bezel
    ss = 3
    im = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    r = int(bezel * 3.4)
    d.rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius=r * ss, fill=(26, 29, 33, 255))
    d.rounded_rectangle((ss, ss, w * ss - 1 - ss, h * ss - 1 - ss), radius=(r - 1) * ss, outline=(70, 76, 84, 255), width=ss)
    hole = Image.new("L", im.size, 0)
    ImageDraw.Draw(hole).rounded_rectangle((bezel * ss, bezel * ss, (bezel + sw) * ss - 1, (bezel + sh) * ss - 1),
                                           radius=int(r - bezel * 0.9) * ss, fill=255)
    im = im.resize((w, h), Image.LANCZOS)
    hole = hole.resize((w, h), Image.LANCZOS)
    out, pad = shadowed(im, radius=18, offset=(0, 12), alpha=0.33)       # 그림자는 뚫기 전 모양으로(화면 안쪽이 어두워지지 않게)
    alpha = np.asarray(out.getchannel("A")).astype(np.float32)
    alpha[pad:pad + h, pad:pad + w] *= 1.0 - np.asarray(hole).astype(np.float32) / 255.0
    out.putalpha(Image.fromarray(np.clip(alpha + 0.5, 0, 255).astype(np.uint8), "L"))
    return to_bgra(out), pad


@lru_cache(maxsize=4)
def stage_bg() -> np.ndarray:
    """화면 영역 바탕(연한 회녹색 그러데이션)."""
    t, b = np.array(bgr(STAGE_TOP), np.float32), np.array(bgr(STAGE_BOTTOM), np.float32)
    ramp = np.linspace(0, 1, SCREEN_H, dtype=np.float32)[:, None, None]
    return np.ascontiguousarray(np.broadcast_to(t + (b - t) * ramp, (SCREEN_H, W, 3)).astype(np.uint8))


def card_shadow(dst: np.ndarray, x: int, y: int, w: int, h: int, radius: int = 10) -> None:
    """붙일 화면 뒤에 깔 그림자 + 테두리."""
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=(255, 255, 255, 255), outline=rgb("#c5cdbf") + (255,), width=1)
    sh, pad = shadowed(im, radius=20, offset=(0, 12), alpha=0.26)
    blit(dst, to_bgra(sh), x - pad, y - pad)


# ---------------------------------------------------------------- take 읽기
class TrackData:
    def __init__(self, take_dir: Path, name: str, meta: dict):
        self.name, self.kind = name, meta["kind"]
        self.w, self.h = meta["w"], meta["h"]
        self.view, self.scale = meta["view"], meta["scale"]
        self.cur = meta.get("cursor") or {}
        self.dialogs = [d for d in meta.get("dialogs") or [] if d.get("t1")]
        self.bin_path = take_dir / meta["bin"]
        rows = []
        idx = take_dir / meta["idx"]
        if idx.exists():
            for line in idx.read_text(encoding="utf-8").splitlines():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
        self.off = [r["o"] for r in rows]
        self.size = [r["n"] for r in rows]
        self.kinds = [r["k"] for r in rows]
        # 프레임 시각: 브라우저가 찍은 시각(ts)을 가장 짧았던 전달 지연에 맞춰 녹화 시계로 옮긴다(받는 쪽이 밀려도 간격이 고르다)
        lat = [r["t"] - r["ts"] for r in rows if r.get("ts")]
        base = min(lat) if lat else 0.0
        times = []
        for r in rows:
            t = r["ts"] + base if r.get("ts") and abs(r["t"] - (r["ts"] + base)) < 2.0 else r["t"]
            times.append(max(t, times[-1]) if times else t)
        self.times = times
        self.recv = [r["t"] for r in rows]
        self._delay = sorted((x - base) * 1000.0 for x in lat)       # 브라우저가 찍은 뒤 받기까지(가장 빨랐던 때 대비, ms)
        self._fh = None
        self._moves_t0 = [m["t0"] for m in self.cur.get("moves", [])]

    def delay_ms(self) -> tuple[float, float, float]:
        """프레임을 받는 데 걸린 지연(중간값, 95%, 최대) — 받는 쪽이 밀리지 않았는지 본다."""
        d = self._delay
        if not d:
            return 0.0, 0.0, 0.0
        return round(d[len(d) // 2], 1), round(d[min(len(d) - 1, int(len(d) * 0.95))], 1), round(d[-1], 1)

    def index_at(self, ts: float) -> int:
        """ts 이전의 가장 최근 프레임(없으면 첫 프레임, 프레임이 하나도 없으면 -1)."""
        if not self.times:
            return -1
        return max(0, bisect.bisect_right(self.times, ts + 1e-6) - 1)

    def read(self, i: int) -> np.ndarray:
        if self._fh is None:
            self._fh = open(self.bin_path, "rb")
        self._fh.seek(self.off[i])
        data = np.frombuffer(self._fh.read(self.size[i]), np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is None:
            raise OSError(f"프레임을 풀 수 없습니다: {self.bin_path} #{i}")
        return img

    def cursor_xy(self, ts: float) -> tuple[float, float]:
        moves = self.cur.get("moves") or []
        i = bisect.bisect_right(self._moves_t0, ts) - 1
        if i < 0:
            return tuple(self.cur.get("start") or (self.view[0] * 0.6, self.view[1] * 0.55))
        return move_point(moves[i], ts)

    def cursor_visible(self, ts: float) -> bool:
        vis = False
        for t, v in self.cur.get("vis") or []:
            if t <= ts:
                vis = v
        return vis

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None


class Take:
    """녹화 하나(take.json + 쪽별 프레임)와 그 시간표(원본 시각 ↔ 영상 시각)."""

    def __init__(self, take_dir):
        self.dir = Path(take_dir)
        p = self.dir / "take.json"
        if not p.exists():
            raise FileNotFoundError(f"take 가 없습니다: {p} — 먼저 녹화하세요.")
        self.meta = json.loads(p.read_text(encoding="utf-8"))
        self.id = self.meta["id"]
        self.duration = float(self.meta["duration"])
        self.failed = self.meta.get("failed")
        segs = [(float(t), float(sp)) for t, sp in self.meta.get("segments") or [[0, 1]]]
        self.play: list[tuple[float, float, float, float]] = []       # (영상 시작, 영상 끝, 원본 시작, 배속)
        self.cuts: list[tuple[float, float, float]] = []               # (원본 시작, 원본 끝, 그때의 영상 시각)
        o = 0.0
        for i, (t, sp) in enumerate(segs):
            end = segs[i + 1][0] if i + 1 < len(segs) else self.duration
            end = min(end, self.duration)
            if end <= t:
                continue
            if sp > 0:
                length = (end - t) / sp
                self.play.append((o, o + length, t, sp))
                o += length
            else:
                self.cuts.append((t, end, o))
        self.out_duration = o
        self.frames = max(1, int(round(o * FPS)))
        self._play_o = [p[0] for p in self.play]
        self.tracks = {n: TrackData(self.dir, n, m) for n, m in (self.meta.get("tracks") or {}).items()}
        ev = sorted(self.meta.get("events") or [], key=lambda e: e["t"])
        self.captions = [(self.out_at(e["t"]), e.get("text")) for e in ev if e["type"] == "caption"]
        self.caption_say = [e.get("say") for e in ev if e["type"] == "caption"]
        raw_marks = self.meta.get("marks") or []             # 자막과 같은 순간에 찍은 표지(studio.mark) — 자막 시각표에 함께 적는다
        self.caption_mark = [next((n for t, n in raw_marks if abs(t - e["t"]) < 0.02), None) for e in ev if e["type"] == "caption"]
        self.chips = [(self.out_at(e["t"]), e.get("text")) for e in ev if e["type"] == "chip"]
        self.layouts = [(self.out_at(e["t"]), {k: v for k, v in e.items() if k not in ("t", "type")}) for e in ev if e["type"] == "layout"]
        self.marks = [(self.out_at(t), name) for t, name in self.meta.get("marks") or []]
        self._keys = {id(x): [e[0] for e in x] for x in (self.captions, self.chips, self.layouts)}
        for tr in self.tracks.values():                       # 덧그림(누름·터치·이름표·대화 상자)의 영상 시각을 미리 구해 둔다
            for c in (tr.cur.get("clicks") or []) + (tr.cur.get("taps") or []):
                c["o"] = self.out_at(c["t"])
            for c in tr.cur.get("carry") or []:
                c["t1"] = c.get("t1") or self.duration
                c["o1"] = self.out_at(c["t1"])
            for d in tr.dialogs:
                d["o0"], d["o1"] = self.out_at(d["t0"]), self.out_at(d["t1"])

    def src_at(self, T: float) -> tuple[float, float]:
        """영상 시각 → (원본 시각, 배속)."""
        if not self.play:
            return self.duration, 1.0
        i = max(0, bisect.bisect_right(self._play_o, T + 1e-9) - 1)
        o0, o1, s0, sp = self.play[i]
        return min(self.duration, s0 + max(0.0, min(T, o1) - o0) * sp), sp

    def out_at(self, ts: float) -> float:
        """원본 시각 → 영상 시각(잘라 낸 구간 안이면 이어지는 지점)."""
        for a, b, o in self.cuts:
            if a <= ts < b:
                return o
        best = 0.0
        for o0, o1, s0, sp in self.play:
            if ts >= s0:
                best = min(o1, o0 + (ts - s0) / sp)
        return best

    def _at(self, items: list, T: float, fade: float):
        """T 시각의 (현재 값, 이전 값, 섞는 정도 0..1)."""
        i = bisect.bisect_right(self._keys[id(items)], T + 1e-9) - 1
        if i < 0:
            return None, None, 1.0
        cur = items[i][1]
        prev = items[i - 1][1] if i > 0 else None
        a = 1.0 if fade <= 0 else min(1.0, (T - items[i][0]) / fade)
        return cur, prev, a

    def caption_at(self, T: float):
        return self._at(self.captions, T, CAPTION_FADE)

    def chip_at(self, T: float):
        return self._at(self.chips, T, CAPTION_FADE)

    def layout_at(self, T: float):
        i = bisect.bisect_right(self._keys[id(self.layouts)], T + 1e-9) - 1
        default = {"kind": "pc"}
        if i < 0:
            return default, 0.0, None, 1.0
        cur, t_cur = self.layouts[i][1], self.layouts[i][0]
        prev = self.layouts[i - 1] if i > 0 else (0.0, default)
        a = min(1.0, (T - t_cur) / LAYOUT_FADE) if t_cur > 0.02 else 1.0
        return cur, t_cur, prev, a

    def caption_report(self) -> list[dict]:
        """자막마다 표시 시간·글자 수·읽는 데 필요한 시간."""
        out = []
        for i, (t, text) in enumerate(self.captions):
            if not text:
                continue
            end = self.captions[i + 1][0] if i + 1 < len(self.captions) else self.out_duration
            out.append({"t": round(t, 2), "shown": round(end - t, 2), "chars": read_len(text), "need": round(read_time(text), 2),
                        "ok": end - t >= read_time(text) - 0.05, "text": text})
        return out

    def close(self) -> None:
        for t in self.tracks.values():
            t.close()


# ---------------------------------------------------------------- 그리기
class Renderer:
    """take 들을 이어 붙인 영상의 k 번째 프레임을 그린다."""

    def __init__(self, takes: list[Take], tail: float = TAIL, xfade: float = XFADE):
        self.takes = takes
        self.xn = int(round(xfade * FPS)) if len(takes) > 1 else 0
        self.tail_n = int(round(tail * FPS))
        self.plan: list[tuple[str, int, int]] = []          # ("take", take 번호, 프레임) | ("x", 앞 take 번호, 단계) | ("tail", …)
        for i, tk in enumerate(takes):
            self.plan += [("take", i, k) for k in range(tk.frames)]
            if i + 1 < len(takes):
                self.plan += [("x", i, j) for j in range(self.xn)]
        self.plan += [("tail", len(takes) - 1, 0)] * self.tail_n
        self.total = len(self.plan)
        self.expected = sum(t.out_duration for t in takes) + xfade * (len(takes) - 1 if len(takes) > 1 else 0) + tail
        self._base: dict = {}             # (take, track, frame index, w, h) → 그림
        self._base_order: list = []
        self._stills: dict = {}
        self._decor: dict = {}
        self._bands: dict = {}
        self._last_sig = None
        self._last = None
        self._edge: dict = {}

    # ---- 쪽 화면(프레임 + 덧그림)
    def _frame(self, ti: int, tr: TrackData, idx: int, w: int, h: int) -> np.ndarray:
        key = (ti, tr.name, idx, w, h)
        img = self._base.get(key)
        if img is None:
            if idx < 0:
                img = np.full((h, w, 3), 255, np.uint8)
            else:
                img = tr.read(idx)
                if img.shape[1] != w or img.shape[0] != h:
                    img = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA if w < img.shape[1] else cv2.INTER_LINEAR)
            self._base[key] = img
            self._base_order.append(key)
            while len(self._base_order) > 10:
                self._base.pop(self._base_order.pop(0), None)
        return img

    def _overlay_state(self, tk: Take, tr: TrackData, ts: float, T: float):
        """그 시각에 쪽 위에 덧그릴 것들 → (비교용 값, 그릴 목록)."""
        items = []
        cur = tr.cur
        for c in cur.get("clicks") or []:
            ph = (T - c["o"]) / 0.5
            if 0 <= ph < 1 and c["t"] <= ts + 1e-6:
                items.append(("ripple", round(c["x"], 1), round(c["y"], 1), round(ph, 3)))
        for c in cur.get("taps") or []:
            ph = (T - c["o"]) / 0.6
            if 0 <= ph < 1 and c["t"] <= ts + 1e-6:
                items.append(("tap", round(c["x"], 1), round(c["y"], 1), round(ph, 3)))
        if tr.kind == "pc" and tr.cursor_visible(ts):
            x, y = tr.cursor_xy(ts)
            pressed = any(0 <= T - c["o"] < 0.14 and c["t"] <= ts + 1e-6 for c in cur.get("clicks") or [])
            for c in cur.get("carry") or []:
                if c["t0"] <= ts < c["t1"]:
                    items.append(("chip", round(x * 2) / 2, round(y * 2) / 2, c["label"], c.get("n", 1), 1.0))
                elif ts >= c["t1"]:
                    ph = (T - c["o1"]) / 0.22
                    if 0 <= ph < 1:
                        items.append(("chip", round(x * 2) / 2, round(y * 2) / 2, c["label"], c.get("n", 1), round(1.0 - ph, 3)))
            items.append(("cursor", round(x * 2) / 2, round(y * 2) / 2, pressed))
        for dg in tr.dialogs:
            if dg["t0"] <= ts < dg["t1"]:
                a = min(1.0, (T - dg["o0"]) / 0.12)
                pressed = dg["o1"] - T < 0.28
                items.append(("dialog", dg.get("type") or "alert", dg.get("message") or "", dg.get("value"), bool(dg.get("accept", True)), pressed, round(a, 2)))
        return tuple(items)

    def _draw_overlays(self, img: np.ndarray, tr: TrackData, items: tuple, px: float) -> None:
        """px = CSS 픽셀 하나가 이 그림에서 몇 픽셀인가."""
        k = max(0.72, px / 1.5)
        col = bgr(CALLOUT)
        for it in items:
            kind = it[0]
            if kind == "ripple":
                _, x, y, ph = it
                cx, cy = int(round(x * px)), int(round(y * px))
                r = int(round((7 + 26 * (1 - (1 - ph) ** 2)) * k))
                self._ring(img, cx, cy, r, col, max(1, int(round((3.2 - 1.6 * ph) * k))), 0.6 * (1 - ph) ** 1.2,
                           fill=0.22 * max(0.0, 1 - ph * 2.2))
            elif kind == "tap":
                _, x, y, ph = it
                cx, cy = int(round(x * px)), int(round(y * px))
                grow = min(1.0, ph / 0.2)
                r = int(round(21 * px / 2 * (0.75 + 0.35 * grow + 0.25 * ph)))
                a = (0.5 * grow) if ph < 0.25 else 0.5 * (1 - (ph - 0.25) / 0.75) ** 1.3
                self._ring(img, cx, cy, r, (255, 255, 255), max(2, int(round(1.5 * px))), min(1.0, a * 1.8), fill=a, fill_color=bgr("#22262b"))
            elif kind == "chip":
                _, x, y, label, n, a = it
                spr = chip_sprite(label, n, round(k, 3))
                if a < 1:
                    spr = scale_sprite(spr, 0.55 + 0.45 * a)
                blit(img, spr, x * px + 10 * k * a, y * px + 16 * k * a, a)
            elif kind == "cursor":
                _, x, y, pressed = it
                spr, tx, ty = cursor_sprite(round(k, 3), pressed)
                blit(img, spr, x * px - tx, y * px - ty)
            elif kind == "dialog":
                _, dkind, message, value, accept, pressed, a = it
                narrow = tr.kind == "phone"
                spr = dialog_sprite(dkind, message, value, accept, pressed, round(px, 3), narrow)
                x = (img.shape[1] - spr.shape[1]) / 2
                y = (img.shape[0] - spr.shape[0]) / 2 if narrow else img.shape[0] * 0.07 - (1 - a) * 10 * px
                blit(img, spr, x, y, a)

    @staticmethod
    def _ring(img, cx, cy, r, color, thick, alpha, fill=0.0, fill_color=None) -> None:
        if alpha <= 0.01 and fill <= 0.01:
            return
        m = r + thick + 3
        x0, y0, x1, y1 = max(0, cx - m), max(0, cy - m), min(img.shape[1], cx + m), min(img.shape[0], cy + m)
        if x1 <= x0 or y1 <= y0:
            return
        roi = img[y0:y1, x0:x1]
        if fill > 0.01:
            lay = roi.copy()
            cv2.circle(lay, (cx - x0, cy - y0), r, fill_color or color, -1, cv2.LINE_AA)
            cv2.addWeighted(lay, fill, roi, 1 - fill, 0, roi)
        if alpha > 0.01:
            lay = roi.copy()
            cv2.circle(lay, (cx - x0, cy - y0), r, color, thick, cv2.LINE_AA)
            cv2.addWeighted(lay, alpha, roi, 1 - alpha, 0, roi)

    def _track_view(self, ti: int, tk: Take, name: str, ts: float, T: float, w: int, h: int):
        tr = tk.tracks.get(name)
        if tr is None:
            return np.full((h, w, 3), 245, np.uint8), ("none", name, w, h), None
        idx = tr.index_at(ts)
        items = self._overlay_state(tk, tr, ts, T)
        sig = (ti, name, idx, w, h, items)
        return None, sig, (tr, idx, items)

    def _track_image(self, ti: int, w: int, h: int, pack) -> np.ndarray:
        tr, idx, items = pack
        base = self._frame(ti, tr, idx, w, h)
        if not items:
            return base
        img = base.copy()
        self._draw_overlays(img, tr, items, w / tr.view[0])
        return img

    # ---- 배치
    def _layout_plan(self, ti: int, tk: Take, lay: dict, t_lay: float, ts: float, T: float):
        """배치 하나를 그리기 위한 (비교용 값, 그리는 함수)."""
        kind = lay.get("kind", "pc")
        if kind in ("pc", "card"):
            name = lay.get("track") or ("card" if kind == "card" else "pc")
            blank, sig, pack = self._track_view(ti, tk, name, ts, T, W, SCREEN_H)
            return ("full", sig), (lambda: blank if pack is None else self._track_image(ti, W, SCREEN_H, pack))
        if kind == "split":
            return self._plan_split(ti, tk, lay, ts, T)
        if kind == "phone":
            return self._plan_phone(ti, tk, lay, ts, T)
        if kind == "still":
            return self._plan_still(tk, lay, t_lay, T)
        raise ValueError(f"모르는 배치: {kind}")

    def _phone_geom(self, tk: Take, name: str, frame_h: int, bezel: int) -> tuple[int, int]:
        tr = tk.tracks.get(name)
        pw, ph = (tr.w, tr.h) if tr else (780, 1688)
        sh = frame_h - 2 * bezel
        return int(round(sh * pw / ph)), sh

    def _paste_phone(self, canvas: np.ndarray, img: np.ndarray, x: int, y: int, bezel: int) -> None:
        sw, sh = img.shape[1], img.shape[0]
        canvas[y + bezel:y + bezel + sh, x + bezel:x + bezel + sw] = img
        spr, pad = device_frame(sw, sh, bezel)
        blit(canvas, spr, x - pad, y - pad)

    def _plan_split(self, ti, tk, lay, ts, T):
        pname, cname = lay.get("phone") or "phone", lay.get("pc") or "pc"
        bezel, fh, fy, fx = 12, 880, 62, 64
        sw, sh = self._phone_geom(tk, pname, fh, bezel)
        fw = sw + 2 * bezel
        px0 = fx + fw + 56
        pw = W - 44 - px0
        tr_pc = tk.tracks.get(cname)
        ph = int(round(pw * (tr_pc.h / tr_pc.w if tr_pc else 0.5)))
        py0 = fy + (fh - ph) // 2
        focus = lay.get("focus")
        _, sig_p, pack_p = self._track_view(ti, tk, pname, ts, T, sw, sh)
        _, sig_c, pack_c = self._track_view(ti, tk, cname, ts, T, pw, ph)
        dkey = ("split", ti, sw, sh, pw, ph, lay.get("phone_label"), lay.get("pc_label"), focus)

        def draw():
            decor = self._decor.get(dkey)
            if decor is None:
                decor = stage_bg().copy()
                card_shadow(decor, px0, py0, pw, ph)
                lp = label_sprite(lay.get("phone_label") or "휴대전화(현장)", focus == "phone")
                lc = label_sprite(lay.get("pc_label") or "PC 작업 화면", focus == "pc")
                blit(decor, lp, fx + (fw - lp.shape[1]) / 2, fy - 10 - lp.shape[0])
                blit(decor, lc, px0, py0 - 12 - lc.shape[0])
                if focus in ("phone", "pc"):
                    r = (fx - 7, fy - 7, fx + fw + 6, fy + fh + 6) if focus == "phone" else (px0 - 6, py0 - 6, px0 + pw + 5, py0 + ph + 5)
                    im = Image.new("RGBA", (r[2] - r[0] + 1, r[3] - r[1] + 1), (0, 0, 0, 0))
                    ImageDraw.Draw(im).rounded_rectangle((0, 0, im.width - 1, im.height - 1), radius=44 if focus == "phone" else 14,
                                                         outline=rgb(LIME) + (255,), width=4)
                    blit(decor, to_bgra(im), r[0], r[1])
                self._decor[dkey] = decor
            canvas = decor.copy()
            canvas[py0:py0 + ph, px0:px0 + pw] = (np.full((ph, pw, 3), 250, np.uint8) if pack_c is None else self._track_image(ti, pw, ph, pack_c))
            self._paste_phone(canvas, np.full((sh, sw, 3), 250, np.uint8) if pack_p is None else self._track_image(ti, sw, sh, pack_p), fx, fy, bezel)
            return canvas

        return (dkey, sig_p, sig_c), draw

    def _plan_phone(self, ti, tk, lay, ts, T):
        pname = lay.get("track") or "phone"
        bezel, fh, fy = 13, 924, 18
        sw, sh = self._phone_geom(tk, pname, fh, bezel)
        fw = sw + 2 * bezel
        title, lines = lay.get("title"), [str(x) for x in (lay.get("lines") or [])]
        has_text = bool(title or lines)
        side = lay.get("side") or "left"
        gap = 100
        ft, fl, fk = font(52, 800), font(28, 500), font(22, 700)
        rows: list[tuple[str, str]] = []
        tw = 0
        if not has_text:
            fx = tx = (W - fw) // 2
        else:                                   # 휴대전화와 설명 글을 한 덩어리로 가운데에 둔다
            max_tw = min(1000, W - fw - gap - 2 * 110)
            if lay.get("kicker"):
                rows.append(("k", str(lay["kicker"])))
            for ln in wrap_text(title or "", ft, max_tw) if title else []:
                rows.append(("t", ln))
            for ln in lines:
                wrapped = wrap_text(ln, fl, max_tw - 34)
                rows += [("b", wrapped[0])] + [("c", w2) for w2 in wrapped[1:]]
            tw = int(max([text_w(s, fk) if k == "k" else text_w(s, ft) if k == "t" else text_w(s, fl) + 34 for k, s in rows] + [200])) + 4
            x0 = (W - (fw + gap + tw)) // 2
            fx, tx = (x0, x0 + fw + gap) if side == "left" else (x0 + tw + gap, x0)
        _, sig_p, pack_p = self._track_view(ti, tk, pname, ts, T, sw, sh)
        dkey = ("phone", ti, sw, sh, fx, title, tuple(lines), side, lay.get("kicker"))

        def draw():
            decor = self._decor.get(dkey)
            if decor is None:
                decor = stage_bg().copy()
                if has_text:
                    im = Image.new("RGBA", (tw, SCREEN_H), (0, 0, 0, 0))
                    d = ImageDraw.Draw(im)
                    hgt = {"k": 44, "t": 70, "b": 50, "c": 42}
                    total = sum(hgt[k] for k, _ in rows) + (22 if title and lines else 0)
                    y = (SCREEN_H - total) // 2
                    seen_body = False
                    for k, s in rows:
                        if k == "k":
                            d.text((0, y + 6), s, font=fk, fill=rgb(GREEN) + (255,))
                        elif k == "t":
                            d.text((0, y), s, font=ft, fill=rgb(INK) + (255,))
                        else:
                            if not seen_body and title:
                                y += 22
                            seen_body = True
                            if k == "b":
                                d.rounded_rectangle((2, y + 14, 14, y + 26), radius=3, fill=rgb(LIME) + (255,))
                            d.text((34, y + 2), s, font=fl, fill=rgb("#3a4048") + (255,))
                        y += hgt[k]
                    blit(decor, to_bgra(im), tx, 0)
                self._decor[dkey] = decor
            canvas = decor.copy()
            self._paste_phone(canvas, np.full((sh, sw, 3), 250, np.uint8) if pack_p is None else self._track_image(ti, sw, sh, pack_p), fx, fy, bezel)
            return canvas

        return (dkey, sig_p), draw

    def _plan_still(self, tk, lay, t_lay, T):
        path = tk.dir / lay["image"]
        zoom = lay.get("zoom") or 1.0
        z0, z1 = (zoom if isinstance(zoom, (list, tuple)) else (1.0, float(zoom)))
        pan = lay.get("pan") or ((0.5, 0.5), (0.5, 0.5))
        (fx0, fy0), (fx1, fy1) = pan
        secs = float(lay.get("seconds") or 6.0)
        moving = abs(z1 - z0) > 1e-3 or (fx0, fy0) != (fx1, fy1)
        u = min(1.0, max(0.0, (T - t_lay) / secs)) if moving else 0.0
        e = 0.5 - 0.5 * math.cos(math.pi * u)
        z, fx, fy = z0 + (z1 - z0) * e, fx0 + (fx1 - fx0) * e, fy0 + (fy1 - fy0) * e
        fit = lay.get("fit") or "contain"
        key = (str(path), fit, lay.get("title"), lay.get("bg"))
        sig = ("still", key, round(z, 4), round(fx, 4), round(fy, 4))

        def draw():
            st = self._stills.get(key)
            if st is None:
                src = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
                mx, my = 70, 40
                aw, ah = W - 2 * mx, SCREEN_H - 2 * my
                s_fit = {"contain": min(aw / src.shape[1], ah / src.shape[0]), "cover": max(W / src.shape[1], SCREEN_H / src.shape[0]),
                         "width": aw / src.shape[1]}[fit]
                zmax = max(z0, z1, 1.0)
                work = cv2.resize(src, (max(1, int(round(src.shape[1] * s_fit * zmax))), max(1, int(round(src.shape[0] * s_fit * zmax)))),
                                  interpolation=cv2.INTER_AREA if s_fit * zmax < 1 else cv2.INTER_CUBIC)
                bgc = stage_bg().copy() if not lay.get("bg") else np.full((SCREEN_H, W, 3), bgr(lay["bg"]), np.uint8)
                st = (work, zmax, bgc)
                self._stills[key] = st
            work, zmax, bgc = st
            canvas = bgc.copy()
            k = z / zmax
            iw, ih = work.shape[1] * k, work.shape[0] * k
            x = W / 2 - fx * iw
            y = SCREEN_H / 2 - fy * ih
            x = (W - iw) / 2 if iw <= W else min(0.0, max(W - iw, x))
            y = (SCREEN_H - ih) / 2 if ih <= SCREEN_H else min(0.0, max(SCREEN_H - ih, y))
            if not moving and iw <= W - 40 and ih <= SCREEN_H - 30:
                card_shadow(canvas, int(round(x)), int(round(y)), int(round(iw)), int(round(ih)), radius=4)
            if abs(k - 1.0) < 1e-4:
                xi, yi = int(round(x)), int(round(y))
                x0, y0, x1, y1 = max(0, xi), max(0, yi), min(W, xi + work.shape[1]), min(SCREEN_H, yi + work.shape[0])
                canvas[y0:y1, x0:x1] = work[y0 - yi:y1 - yi, x0 - xi:x1 - xi]
            else:
                M = np.array([[k, 0, x], [0, k, y]], np.float32)
                warped = cv2.warpAffine(work, M, (W, SCREEN_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))
                mask = cv2.warpAffine(np.full(work.shape[:2], 255, np.uint8), M, (W, SCREEN_H), flags=cv2.INTER_LINEAR)
                a = (mask.astype(np.float32) / 255.0)[:, :, None]
                canvas[:] = (warped.astype(np.float32) * a + canvas.astype(np.float32) * (1 - a) + 0.5).astype(np.uint8)
            if lay.get("title"):
                blit(canvas, label_sprite(str(lay["title"]), True), 36, 22)
            return canvas

        return sig, draw

    # ---- 자막 띠
    def _band(self, caption: str | None, chip: str | None) -> np.ndarray:
        key = (caption, chip)
        img = self._bands.get(key)
        if img is not None:
            return img
        im = Image.new("RGB", (W, BAND_H), rgb(BAND_BG))
        d = ImageDraw.Draw(im)
        d.line((0, 0, W, 0), fill=rgb(BAND_LINE), width=2)
        left = 40
        chip_right = left
        if chip:
            fc = font(23, 650)
            text = fit_text(chip, fc, 360)
            cw = int(text_w(text, fc)) + 58
            y0 = (BAND_H - 48) // 2
            d.rounded_rectangle((left, y0, left + cw, y0 + 48), radius=24, fill=rgb("#232830"), outline=rgb("#3a414a"), width=1)
            d.ellipse((left + 18, BAND_H / 2 - 6, left + 30, BAND_H / 2 + 6), fill=rgb(LIME))
            d.text((left + 42, BAND_H / 2 - 1), text, font=fc, fill=rgb("#dfe9d6"), anchor="lm")
            chip_right = left + cw
        if caption:
            max_w = W - 2 * (chip_right + 30) if chip else W - 2 * 70
            lines = [s.strip() for s in caption.split("\n") if s.strip()]
            if len(lines) > 2:
                lines = [lines[0], " ".join(lines[1:])]
            f1 = font(39, 600)
            if len(lines) == 1 and text_w(lines[0], f1) > max_w:          # 한 줄이 넘치면 가운데쯤 공백에서 두 줄로
                words = lines[0].split(" ")
                best = None
                for i in range(1, len(words)):
                    a, b = " ".join(words[:i]), " ".join(words[i:])
                    score = abs(text_w(a, f1) - text_w(b, f1))
                    if best is None or score < best[0]:
                        best = (score, a, b)
                if best:
                    lines = [best[1], best[2]]
            size = 39 if len(lines) == 1 else 34
            while size > 26 and any(text_w(s, font(size, 600)) > max_w for s in lines):
                size -= 1
            f = font(size, 600)
            lines = [fit_text(s, f, max_w) for s in lines]
            lh = int(size * 1.34)
            y = BAND_H / 2 - (len(lines) - 1) * lh / 2 - 1
            for s in lines:
                d.text((W / 2, y), s, font=f, fill=(255, 255, 255), anchor="mm")
                y += lh
        img = cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)
        if len(self._bands) > 24:
            self._bands.clear()
        self._bands[key] = img
        return img

    # ---- 한 장
    def take_frame(self, ti: int, T: float) -> np.ndarray:
        tk = self.takes[ti]
        T = min(max(0.0, T), max(0.0, tk.out_duration - 1e-6))
        ts, speed = tk.src_at(T)
        lay, t_lay, prev, la = tk.layout_at(T)
        sig_l, draw_l = self._layout_plan(ti, tk, lay, t_lay, ts, T)
        sig_p = draw_p = None
        if prev is not None and la < 1.0:
            sig_p, draw_p = self._layout_plan(ti, tk, prev[1], prev[0], ts, T)
        cap, cap_prev, ca = tk.caption_at(T)
        chip, chip_prev, cha = tk.chip_at(T)
        if ca >= 1.0:
            cap_prev = cap
        if cha >= 1.0:
            chip_prev = chip
        ba = 1.0 if (cap_prev, chip_prev) == (cap, chip) else min(ca if cap_prev != cap else 1.0, cha if chip_prev != chip else 1.0)
        fast = speed if speed > 1.001 else 0.0
        sig = (ti, sig_l, sig_p, round(la, 3), cap, chip, cap_prev, chip_prev, round(ba, 3), fast)
        if sig == self._last_sig:
            return self._last
        screen = draw_l()
        if draw_p is not None:            # 선형으로 섞는다(끝을 천천히 맺으면 인코더가 옅은 잔상을 남긴다)
            screen = cv2.addWeighted(screen, la, draw_p(), 1 - la, 0)
        frame = np.empty((H, W, 3), np.uint8)
        frame[:SCREEN_H] = screen
        band = self._band(cap, chip)
        if (cap_prev != cap or chip_prev != chip) and ba < 1.0:
            band = cv2.addWeighted(band, ba, self._band(cap_prev, chip_prev), 1 - ba, 0)
        frame[SCREEN_H:] = band
        if fast:
            txt = f"▶▶ {int(fast) if abs(fast - round(fast)) < 0.05 else round(fast, 1)}배속"
            spr = badge_sprite(txt)
            blit(frame, spr, W - spr.shape[1] - 6, 6)
        self._last_sig, self._last = sig, frame
        return frame

    def _edge_frame(self, ti: int, last: bool) -> np.ndarray:
        key = (ti, last)
        if key not in self._edge:
            tk = self.takes[ti]
            self._edge = {k: v for k, v in self._edge.items() if abs(k[0] - ti) <= 1}
            self._edge[key] = self.take_frame(ti, (tk.frames - 1) / FPS if last else 0.0).copy()
        return self._edge[key]

    def render(self, k: int) -> np.ndarray:
        """영상의 k 번째 프레임(BGR 1920×1080). 앞 프레임과 같으면 같은 배열을 돌려준다."""
        kind, ti, j = self.plan[min(max(0, k), self.total - 1)]
        if kind == "take":
            return self.take_frame(ti, j / FPS)
        if kind == "tail":
            return self.take_frame(ti, (self.takes[ti].frames - 1) / FPS)
        a = (j + 1) / (self.xn + 1)
        self._last_sig = None
        return cv2.addWeighted(self._edge_frame(ti + 1, False), a, self._edge_frame(ti, True), 1 - a, 0)

    def render_at(self, seconds: float) -> np.ndarray:
        return self.render(int(round(seconds * FPS)))

    def caption_events(self) -> list[dict]:
        """자막 시각표(최종 영상 기준 초) — [{t, text, say?, end, take}]. tools/demo_audio 의 events.json 으로 그대로 쓸 수 있다."""
        out, offset = [], 0.0
        for i, tk in enumerate(self.takes):
            for j, (t, text) in enumerate(tk.captions):
                if not text:
                    continue
                end = tk.captions[j + 1][0] if j + 1 < len(tk.captions) else tk.frames / FPS
                ev = {"t": round(offset + t, 3), "text": text, "end": round(offset + end, 3), "take": tk.id}
                if tk.caption_say[j]:
                    ev["say"] = tk.caption_say[j]
                if tk.caption_mark[j]:
                    ev["mark"] = tk.caption_mark[j]
                out.append(ev)
            offset += tk.frames / FPS + (self.xn / FPS if i + 1 < len(self.takes) else 0.0)
        return out

    def close(self) -> None:
        for t in self.takes:
            t.close()


# ---------------------------------------------------------------- 영상 만들기
def _encode_once(r: "Renderer", out_path, mode: str, quality: int, bitrate: int, hardware: bool, say) -> tuple[dict, dict]:
    """프레임을 모두 그려 인코더에 넣는다 → (인코더 결과, 화질 검사용 정지 화면 표본)."""
    samples: dict[int, np.ndarray] = {}
    w = H264Writer(out_path, bitrate=bitrate, quality=quality, encoder=mode, hardware=hardware, say=say)
    try:
        prev, run, changed, step = None, 0, 0, max(1, r.total // 10)
        for k in range(r.total):
            fr = r.render(k)
            if fr is prev:
                run += 1
                if run == 20 and len(samples) < 8 and (not samples or k - max(samples) > 3 * FPS):
                    samples[k] = fr.copy()             # 20프레임째 그대로인 정지 화면 — 인코딩 뒤 화질(PSNR) 검사에 쓴다
            else:
                run, changed = 0, changed + 1
            prev = fr
            w.write(fr)
            if (k + 1) % step == 0:
                say(f"  … {100 * (k + 1) // r.total}%")
    except BaseException:
        w.abort()
        raise
    result = w.close()
    result["changed_frames"] = changed
    return result, samples


def compose(take_ids: list[str], out_path, quality: int = DEFAULT_QUALITY, bitrate: int = DEFAULT_BITRATE, encoder: str = "auto",
            hardware: bool = False, check: bool = True, max_mb: float | None = None, say=log) -> dict:
    """take 들을 차례로 이어 한 편으로 만든다 → 검사 결과(코덱·크기·fps·길이·PSNR …).
    quality = 품질 기준 인코딩(0~100, 기본 75). 0 이면 bitrate(평균 비트레이트) 기준.
    max_mb 를 주면 결과가 그보다 클 때 넘친 만큼 품질을 5~15 낮춰(60까지) 다시 인코딩한다."""
    takes = [Take(TAKES / i) for i in take_ids]
    for t in takes:
        if t.failed:
            say(f"주의: take '{t.id}' 는 실패한 녹화입니다({t.failed.splitlines()[-1][:120]}) — 있는 데까지만 합성합니다.")
    r = Renderer(takes)
    say(f"합성: take {len(takes)}개 · {r.total} 프레임({r.total / FPS:.1f}초) → {out_path}")
    modes = [encoder] if encoder != "auto" else ["direct", "intermediate"]
    result, samples = {}, {}
    try:
        while True:
            for mode in modes:
                try:
                    result, samples = _encode_once(r, out_path, mode, quality, bitrate, hardware, say)
                    break
                except EncodeError as e:
                    say(f"인코딩 실패({mode}): {e}")
                    if mode == modes[-1]:
                        raise
            size_mb = Path(out_path).stat().st_size / 1e6
            if max_mb and size_mb > max_mb:
                if quality > MIN_QUALITY:
                    over = size_mb / max_mb          # 품질 5 에 크기가 6~10% 줄어든다(이 PC 에서 잰 값) — 넘친 만큼 한 번에 낮춘다
                    nq = max(MIN_QUALITY, quality - (15 if over > 1.18 else 10 if over > 1.07 else 5))
                    say(f"파일이 {size_mb:.1f}MB 로 한도({max_mb:g}MB)를 넘어, 품질을 {quality} → {nq} 으로 낮춰 다시 인코딩합니다.")
                    quality = nq
                    continue
                say(f"주의: 파일이 {size_mb:.1f}MB 로 한도({max_mb:g}MB)를 넘지만 글자 선명도를 지키려고 품질을 더 낮추지 않습니다 — "
                    "움직임이 많은 구간(스크롤·확대·배속)을 줄이면 작아집니다.")
            break
    finally:
        r.close()
    info = probe(out_path, count=True)
    info.update(result)
    info["expected"] = round(r.expected, 3)
    info["drift"] = round(info["duration"] - r.expected, 3)
    info["mb_per_5min"] = round(info["bytes"] / 1e6 * 300.0 / max(0.1, info["duration"]), 1)
    info["captions"] = {t.id: t.caption_report() for t in takes}
    info["events"] = r.caption_events()
    try:                                   # 자막 시각표 — 내레이션 도구(tools/demo_audio)가 받는 꼴
        ep = Path(out_path).with_suffix(".events.json")
        ep.write_text(json.dumps(info["events"], ensure_ascii=False, indent=1), encoding="utf-8")
        info["events_path"] = str(ep)
    except OSError:
        pass
    if check and samples:
        got = read_frames(out_path, samples.keys())
        info["psnr"] = {k: round(psnr(samples[k], got[k]), 2) for k in samples if k in got}
    ok = (info["codec"].lower() in ("h264", "avc1") and info["width"] == W and info["height"] == H and abs(info["fps"] - FPS) < 0.01
          and abs(info["drift"]) <= 0.2)
    info["ok"] = bool(ok)
    low = bool(info.get("psnr")) and min(info["psnr"].values()) < 36.0
    say(f"결과: {info['codec']} {info['width']}x{info['height']} {info['fps']}fps · {info['frames']}프레임 {info['duration']:.2f}초"
        f"(예상 {info['expected']:.2f}초, 차이 {info['drift']:+.3f}초) · {info['bytes'] / 1e6:.2f}MB({info['mbps']:.2f}Mbps, 5분이면 약 "
        f"{info['mb_per_5min']:.0f}MB) · 인코더 {info.get('mode')} 품질 {info.get('quality')} {info.get('seconds')}초 · "
        f"바뀐 프레임 {info.get('changed_frames')}"
        + (f" · 정지 화면 PSNR {min(info['psnr'].values()):.1f}dB(최소, {len(info['psnr'])}곳)" if info.get("psnr") else "")
        + ("  ← 화질 기준(36dB) 미달 — --quality 를 올려 보세요" if low else "")
        + ("" if ok else "  ← 규격과 다릅니다!"))
    return info


def main() -> int:
    import argparse
    from .common import OUT, utf8_console
    utf8_console()
    ap = argparse.ArgumentParser(description="녹화한 take 들을 합성해 H.264 mp4 로")
    ap.add_argument("--takes", required=True, help="장면 id 들(쉼표로, 순서대로)")
    ap.add_argument("--out", default=str(OUT / "demo.mp4"))
    ap.add_argument("--quality", type=int, default=DEFAULT_QUALITY, help="품질 기준 인코딩 0~100(기본 75). 0 이면 --bitrate 기준")
    ap.add_argument("--bitrate", type=int, default=DEFAULT_BITRATE, help="--quality 0 일 때의 평균 비트레이트(bps)")
    ap.add_argument("--max-mb", type=float, default=None, help="이 크기를 넘으면 품질을 낮춰 다시 인코딩")
    ap.add_argument("--encoder", default="auto", choices=["auto", "direct", "intermediate"])
    ap.add_argument("--hw", action="store_true", help="하드웨어 인코더 사용(기본은 소프트웨어 — 결과가 일정하다)")
    a = ap.parse_args()
    info = compose([s.strip() for s in a.takes.split(",") if s.strip()], a.out, quality=a.quality, bitrate=a.bitrate, encoder=a.encoder,
                   hardware=a.hw, max_mb=a.max_mb)
    return 0 if info["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
