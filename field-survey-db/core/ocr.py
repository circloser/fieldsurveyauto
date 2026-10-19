"""스캔(이미지) PDF용 OCR — 렌더 이미지에서 글자+위치를 얻는다.

엔진은 교체 가능(pluggable). 우선순위: rapidocr(설치 쉬움, 한국어) → pytesseract(별도 설치).
어느 것도 없으면 available()=False 이고, 호출 시 명확한 안내 오류를 던진다.
텍스트 PDF는 OCR이 필요 없으므로, needs_ocr 페이지에만 사용한다.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

_ENGINE = None          # 로드된 엔진 객체
_ENGINE_KIND = None     # "rapidocr" | "tesseract" | None
_TRIED = False
# 엔진 로드(수~십 초)는 한 번만, 그리고 로드가 끝날 때까지 다른 요청이 기다리게 한다.
# (잠금이 없으면 로드 중에 들어온 요청이 '엔진 없음'으로 보고 OCR을 건너뛴다 —
#  스캔 문서의 칸 글자가 비어 항목명이 '칸'으로 나오는 증상)
_LOCK = threading.Lock()


@dataclass
class OcrWord:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str


def _reader_kwargs() -> dict:
    """EasyOCR Reader 인자 — 장치(GPU/CPU)는 성능 프로필이 정하고, 포터블(exe)이면 동봉 모델 사용."""
    import os
    import sys

    from core import perf

    # CPU int8 양자화는 끈다: 일부 CPU·가상 PC에서 '잘못된 명령(0xC000001D)'으로 프로그램이 통째로 죽고
    # (GitHub 빌드 서버에서 실제 발생), 켜도 빠르지 않다(스캔 6쪽 56.1초 vs 56.9초 — 글자 위치 찾기가 대부분).
    # 끄면 GPU와 같은 원본 모델이라 CPU·GPU PC 결과도 같아진다(켰을 때와 글자 99.5% 동일).
    kwargs: dict = {"gpu": perf.use_gpu(), "quantize": False}
    # 포터블(exe) 배포: 번들에 모델이 동봉돼 있으면 그걸 사용(인터넷 불필요).
    # 경량 도우미: 환경설정에서 받아 둔 모델(SHA-256 확인됨)만 쓰고 EasyOCR 가 따로 내려받지 않게.
    # 둘 다 아니면 easyocr 기본 동작(~/.EasyOCR, 필요 시 자동 다운로드 — 개발 환경).
    if getattr(sys, "frozen", False):
        bundled = os.path.join(getattr(sys, "_MEIPASS", ""), "easyocr_models")
        if os.path.isdir(bundled):
            kwargs["model_storage_directory"] = bundled
            return kwargs
    from core import ocr_runtime
    if ocr_runtime.active():
        md = ocr_runtime.models_dir()
        if md is not None:
            kwargs["model_storage_directory"] = str(md)
            kwargs["download_enabled"] = False
    return kwargs


def _batch_size() -> int:
    """인식 배치 크기 — GPU면 여러 줄을 한 번에(빠름), CPU는 1(메모리 절약)."""
    from core import perf
    return 8 if perf.use_gpu() else 1


def device() -> str:
    """현재 OCR 장치 이름('GPU' | 'CPU')."""
    from core import perf
    return "GPU" if perf.use_gpu() else "CPU"


def _load_engine():
    if _TRIED:                # 이미 끝난 로드는 잠금 없이 바로
        return _ENGINE_KIND
    with _LOCK:               # 먼저 들어온 요청이 로드를 끝낼 때까지 기다린다
        if _TRIED:
            return _ENGINE_KIND
        return _load_engine_locked()


def _load_engine_locked():
    """엔진을 실제로 로드한다(반드시 _LOCK 안에서). _TRIED 는 로드가 끝난 뒤에 세운다 —
    로드 중에 들어온 요청이 '엔진 없음'으로 오해하지 않도록."""
    global _ENGINE, _ENGINE_KIND, _TRIED
    try:
        # 1) EasyOCR (한국어 정식 지원, pip만으로 설치 · 경량 도우미는 받아 둔 기능을 먼저 붙인다)
        try:
            from core import ocr_runtime
            ocr_runtime.activate()
            import easyocr

            from core import perf
            perf.apply()   # GPU면 cuDNN 자동 튜닝, CPU면 스레드 수 확보
            _ENGINE = easyocr.Reader(["ko", "en"], **_reader_kwargs())
            _ENGINE_KIND = "easyocr"
            return _ENGINE_KIND
        except Exception:  # noqa: BLE001
            pass
        # 2) pytesseract (Tesseract 바이너리 별도 설치 필요, 한국어 kor)
        try:
            import pytesseract  # noqa: F401
            _ENGINE = "tesseract"
            _ENGINE_KIND = "tesseract"
            return _ENGINE_KIND
        except Exception:  # noqa: BLE001
            pass
        _ENGINE_KIND = None
        return None
    finally:
        _TRIED = True


def available() -> bool:
    return _load_engine() is not None


def reset() -> None:
    """엔진이 없어서 실패했던 판정을 지운다 — 글자 인식 기능을 방금 받은 뒤 다시 켜지 않고 쓰도록."""
    global _TRIED
    with _LOCK:
        if _ENGINE_KIND is None:
            _TRIED = False


def ocr_image(png_bytes: bytes, scale: float = 1.0) -> list[OcrWord]:
    """PNG 이미지 바이트에서 (단어, 위치) 목록을 얻는다.

    scale: 이미지 픽셀 → PDF 포인트 변환 계수(= 72/dpi). 결과 좌표를 포인트로 맞춘다.
    """
    kind = _load_engine()
    if kind is None:
        raise RuntimeError(
            "OCR 엔진이 없습니다. 스캔(이미지) PDF를 읽으려면 rapidocr-onnxruntime "
            "설치가 필요합니다: pip install rapidocr-onnxruntime"
        )
    if kind == "easyocr":
        return _ocr_easy(png_bytes, scale)
    return _ocr_tesseract(png_bytes, scale)


def read_region(pdf_path: str, page_no: int, rect, dpi: int = 300, min_ink: float = 0.001) -> str:
    """쪽의 한 영역(칸 안쪽)만 크게 렌더해 다시 읽는다 — 쪽 전체 OCR이 놓친 외톨이 짧은 글자용.

    실제 사례: 저어새 조사표 스캔의 번식준비 '1'·'3', 이소 '4'(한 자리 숫자만 있는 칸) — 쪽 전체 OCR이 놓쳤다.
      ① 잉크가 거의 없으면(빈 칸) 읽지 않고, 납작한 덩어리 하나뿐이면 줄표 '-'
      ② 칸만 잘라 문턱을 낮춘 글자 찾기 — 대부분 여기서 맞는다('4' '3' '?')
      ③ 그래도 못 찾으면(가는 '1') 잉크 덩어리들(가장자리에 닿은 칸 선 자투리는 뺌)의 테두리만 잘라
         그 조각을 인식(확신도 0.5 이상만). 찾지 못하면 빈 값 — 지어내지 않는다.
    ③을 먼저 하면 흐리게 찍힌 '4'의 세로획만 덩어리로 잡혀 '1'로 읽혔다(6쪽 이소).
    실측(300dpi): 합성 칸 '1'·'3'·빈칸, 실제 1쪽 1·–, 5쪽 ?, 6쪽 3·4 모두 맞음."""
    x0, y0, x1, y1 = (float(v) for v in rect)
    if x1 - x0 < 4 or y1 - y0 < 4 or _load_engine() != "easyocr":
        return ""
    import cv2
    import fitz
    import numpy as np

    doc = fitz.open(pdf_path)
    try:
        pix = doc[page_no].get_pixmap(dpi=dpi, clip=fitz.Rect(x0, y0, x1, y1), colorspace=fitz.csGRAY)
    finally:
        doc.close()
    g = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    if g.size == 0 or float((g < 128).mean()) < min_ink:
        return ""
    H, W = g.shape
    n, _lab, stats, _ = cv2.connectedComponentsWithStats((g < 160).astype(np.uint8), 8)
    blobs = [stats[i] for i in range(1, n)
             if stats[i, cv2.CC_STAT_AREA] >= 15
             and stats[i, 0] > 0 and stats[i, 1] > 0
             and stats[i, 0] + stats[i, 2] < W and stats[i, 1] + stats[i, 3] < H]
    if not blobs:
        return ""
    if len(blobs) == 1 and blobs[0][3] <= max(4, 0.15 * blobs[0][2]) and blobs[0][2] >= 12:
        return "-"                                            # 납작한 덩어리 하나 = 줄표('–' 적힌 칸)
    big = cv2.copyMakeBorder(g, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
    res = _ENGINE.readtext(cv2.cvtColor(big, cv2.COLOR_GRAY2RGB), detail=1, paragraph=False,
                           text_threshold=0.4, low_text=0.25, min_size=4)
    res.sort(key=lambda r: (round(min(p[1] for p in r[0]) / 30), min(p[0] for p in r[0])))
    found = [str(t).strip() for _, t, _c in res if str(t).strip()]
    if found:
        return " ".join(found)
    bx0 = min(b[0] for b in blobs)
    by0 = min(b[1] for b in blobs)
    bx1 = max(b[0] + b[2] for b in blobs)
    by1 = max(b[1] + b[3] for b in blobs)
    pad = max(10, (by1 - by0) // 2)
    sub = cv2.copyMakeBorder(g[by0:by1, bx0:bx1], pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=255)
    h, w = sub.shape
    got = [str(t).strip() for _, t, c in _ENGINE.recognize(sub, horizontal_list=[[0, w, 0, h]], free_list=[],
                                                            detail=1)
           if float(c) >= 0.5 and str(t).strip()]
    return " ".join(got)


def read_crop(gray, allow: str | None = None) -> tuple[str, float]:
    """칸 하나만 자른 회색 그림(인쇄된 선·글자는 지운 것)을 읽어 (글자, 신뢰도 0~1) — 종이 원본 대조(core.cross_check).
    allow: 읽을 글자 목록(숫자 칸은 숫자만 — 손글씨 '1'을 'l'로 읽지 않게). 엔진이 없거나 못 읽으면 ("", 0.0)."""
    kind = _load_engine()
    if kind is None or gray is None or getattr(gray, "size", 0) == 0:
        return "", 0.0
    import cv2

    big = cv2.copyMakeBorder(gray, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
    if kind == "easyocr":
        kw = {"detail": 1, "paragraph": False, "text_threshold": 0.5, "low_text": 0.3, "min_size": 6}
        if allow:
            kw["allowlist"] = allow
        res = _ENGINE.readtext(cv2.cvtColor(big, cv2.COLOR_GRAY2RGB), **kw)
        line = max(12.0, big.shape[0] / 6)
        res.sort(key=lambda r: (round(min(p[1] for p in r[0]) / line), min(p[0] for p in r[0])))
        parts = [(str(t).strip(), float(c)) for _, t, c in res if str(t).strip()]
    else:
        import pytesseract
        from PIL import Image
        cfg = "--psm 6" + (f" -c tessedit_char_whitelist={allow.replace(' ', '')}" if allow else "")
        data = pytesseract.image_to_data(Image.fromarray(big), lang="kor+eng", config=cfg,
                                         output_type=pytesseract.Output.DICT)
        parts = [(str(t).strip(), max(0.0, float(c)) / 100) for t, c in zip(data["text"], data["conf"])
                 if str(t).strip() and float(c) >= 0]
    if not parts:
        return "", 0.0
    n = sum(len(p) for p, _ in parts)
    return " ".join(p for p, _ in parts), round(sum(len(p) * c for p, c in parts) / max(1, n), 3)


def _ocr_easy(png_bytes: bytes, scale: float) -> list[OcrWord]:
    import io

    import numpy as np
    from PIL import Image

    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    arr = np.array(img)
    # detail=1: [ (box[4pt], text, conf), ... ]
    result = _ENGINE.readtext(arr, detail=1, paragraph=False, batch_size=_batch_size())
    words: list[OcrWord] = []
    for box, text, _conf in result:
        xs = [pt[0] for pt in box]
        ys = [pt[1] for pt in box]
        words.append(OcrWord(min(xs) * scale, min(ys) * scale,
                             max(xs) * scale, max(ys) * scale, str(text)))
    return words


def _ocr_tesseract(png_bytes: bytes, scale: float) -> list[OcrWord]:
    import io

    import pytesseract
    from PIL import Image

    img = Image.open(io.BytesIO(png_bytes))
    data = pytesseract.image_to_data(img, lang="kor+eng",
                                     output_type=pytesseract.Output.DICT)
    words: list[OcrWord] = []
    n = len(data["text"])
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        words.append(OcrWord(x * scale, y * scale, (x + w) * scale, (y + h) * scale, txt))
    return words
