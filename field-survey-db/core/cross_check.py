"""종이 원본과 옮겨 적은 값의 칸 단위 교차 검증 — 특허 기술설명자료 11절.

조사자가 종이 조사표에 쓴 원본(스캔 PDF·사진)을 양식의 칸 좌표(view — 쪽 크기에 대한 비율 0~1)에 맞춰 펴고
칸마다 '원본 신호'를 만든다. 사람이 원본을 보며 옮겨 적은 값(입력 화면)을 같은 칸 좌표로 대조해
누락·없는 값·불일치·선택 불일치를 칸 위치에 표시한다. 입력 화면의 대조는 worker/xv_core.js(같은 규칙 —
tests/xv_vectors.json 으로 두 구현이 같은 답을 내는지 시험).

정합(원본 그림 → 양식 좌표)
  ① 처음 짐작: 사진이면 종이 윤곽(네 모서리), 스캔이면 쪽 크기 비율 + 기울기(core.deskew.estimate_skew)
  ② 라벨 앵커: 양식에 인쇄된 라벨 글자(PDF 글자 레이어, 없으면 양식 그림 판독)를 원본 판독 글자와 맞대어,
     같은 글자가 양쪽에 하나씩만 있는 것을 대응점으로 투영 변환(호모그래피, RANSAC)을 구한다.
     대응점 4쌍 이상 · 재투영 오차 RMS 가 쪽 폭의 1.5% 이하일 때만 쓴다.
  ③ 표 선 밝기 정합(ECC, 투영 변환): ①·② 에서 출발해 양식 그림과 원본의 선·글자가 겹치도록 다듬는다.
  후보(①, ①+③, ②, ②+③) 가운데 정합 점수가 가장 높은 것을 쓴다.
  정합 점수 = 양식에 인쇄된 선·글자 화소 가운데 펴 놓은 원본에서도 어두운 비율(0~1, 0.45 미만이면 '정합 불확실').
칸별 원본 신호(펴 놓은 원본 · 가로 1600px)
  ink       칸 안쪽(가장자리 6% 뺌)에서 양식에 인쇄된 부분(선·라벨, 2px 넓힘)을 뺀 어두운 화소(밝기 140 미만) 비율
  ocr·conf  잉크가 있는 칸의 판독 후보와 신뢰도(인쇄된 부분을 지우고 2배 해상도로 다시 펴서 읽음)
  chk       체크 칸 — 인쇄된 네모(□) 둘레의 잉크로 √ 판정
  sel·mk    인쇄된 선택지 네모(또는 동그라미 칠 글자) 둘레의 잉크로 고른 선택지
"""
from __future__ import annotations

import io
import re
import threading
import unicodedata
from dataclasses import dataclass, field

DISPLAY_W = 1600        # 펴 놓은 원본(입력 화면 확대 미리보기·잉크 판정) 가로 픽셀 — A4 약 190dpi
READ_K = 2.0            # 판독할 때는 칸만 이 배율로 다시 편다
INK_DARK = 140          # 잉크로 볼 밝기(0~255) 상한
INK_HAS = 0.005         # 칸 안쪽 잉크 비율이 이 이상이면 '적혀 있음'(0.5%)
INK_NONE = 0.0015       # 이 미만이면 '비어 있음' — 사이 값은 판단하지 않는다
INK_PX_HAS = 60         # 칸이 커서 비율이 작아도 잉크 화소(가로 1600px 기준)가 이만큼이면 '적혀 있음'(손글씨 '1' 하나 정도)
INK_PX_MIN = 25         # 비율로 '적혀 있음'이어도 화소가 이보다 적으면 잡티로 본다(작은 칸)
INK_PX_NONE = 12        # 잉크 화소가 이보다 적으면 '비어 있음'
MARK_ON = 0.04          # 인쇄된 네모(√ 자리) 둘레 잉크가 이 이상이면 고른 것
CONF_STRONG = 0.8       # 판독 신뢰도가 이 이상인 불일치만 강한 경고(보내기 전에 확인)
REPROJ_MAX = 0.015      # 라벨 앵커 투영 변환 — 재투영 오차 RMS 상한(쪽 폭 대비)
SCORE_OK = 0.45         # 정합 점수가 이보다 낮으면 '정합 불확실'
_OCR_LOCK = threading.Lock()   # 판독 엔진은 한 번에 하나씩

TEXTUAL = ("text", "number", "date", "time", "datetime")


# ======================================================================= 대조 규칙(입력 화면 xv_core.js 와 같음)

_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
_JONG = ["", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ", "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ",
         "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"]


def jamo(s: str) -> str:
    """한글 음절을 자모로 푼다('갈대' → 'ㄱㅏㄹㄷㅐ'). 한글이 아닌 글자는 그대로."""
    out = []
    for ch in s:
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out.append(_CHO[c // 588])
            out.append(_JUNG[(c % 588) // 28])
            if c % 28:
                out.append(_JONG[c % 28])
        else:
            out.append(ch)
    return "".join(out)


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a or not b:
        return max(len(a), len(b))
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def norm_text(s) -> str:
    """비교용 — 호환 문자 정리, 빈칸·문장 부호 없앰, 영문 소문자."""
    t = unicodedata.normalize("NFKC", str(s if s is not None else ""))
    return re.sub(r"[\s\W_]+", "", t).lower()


def jamo_dist(a, b) -> int:
    return edit_distance(jamo(norm_text(a)), jamo(norm_text(b)))


_NUM = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?|[-+]?\.\d+")


def num_of(s) -> float | None:
    """글에서 첫 수(천 단위 쉼표 허용). 없으면 None."""
    if isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        return float(s)
    m = _NUM.search(unicodedata.normalize("NFKC", str(s or "")))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _ints(s) -> list[int]:
    return [int(x) for x in re.findall(r"\d+", unicodedata.normalize("NFKC", str(s or "")))]


def has_ink(sig: dict) -> bool:
    """칸에 손글씨가 있다 — 비율(작은 칸)과 화소 수(큰 칸에 짧게 쓴 경우)를 함께 본다."""
    ink, px = float(sig.get("ink") or 0), sig.get("px")
    if px is None:
        return ink >= INK_HAS
    return (ink >= INK_HAS and px >= INK_PX_MIN) or px >= INK_PX_HAS


def no_ink(sig: dict) -> bool:
    ink, px = float(sig.get("ink") or 0), sig.get("px")
    if px is None:
        return ink < INK_NONE
    return px < INK_PX_NONE or (ink < INK_NONE and px < 2 * INK_PX_NONE)


def _digits(s) -> str:
    """날짜·시각 비교용 — 숫자 묶음을 두 자리로 맞춰 잇는다('9:30' → '0930', '2026.5.13' → '20260513')."""
    return "".join(g.zfill(2) for g in re.findall(r"\d+", unicodedata.normalize("NFKC", str(s or ""))))


def _blank(v) -> bool:
    if v is None or v is False:
        return True
    if isinstance(v, (list, tuple, set)):
        return not any(str(x).strip() for x in v)
    return str(v).strip() == ""


def _as_list(v) -> list[str]:
    if v is None or v is False:
        return []
    if isinstance(v, (list, tuple, set)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [str(v).strip()] if str(v).strip() else []


def compare_cell(ftype: str, typed, sig: dict | None, *, options=None, resolve=None) -> dict | None:
    """칸 하나의 대조 판정 — {'v': 판정, 'o'?: 원본 후보}. 원본 신호가 없으면 None.

    resolve(이름) → 분류군 식별자(종명 칸 — core/species). 입력값과 판독 후보가 둘 다 분류군으로 찾아지면 글자 대신
    분류군으로 대조한다: 같은 분류군(이명·학명·국명 차이)이면 일치(syn=1), 다른 분류군이면 글자 하나 차이여도 불일치(tx=1).

    판정  ok · missing(종이에 있는데 비움) · extra(종이에 없는 값) · mismatch(판독과 다름 — 신뢰도 높음)
          · weak(판독과 다름 — 신뢰도 낮음, 표시만) · choice(√ 위치가 다름)
    강한 판정(missing·extra·mismatch·choice)은 입력 화면이 보내기 전에 확인하게 한다."""
    if not isinstance(sig, dict):
        return None
    if ftype == "check":
        if "chk" not in sig:
            return None
        return {"v": "ok"} if bool(typed is True) == bool(sig["chk"]) else {"v": "choice", "o": bool(sig["chk"])}
    if ftype == "choice" and "sel" in sig and "mk" in sig:          # 인쇄된 네모로 판정한 선택
        a, b = set(_as_list(typed)), set(_as_list(sig.get("sel")))
        return {"v": "ok"} if a == b else {"v": "choice", "o": sorted(b)}
    ink = sig.get("ink")
    if not isinstance(ink, (int, float)):
        return None
    empty = _blank(typed)
    cand = str(sig.get("ocr") or "").strip()
    conf = float(sig.get("conf") or 0)
    if empty:
        return {"v": "missing", **({"o": cand} if cand else {})} if has_ink(sig) else {"v": "ok"}
    if no_ink(sig):
        return {"v": "extra"}
    if not cand:
        return {"v": "ok"}
    strong = conf >= CONF_STRONG
    if ftype == "choice":                                            # 글로 적힌 선택지 — 판독을 선택지에 맞춘 sel
        sel = _as_list(sig.get("sel"))
        if not sel:
            return {"v": "ok"}
        return {"v": "ok"} if set(_as_list(typed)) == set(sel) else {"v": "mismatch" if strong else "weak", "o": ", ".join(sel)}
    if ftype == "number":
        a, b = num_of(typed), num_of(cand)
        if a is None or b is None or abs(a - b) < 1e-9:
            return {"v": "ok"}
        return {"v": "mismatch" if strong else "weak", "o": cand}
    if ftype in ("date", "time", "datetime"):
        a, b = _digits(typed), _digits(cand)
        if not a or not b or a == b or int(a) == int(b):
            return {"v": "ok"}
        if len(_ints(typed)) == len(_ints(cand)):
            return {"v": "mismatch" if strong else "weak", "o": cand}
        return {"v": "weak", "o": cand}
    if sig.get("raw") or isinstance(sig.get("cands"), list):        # 종 사전으로 바로잡은 판독 — 원래 판독이나 후보와 같게 옮겼으면 일치
        tn = norm_text(typed)
        if (sig.get("raw") and norm_text(sig["raw"]) == tn) or any(norm_text(c) == tn for c in sig.get("cands") or []):
            return {"v": "ok"}
    if callable(resolve):
        a, b = resolve(str(typed)), resolve(cand)
        if a and b:
            if a == b:
                return {"v": "ok"} if norm_text(typed) == norm_text(cand) else {"v": "ok", "syn": 1}
            return {"v": "mismatch" if strong else "weak", "o": cand, "tx": 1}
    d = jamo_dist(typed, cand)
    if d == 0:
        return {"v": "ok"}
    if d >= 2:
        return {"v": "mismatch" if strong else "weak", "o": cand}
    return {"v": "weak", "o": cand}


STRONG = ("missing", "extra", "mismatch", "choice")


def compare_record(fields: list[dict], values: dict, signals: dict, resolve=None) -> dict:
    """기록 하나와 원본 신호 전체 대조 → {칸 키: 판정}. 칸 키는 항목 키, 표 칸은 '항목#줄,열'.
    resolve: 종명 칸(맥락 출처 species)의 이름 → 분류군 식별자(core/species.Index) — 주면 종명 칸은 분류군으로 대조."""
    out: dict = {}
    cells = (signals or {}).get("cells") or {}
    for f in fields:
        k, t = f.get("key"), f.get("type")
        sig = cells.get(k)
        if not k or not isinstance(sig, dict) or t in ("title", "image"):
            continue
        v = (values or {}).get(k)
        if t == "table":
            grid = sig.get("cells")
            if not isinstance(grid, list):
                continue
            cols = f.get("columns") or ["값"]
            ct = f.get("col_types") or {}
            cc = f.get("col_ctx") or {}
            rows = v if isinstance(v, list) else []
            for ri, srow in enumerate(grid):
                for ci, csig in enumerate(srow or []):
                    if ci >= len(cols):
                        continue
                    r = rows[ri] if ri < len(rows) and isinstance(rows[ri], dict) else {}
                    got = compare_cell("number" if ct.get(cols[ci]) == "number" else "text", r.get(cols[ci], ""), csig,
                                       resolve=resolve if cc.get(cols[ci]) == "species" else None)
                    if got:
                        out[f"{k}#{ri},{ci}"] = got
            continue
        got = compare_cell(t, v, sig, options=f.get("options"), resolve=resolve if f.get("ctx") == "species" else None)
        if got:
            out[k] = got
    return out


# ======================================================================= 그림 읽기

def _cv():
    import cv2
    import numpy as np
    return cv2, np


def load_images(data: bytes, name: str = "") -> list:
    """올린 파일 → 쪽 그림 목록(BGR). PDF 는 쪽마다(스캔이면 원래 해상도, 최대 300dpi), 그림은 사진 방향(EXIF)대로."""
    cv2, np = _cv()
    head = data[:8]
    if head.startswith(b"%PDF") or name.lower().endswith(".pdf"):
        import fitz
        out = []
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            for page in doc:
                imgs = page.get_images(full=True)
                dpi = 200
                if len(imgs) == 1 and not page.get_text("words"):
                    dpi = max(150, min(300, round(imgs[0][2] / max(1.0, page.rect.width) * 72)))
                pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
                rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                out.append(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
        finally:
            doc.close()
        return out
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im).convert("RGB")
    s = min(1.0, 3600 / max(im.size))            # 휴대전화 원본(4000px 넘는 것)은 줄여서
    if s < 1:
        im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    return [cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)]


def _gray(img):
    cv2, _ = _cv()
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


# ======================================================================= 양식(기준) 쪽

@dataclass
class Reference:
    """양식 쪽마다 기준 그림(예시 값을 지운 빈 양식, 가로 DISPLAY_W 회색)과 라벨 글자(가운데 좌표, 기준 그림 픽셀)."""
    pages: dict = field(default_factory=dict)      # 쪽 번호 → 회색 그림
    words: dict = field(default_factory=dict)      # 쪽 번호 → [(정리한 글자, cx, cy)]
    order: list = field(default_factory=list)      # 양식 쪽 번호 순서(view.pages)


def build_reference(pdf_path: str, boxes: list[dict], definition: dict, *, use_ocr: bool = True) -> Reference:
    """양식 PDF·박스·정의 → 기준 쪽. 휴대전화 '조사표 보며 입력' 쪽 그림과 같은 방식(core.form_view.build_view)으로
    예시 값을 지운 빈 양식을 그린다 — 작성 예시 양식으로 만든 템플릿이어도 원본의 손글씨만 잉크로 남게."""
    cv2, np = _cv()
    import fitz

    from core.form_view import build_view
    view, images = build_view(str(pdf_path), boxes, definition)
    if not view or not images:
        raise ValueError("양식 그림을 만들지 못했습니다(양식 PDF·박스를 확인하세요).")
    ref = Reference(order=[int(p["page"]) for p in view["pages"]])
    doc = fitz.open(str(pdf_path))
    try:
        for pno, png, _mime in images:
            g = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
            h = round(g.shape[0] * DISPLAY_W / g.shape[1])
            g = cv2.resize(g, (DISPLAY_W, h), interpolation=cv2.INTER_CUBIC)
            ref.pages[pno] = g
            page = doc[pno]
            k = DISPLAY_W / page.rect.width
            words = [(norm_text(w[4]), (w[0] + w[2]) / 2 * k, (w[1] + w[3]) / 2 * k) for w in page.get_text("words")]
            words = [w for w in words if w[0]]
            if len(words) < 15 and use_ocr:             # 스캔으로 만든 양식 — 기준 그림을 판독
                words = _ocr_words(g)
            ref.words[pno] = words
    finally:
        doc.close()
    return ref


def _ocr_words(gray) -> list[tuple[str, float, float]]:
    """그림의 글자(정리한 글자, 가운데 x, y). 판독 엔진이 없으면 빈 목록."""
    cv2, _ = _cv()
    from core import ocr
    try:
        if not ocr.available():
            return []
        ok, buf = cv2.imencode(".png", gray)
        with _OCR_LOCK:
            words = ocr.ocr_image(buf.tobytes(), 1.0)
    except Exception:  # noqa: BLE001
        return []
    return [(norm_text(w.text), (w.x0 + w.x1) / 2, (w.y0 + w.y1) / 2) for w in words if norm_text(w.text)]


# ======================================================================= 정합

def _page_quad(gray):
    """사진 속 종이의 네 모서리(왼위·오위·오아래·왼아래). 종이가 그림 전체를 채우는 스캔이면 None."""
    cv2, np = _cv()
    h, w = gray.shape
    s = 900 / max(h, w)
    small = cv2.resize(gray, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
    blur = cv2.GaussianBlur(small, (5, 5), 0)
    _, bw = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    area = cv2.contourArea(c)
    sh, sw = small.shape
    if area < 0.25 * sw * sh or area > 0.97 * sw * sh:
        return None
    ap = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
    if len(ap) != 4 or not cv2.isContourConvex(ap):
        return None
    pts = ap.reshape(4, 2).astype(np.float64) / s
    sm, df = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(sm)], pts[np.argmin(df)], pts[np.argmax(sm)], pts[np.argmax(df)]])


def _initial(ref_shape, sheet_gray):
    """처음 짐작 H(기준 픽셀 → 원본 픽셀)와 방법 이름."""
    cv2, np = _cv()
    rh, rw = ref_shape
    sh, sw = sheet_gray.shape
    quad = _page_quad(sheet_gray)
    if quad is not None:
        src = np.array([[0, 0], [rw, 0], [rw, rh], [0, rh]], np.float64)
        return cv2.getPerspectiveTransform(src.astype(np.float32), quad.astype(np.float32)).astype(np.float64), "page"
    k = min(sw / rw, sh / rh)
    ox, oy = (sw - rw * k) / 2, (sh - rh * k) / 2
    H = np.array([[k, 0, ox], [0, k, oy], [0, 0, 1]], np.float64)
    try:
        from core.deskew import MIN_DEG, estimate_skew
        s = 1200 / max(sw, 1)
        a = estimate_skew(cv2.resize(sheet_gray, (1200, round(sh * s)), interpolation=cv2.INTER_AREA))
    except Exception:  # noqa: BLE001
        a = None
    if a is not None and abs(a) >= MIN_DEG:
        R = np.vstack([cv2.getRotationMatrix2D((sw / 2, sh / 2), -a, 1.0), [0, 0, 1]])   # 원본이 a 만큼 처짐
        H = R @ H
        return H, "skew"
    return H, "scale"


def _project(H, pts):
    _, np = _cv()
    p = np.hstack([pts, np.ones((len(pts), 1))]) @ H.T
    return p[:, :2] / p[:, 2:3]


def _sane(H, ref_shape, sheet_shape) -> bool:
    """뒤집히거나 찌그러진 변환을 버린다 — 쪽 네 모서리가 볼록한 사각형이고 넓이가 원본의 10~150%."""
    cv2, np = _cv()
    if H is None or not np.all(np.isfinite(H)):
        return False
    rh, rw = ref_shape
    q = _project(H, np.array([[0, 0], [rw, 0], [rw, rh], [0, rh]], np.float64)).astype(np.float32)
    if not cv2.isContourConvex(q.reshape(-1, 1, 2)):
        return False
    a = cv2.contourArea(q)
    sh, sw = sheet_shape
    return 0.10 * sw * sh <= a <= 1.5 * sw * sh


def anchor_homography(ref_words, sheet_words, H0, ref_shape, sheet_shape):
    """라벨 앵커 대응점 → (H, 대응점 수, 재투영 RMS/쪽 폭) 또는 None.
    양쪽에 하나씩만 있는 2글자 이상(숫자만은 뺌 — 손으로 쓴 값일 수 있다) 글자를 짝짓는다."""
    cv2, np = _cv()

    def uniq(words):
        cnt: dict = {}
        for t, x, y in words:
            if len(t) >= 2 and not t.isdigit():
                cnt.setdefault(t, []).append((x, y))
        return {t: v[0] for t, v in cnt.items() if len(v) == 1}

    A, B = uniq(ref_words), uniq(sheet_words)
    common = [t for t in A if t in B]
    if len(common) < 4:
        return None
    src = np.array([A[t] for t in common], np.float64)
    dst = np.array([B[t] for t in common], np.float64)
    sw = sheet_shape[1]
    near = np.linalg.norm(_project(H0, src) - dst, axis=1) < 0.15 * sw   # 처음 짐작과 너무 먼 짝은 다른 글자
    if near.sum() >= 4:
        src, dst = src[near], dst[near]
    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 0.01 * sw)
    if H is None or mask is None:
        return None
    inl = mask.ravel().astype(bool)
    if inl.sum() < 4 or not _sane(H, ref_shape, sheet_shape):
        return None
    err = float(np.sqrt(np.mean(np.sum((_project(H, src[inl]) - dst[inl]) ** 2, axis=1)))) / sw
    if err > REPROJ_MAX:
        return None
    return H, int(inl.sum()), round(err, 4)


def ecc_refine(ref_gray, sheet_gray, H):
    """표 선 밝기 정합(ECC, 투영 변환)으로 H 를 다듬는다 — 400px → 800px 두 단계. 실패하면 None."""
    cv2, np = _cv()
    rh, rw = ref_gray.shape
    sh, sw = sheet_gray.shape
    cur = H.copy()
    for W in (400, 800):
        sr, ss = W / rw, W / sw
        r = cv2.resize(ref_gray, (W, round(rh * sr)), interpolation=cv2.INTER_AREA).astype(np.float32)
        s = cv2.resize(sheet_gray, (W, round(sh * ss)), interpolation=cv2.INTER_AREA).astype(np.float32)
        Sr, Ss = np.diag([sr, sr, 1.0]), np.diag([ss, ss, 1.0])
        warp = (Ss @ cur @ np.linalg.inv(Sr)).astype(np.float32)
        warp /= warp[2, 2]
        try:
            _cc, warp = cv2.findTransformECC(r, s, warp, cv2.MOTION_HOMOGRAPHY,
                                             (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 80, 1e-5), None, 5)
        except cv2.error:
            return None
        cur = np.linalg.inv(Ss) @ warp.astype(np.float64) @ Sr
    return cur if _sane(cur, ref_gray.shape, sheet_gray.shape) else None


def warp_to_ref(sheet, H, ref_shape, out_w: int | None = None):
    """원본을 양식 좌표계로 편다(가로 out_w, 기본은 기준 그림 크기)."""
    cv2, np = _cv()
    rh, rw = ref_shape
    out_w = out_w or rw
    k = rw / out_w
    out_h = round(rh / k)
    M = H @ np.diag([k, k, 1.0])
    border = 255 if sheet.ndim == 2 else (255, 255, 255)
    return cv2.warpPerspective(sheet, M, (out_w, out_h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=border)


def align_score(ref_gray, warped_gray) -> float:
    """양식에 인쇄된 선·글자 화소 가운데 펴 놓은 원본에서도 어두운(2px 안) 비율."""
    cv2, np = _cv()
    dark = ref_gray < 150
    n = int(dark.sum())
    if n < 200:
        return 0.0
    wd = cv2.dilate((warped_gray < 175).astype(np.uint8), np.ones((5, 5), np.uint8))
    return round(float((wd[dark] > 0).mean()), 3)


@dataclass
class Alignment:
    H: object                 # 기준 픽셀 → 원본 픽셀
    method: str
    score: float
    anchors: int = 0
    err: float | None = None


def register(ref_gray, ref_words, sheet_gray, sheet_words=None) -> Alignment:
    """원본 쪽 하나를 기준 쪽에 맞춘다 — 후보 가운데 정합 점수가 가장 높은 것."""
    H0, how = _initial(ref_gray.shape, sheet_gray)
    cands: list[Alignment] = []

    def add(H, method, anchors=0, err=None):
        if H is not None and _sane(H, ref_gray.shape, sheet_gray.shape):
            cands.append(Alignment(H, method, align_score(ref_gray, warp_to_ref(sheet_gray, H, ref_gray.shape)), anchors, err))

    add(H0, how)
    if sheet_words:
        got = anchor_homography(ref_words or [], sheet_words, H0, ref_gray.shape, sheet_gray.shape)
        if got:
            Ha, n, err = got
            add(Ha, "anchor", n, err)
            add(ecc_refine(ref_gray, sheet_gray, Ha), "anchor+ecc", n, err)
    add(ecc_refine(ref_gray, sheet_gray, H0), how + "+ecc")
    if not cands:
        return Alignment(H0, how, 0.0)
    return max(cands, key=lambda a: (a.score, a.method.startswith("anchor"), a.method.endswith("+ecc")))   # 같으면 다듬은 것


# ======================================================================= 칸별 원본 신호

def _rect_px(r, W, H, shrink: float = 0.0, pad: int = 0):
    x0, y0, x1, y1 = r[0] * W, r[1] * H, r[2] * W, r[3] * H
    sx = (x1 - x0) * shrink + pad
    sy = (y1 - y0) * shrink + pad
    return int(round(x0 + sx)), int(round(y0 + sy)), int(round(x1 - sx)), int(round(y1 - sy))


def _grow(r, k: float):
    w, h = r[2] - r[0], r[3] - r[1]
    return [r[0] - w * k, r[1] - h * k, r[2] + w * k, r[3] + h * k]


def ink_mask(warped_gray, ref_gray):
    """손글씨 잉크(양식에 인쇄된 선·글자는 2px 넓혀 뺌, 점 같은 잡티는 지움)."""
    cv2, np = _cv()
    printed = cv2.dilate((ref_gray < 200).astype(np.uint8), np.ones((5, 5), np.uint8))
    ink = ((warped_gray < INK_DARK) & (printed == 0)).astype(np.uint8)
    return cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))


def _ratio(mask, box) -> float:
    return _ink_px(mask, box)[0]


def _ink_px(mask, box) -> tuple[float, int]:
    """(잉크 비율, 잉크 화소 수)."""
    x0, y0, x1, y1 = box
    h, w = mask.shape
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return 0.0, 0
    sub = mask[y0:y1, x0:x1]
    n = int(sub.sum())
    return n / sub.size, n


def read_cell(sheet_gray, H, ref_gray, r, ftype: str) -> tuple[str, float]:
    """칸을 READ_K 배 해상도로 다시 펴서(인쇄된 부분은 흰색으로) 판독 → (글자, 신뢰도)."""
    cv2, np = _cv()
    from core import ocr
    rh, rw = ref_gray.shape
    x0, y0, x1, y1 = _rect_px(r, rw, rh, 0.02, 1)
    if x1 - x0 < 6 or y1 - y0 < 6:
        return "", 0.0
    K = READ_K
    ow, oh = round((x1 - x0) * K), round((y1 - y0) * K)
    M = H @ np.array([[1 / K, 0, x0], [0, 1 / K, y0], [0, 0, 1]], np.float64)
    crop = cv2.warpPerspective(sheet_gray, M, (ow, oh), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    pr = cv2.resize(ref_gray[y0:y1, x0:x1], (ow, oh), interpolation=cv2.INTER_NEAREST)
    printed = cv2.dilate((pr < 200).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    crop = crop.copy()
    crop[printed] = 255
    allow = "0123456789.-,+" if ftype == "number" else ("0123456789.-/:~ " if ftype in ("date", "time", "datetime") else None)
    with _OCR_LOCK:
        return ocr.read_crop(crop, allow)


def cell_signals(sheet_gray, H, warped_gray, ref_gray, page: int, view: dict, fields: list[dict], *,
                 use_ocr: bool = True) -> dict:
    """이 쪽에 자리가 있는 항목들의 원본 신호 → {항목 키: 신호}."""
    _, np = _cv()
    rh, rw = ref_gray.shape
    mask = ink_mask(warped_gray, ref_gray)
    out: dict = {}
    items = (view or {}).get("items") or {}
    for f in fields:
        k, t = f.get("key"), f.get("type")
        it = items.get(k)
        if not it or int(it.get("p", -1)) != page or t in ("title", "image"):
            continue

        def textual(r, tt):
            ink, px = _ink_px(mask, _rect_px(r, rw, rh, 0.06, 2))
            s: dict = {"ink": round(ink, 4), "px": px}
            if use_ocr and has_ink(s) and tt in TEXTUAL:
                txt, conf = read_cell(sheet_gray, H, ref_gray, r, tt)
                if txt:
                    s["ocr"], s["conf"] = txt[:80], round(float(conf), 3)
            return s

        if t == "table":
            cells = it.get("cells")
            if cells and cells.get("rows") and cells.get("cols"):
                cols = f.get("columns") or ["값"]
                ct = f.get("col_types") or {}
                grid = []
                for ry in cells["rows"]:
                    row = []
                    for ci, cx in enumerate(cells["cols"][:len(cols)]):
                        row.append(textual([cx[0], ry[0], cx[1], ry[1]], "number" if ct.get(cols[ci]) == "number" else "text"))
                    grid.append(row)
                out[k] = {"cells": grid}
            else:
                ink, px = _ink_px(mask, _rect_px(it["r"], rw, rh, 0.04, 2))
                out[k] = {"ink": round(ink, 4), "px": px}
            continue
        if t == "check":
            if it.get("sq"):
                v = _ratio(mask, _rect_px(_grow(it["sq"], 0.4), rw, rh))
                out[k] = {"chk": v >= MARK_ON, "ink": round(v, 4)}
            else:
                v, px = _ink_px(mask, _rect_px(it["r"], rw, rh, 0.06, 2))
                out[k] = {"chk": has_ink({"ink": v, "px": px}), "ink": round(v, 4), "px": px}
            continue
        if t == "choice" and it.get("marks"):
            mk = {}
            for m in it["marks"]:
                g = _grow(m["r"], 0.6 if m.get("circle") else 0.4)
                mk[str(m.get("label", ""))] = round(_ratio(mask, _rect_px(g, rw, rh)), 4)
            on = [lab for lab, v in mk.items() if v >= MARK_ON]
            if len(on) > 1 and not f.get("multiple"):
                top = max(mk[x] for x in on)
                on = [x for x in on if mk[x] >= 0.6 * top]          # 비슷하면 둘 다(사람이 확인)
            out[k] = {"sel": sorted(on), "mk": mk}
            continue
        s = textual(it["r"], t if t in TEXTUAL else "text")
        if t == "choice" and s.get("ocr"):                            # 글로 적은 선택지 → 가장 가까운 선택지
            best = min(((jamo_dist(s["ocr"], o), o) for o in (f.get("options") or [])), default=None)
            if best and best[0] <= max(1, len(jamo(norm_text(best[1]))) // 3):
                s["sel"] = [best[1]]
        out[k] = s
    return out


# ======================================================================= 원본 한 벌 처리

@dataclass
class SheetPage:
    page: int                 # 양식 쪽 번호
    source: int               # 올린 파일의 몇째 쪽(0부터)
    align: Alignment
    jpeg: bytes = b""         # 펴 놓은 원본(가로 DISPLAY_W)


@dataclass
class Sheet:
    name: str
    pages: list = field(default_factory=list)       # [SheetPage]
    signals: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)

    def summary(self) -> dict:
        return {"name": self.name, "pages": [{"page": p.page, "source": p.source, "method": p.align.method,
                                              "score": p.align.score, "anchors": p.align.anchors, "err": p.align.err}
                                             for p in self.pages], "warnings": self.warnings}


def _jpeg(img, limit: int = 900 * 1024) -> bytes:
    cv2, _ = _cv()
    for q in (78, 68, 58, 48):
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q, cv2.IMWRITE_JPEG_OPTIMIZE, 1])
        if ok and len(buf) <= limit:
            return buf.tobytes()
    small = cv2.resize(img, (img.shape[1] * 3 // 4, img.shape[0] * 3 // 4), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 60])
    return buf.tobytes()


def _sheet_words(gray, use_ocr: bool):
    """원본 쪽의 판독 글자(가로 1800px 로 줄여 읽고 원래 좌표로) — 엔진이 없으면 None."""
    cv2, _ = _cv()
    if not use_ocr:
        return None
    from core import ocr
    try:
        if not ocr.available():
            return None
    except Exception:  # noqa: BLE001
        return None
    h, w = gray.shape
    s = min(1.0, 1800 / w)
    small = cv2.resize(gray, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA) if s < 1 else gray
    return [(t, x / s, y / s) for t, x, y in _ocr_words(small)]


def _match_count(ref_words, sheet_words) -> int:
    a = {t for t, _, _ in ref_words if len(t) >= 2 and not t.isdigit()}
    b = {t for t, _, _ in sheet_words if len(t) >= 2 and not t.isdigit()}
    return len(a & b)


def identify_pages(ref: Reference, grays: list, words: list) -> list[int | None]:
    """올린 쪽마다 양식의 몇째 쪽인지(못 맞추면 None) — 양식이 한 쪽이면 모두 그 쪽.
    판독 글자가 있으면 같은 라벨 수, 없으면 처음 짐작 + ECC 의 정합 점수로 고른다."""
    if len(ref.order) == 1:
        return [ref.order[0]] * len(grays)
    out: list[int | None] = []
    for g, ws in zip(grays, words):
        if ws:
            best = max(ref.order, key=lambda p: _match_count(ref.words.get(p, []), ws))
            out.append(best if _match_count(ref.words.get(best, []), ws) >= 3 else None)
            continue
        scores = []
        for p in ref.order:
            H0, _ = _initial(ref.pages[p].shape, g)
            He = ecc_refine(ref.pages[p], g, H0)
            H = He if He is not None else H0
            scores.append((align_score(ref.pages[p], warp_to_ref(g, H, ref.pages[p].shape)), p))
        sc, p = max(scores)
        out.append(p if sc >= SCORE_OK else None)
    return out


def group_sheets(ids: list[int | None], order: list[int]) -> list[list[int]]:
    """쪽 번호 차례 → 원본 벌(올린 쪽 순번 목록). 앞 쪽보다 같거나 앞선 양식 쪽이 나오면 새 벌, 못 맞춘 쪽(사진 등)은 건너뜀."""
    groups: list[list[int]] = []
    last = None
    for i, p in enumerate(ids):
        if p is None:
            continue
        pos = order.index(p)
        if not groups or last is None or pos <= last:
            groups.append([])
        groups[-1].append(i)
        last = pos
    return groups


def process(files: list[tuple[str, bytes]], ref: Reference, view: dict, fields: list[dict], *,
            use_ocr: bool = True, progress=None) -> list[Sheet]:
    """올린 파일들 → 원본 벌 목록(쪽마다 정합·펴기, 칸별 신호)."""
    imgs: list = []
    names: list = []
    for name, data in files:
        for i, im in enumerate(load_images(data, name)):
            imgs.append(im)
            names.append((name, i))
    grays = [_gray(im) for im in imgs]
    total = len(imgs) * 2
    step = 0

    def tick(msg):
        nonlocal step
        step += 1
        if progress:
            progress(step, total, msg)

    words = []
    for i, g in enumerate(grays):
        words.append(_sheet_words(g, use_ocr))
        tick(f"{i + 1}/{len(grays)}쪽 글자 찾기")
    ids = identify_pages(ref, grays, words)
    sheets: list[Sheet] = []
    for grp in group_sheets(ids, ref.order):
        nm, pi = names[grp[0]]
        base = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", nm)
        sh = Sheet(name=f"{base} {pi + 1}쪽" if len(imgs) > 1 and sum(1 for n, _ in names if n == nm) > 1 else base)
        cells: dict = {}
        pages_meta = []
        for i in grp:
            p = ids[i]
            rg = ref.pages[p]
            al = register(rg, ref.words.get(p, []), grays[i], words[i])
            warped_g = warp_to_ref(grays[i], al.H, rg.shape)
            warped_c = warp_to_ref(imgs[i], al.H, rg.shape)
            if al.score < SCORE_OK:
                sh.warnings.append(f"{p + 1}쪽 정합 불확실(점수 {al.score:.2f}) — 원본이 이 양식이 맞는지, 많이 접히거나 잘리지 않았는지 확인하세요.")
            cells.update(cell_signals(grays[i], al.H, warped_g, rg, p, view, fields, use_ocr=use_ocr))
            sh.pages.append(SheetPage(page=p, source=i, align=al, jpeg=_jpeg(warped_c)))
            pages_meta.append({"page": p, "method": al.method, "score": al.score, "anchors": al.anchors, "err": al.err})
            tick(f"{i + 1}/{len(grays)}쪽 맞추기·칸 읽기")
        missing = [p for p in ref.order if p not in {sp.page for sp in sh.pages}]
        if missing:
            sh.warnings.append("원본에 없는 양식 쪽: " + ", ".join(str(p + 1) for p in missing))
        sh.signals = {"v": 1, "pages": pages_meta, "cells": cells, "ocr": bool(use_ocr and any(words))}
        sheets.append(sh)
    skipped = [i for i, p in enumerate(ids) if p is None]
    if skipped and sheets:
        sheets[0].warnings.append(f"양식과 맞지 않아 건너뛴 쪽 {len(skipped)}개(사진 쪽 등)")
    return sheets


# ======================================================================= 전사 품질(기록의 대조 기록 meta.xv 모음)

def _num(x) -> float:
    """휴대전화가 보낸 대조 기록 값을 수로 — 형식이 틀리면 0(한 기록 때문에 전사 품질 화면이 멈추지 않게)."""
    try:
        return float(x) if not isinstance(x, bool) else 0.0
    except (TypeError, ValueError):
        return 0.0


def quality(fields: list[dict], records: list[dict], sheets: dict | None = None) -> dict:
    """원본을 보며 옮겨 적은 기록들의 전사 품질 — 칸별·보낸 사람별.

    records: 현재 기록(고친 기록은 최신 값) — meta.xv = {sid, ms, n:{cells}, items:{칸: {v, t, f, o, c, a, k, e}}}
      v 판정 · t 대조할 때 쓴 값 · f 보낸 값 · a 후보 채택 · k 그대로 둠(확인) · e 표시 뒤 고친 횟수
    전사 오류 = 강한 판정을 받고 값을 바꾼(채택 또는 고침) 칸. 그대로 둔 칸은 판독·잉크 쪽 오류로 본다."""
    labels = {f["key"]: f.get("label") or f["key"] for f in fields if f.get("key")}
    per_field: dict = {}
    per_sender: dict = {}
    n_sheets = 0
    for e in records:
        m = e.get("meta") or {}
        xv = m.get("xv")
        if not isinstance(xv, dict):
            continue
        n_sheets += 1
        who = str(m.get("sender") or "이름 없음")[:40]
        ps = per_sender.setdefault(who, {"sheets": 0, "ms": 0, "fixed": 0, "kept": 0, "cells": 0})
        ps["sheets"] += 1
        ps["ms"] += int(_num(xv.get("ms")))
        n_ = xv.get("n") if isinstance(xv.get("n"), dict) else {}
        ps["cells"] += int(_num(n_.get("cells")))
        flds = xv.get("fields") if isinstance(xv.get("fields"), list) else []
        items = xv.get("items") if isinstance(xv.get("items"), dict) else {}
        for ck in flds:
            ck = str(ck)
            if ck in labels:
                per_field.setdefault(ck, {"label": labels[ck], "seen": 0, "flag": 0, "fixed": 0, "kept": 0})["seen"] += 1
        for ck, it in items.items():
            if not isinstance(it, dict) or str(ck).startswith("ctx:"):   # 현장 맥락 확인은 전사 오류가 아니다
                continue
            k = str(ck).split("#", 1)[0]
            pf = per_field.setdefault(k, {"label": labels.get(k, k), "seen": 0, "flag": 0, "fixed": 0, "kept": 0})
            if it.get("v") not in STRONG:
                continue
            pf["flag"] += 1
            if it.get("a") or _num(it.get("e")) > 0:
                pf["fixed"] += 1
                ps["fixed"] += 1
            elif it.get("k"):
                pf["kept"] += 1
                ps["kept"] += 1
    rows = []
    for k, pf in per_field.items():
        seen = max(pf["seen"], 1)
        rate = pf["fixed"] / seen
        rows.append({"key": k, **pf, "rate": round(rate, 3), "caution": pf["fixed"] >= 2 and rate >= 0.15})
    rows.sort(key=lambda r: (-r["rate"], -r["fixed"], r["label"]))
    senders = [{"sender": s, **v, "avg_sec": round(v["ms"] / max(1, v["sheets"]) / 1000, 1),
                "fix_per_sheet": round(v["fixed"] / max(1, v["sheets"]), 2)} for s, v in per_sender.items()]
    senders.sort(key=lambda r: -r["sheets"])
    return {"sheets": n_sheets, "fields": rows, "senders": senders,
            "fixed": sum(r["fixed"] for r in rows), "kept": sum(r["kept"] for r in rows)}
