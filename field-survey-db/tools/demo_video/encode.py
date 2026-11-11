# -*- coding: utf-8 -*-
"""H.264 mp4 쓰기 — ffmpeg 없이 Windows 내장 인코더(Media Foundation)로.

두 가지 길
  · direct(기본): 합성한 프레임을 NV12(BT.709, 제한 범위)로 바꿔 이름 있는 파이프로 encode.ps1 에 흘린다 →
    WinRT MediaTranscoder 가 바로 H.264 로 인코딩한다. 중간 파일이 없고 손실이 한 번뿐이라 글자가 가장 또렷하다.
  · intermediate(대체): cv2.VideoWriter('mp4v') 로 중간 파일을 만든 뒤 transcode.ps1 로 H.264 로 바꾼다
    (하드웨어 가속 실패 시 -NoHardware 로 다시). direct 가 시작하지 못할 때 쓴다.

이 PC 에서 잰 값(정지 UI 화면, 합성 원본 대비 최종 mp4 PSNR — README 의 '측정값' 참고):
  direct 2.5Mbps ≈ 38~39dB(4:2:0 색 표본의 한계가 약 40dB), mp4v 중간 파일 경유 ≈ 36~37dB,
  MJPG AVI 경유는 Media Foundation 이 밝기 범위를 잘못 읽어 28dB(쓰지 않는다).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np

from .common import BUILD, FPS, H, PKG, W, log

ENCODE_PS1 = PKG / "encode.ps1"
TRANSCODE_PS1 = PKG / "transcode.ps1"
DEFAULT_BITRATE = 2_500_000           # 평균 비트레이트 기준일 때의 목표(품질 기준일 때는 참고값)
DEFAULT_QUALITY = 75                  # 품질 기준 인코딩(0~100). 0 이면 평균 비트레이트 기준으로 인코딩한다
MIN_QUALITY = 60                      # 크기 한도 때문에 낮출 때의 바닥(더 낮추면 분할 화면의 작은 글자가 36dB 아래로 내려간다)
GOP_SECONDS = 5                       # 키프레임 간격(초) — 기본 1초는 정지 화면이 많은 화면 녹화에 낭비가 크다
H264_PROFILE = 0                      # 0 = 인코더 기본(Main)
# 인코더(H.264 MFT)에 넘기는 설정 — 출력 형식 속성으로 넣으면 인코더가 읽는다(이 PC 에서 확인).
_CODECAPI = {
    "rate_control": "1c0608e9-370c-4710-8a58-cb6181c42423",     # CODECAPI_AVEncCommonRateControlMode (3 = 품질 기준)
    "quality": "fcbf57a3-7ea5-4b0c-9644-69b40c39c391",          # CODECAPI_AVEncCommonQuality
    "gop": "95f31b26-95a4-41aa-9303-246a7fc6eef1",              # CODECAPI_AVEncMPVGOPSize
    "cabac": "ee6cad62-d305-4248-a50e-e1b255f7caf8",            # CODECAPI_AVEncH264CABACEnable
}


def encoder_props(quality: int, fps: int) -> str:
    """encode.ps1 · transcode.ps1 의 -Props 값."""
    items = [(_CODECAPI["gop"], max(1, int(fps * GOP_SECONDS))), (_CODECAPI["cabac"], 1)]
    if quality and quality > 0:
        items += [(_CODECAPI["rate_control"], 3), (_CODECAPI["quality"], min(100, int(quality)))]
    return ";".join(f"{g}={v}" for g, v in items)
TMP = BUILD / "tmp"

# BT.709 제한 범위: BGR(0..255) → Y(16..235) · Cb · Cr(16..240)
_KR, _KB = 0.2126, 0.0722
_KG = 1.0 - _KR - _KB
_M709 = np.array([
    [_KB * 219 / 255, _KG * 219 / 255, _KR * 219 / 255, 16.0],
    [0.5 * 224 / 255, -_KG / (1 - _KB) * 0.5 * 224 / 255, -_KR / (1 - _KB) * 0.5 * 224 / 255, 128.0],
    [-_KB / (1 - _KR) * 0.5 * 224 / 255, -_KG / (1 - _KR) * 0.5 * 224 / 255, 0.5 * 224 / 255, 128.0],
], np.float32)


class EncodeError(RuntimeError):
    pass


def bgr_to_nv12(bgr: np.ndarray) -> np.ndarray:
    """BGR(h×w×3) → NV12(h*1.5 × w). 색은 2×2 평균으로 줄인다."""
    h, w = bgr.shape[:2]
    ycc = cv2.transform(bgr, _M709)
    out = np.empty((h * 3 // 2, w), np.uint8)
    out[:h] = ycc[:, :, 0]
    out[h:] = cv2.resize(ycc[:, :, 1:], (w // 2, h // 2), interpolation=cv2.INTER_AREA).reshape(h // 2, w)
    return out


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = float(np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2))
    return 99.0 if mse <= 1e-9 else float(10 * np.log10(255.0 * 255.0 / mse))


def _ps(script: Path, *args: str) -> list[str]:
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), *args]


class H264Writer:
    """프레임(BGR, 1920×1080)을 차례로 받아 H.264 mp4 로 쓴다. 같은 배열 객체를 다시 주면(정지 화면) 색 변환을 건너뛴다."""

    def __init__(self, out_path, bitrate: int = DEFAULT_BITRATE, fps: int = FPS, size: tuple[int, int] = (W, H),
                 encoder: str = "auto", hardware: bool = False, say=log, quality: int | None = None,
                 h264_profile: int | None = None, props: str | None = None):
        self.out = Path(out_path)
        self.bitrate, self.fps, self.size = int(bitrate), int(fps), size
        self.hardware = hardware
        self.quality = DEFAULT_QUALITY if quality is None else int(quality)
        self.h264_profile = H264_PROFILE if h264_profile is None else h264_profile
        self.props = encoder_props(self.quality, self.fps) if props is None else props
        self.say = say
        self.n = 0
        self.t0 = time.perf_counter()
        self.mode = None
        self._last = None
        self._last_nv = None
        self._pipe = None
        self._proc = None
        self._vw = None
        self.note = ""
        TMP.mkdir(parents=True, exist_ok=True)
        stamp = f"{os.getpid()}_{int(time.time() * 1000) % 10_000_000}"
        self._tmp_out = TMP / f"enc_{stamp}.mp4"          # ASCII 임시 이름(출력 경로에 한글이 있어도 되게)
        self._tmp_mid = TMP / f"mid_{stamp}.mp4"
        self._pipe_name = f"dv_enc_{stamp}"
        if encoder in ("auto", "direct"):
            try:
                self._start_direct()
                self.mode = "direct"
            except EncodeError as e:
                if encoder == "direct":
                    raise
                self.say(f"직접 인코딩을 시작하지 못해 중간 파일 방식으로 합니다 — {e}")
        if self.mode is None:
            self._vw = cv2.VideoWriter(str(self._tmp_mid), cv2.CAP_FFMPEG, cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
            if not self._vw.isOpened():
                raise EncodeError("중간 파일(mp4v)을 열 수 없습니다")
            self.mode = "intermediate"

    # ---- direct
    def _start_direct(self) -> None:
        args = ["-Out", str(self._tmp_out), "-Pipe", self._pipe_name, "-Bitrate", str(self.bitrate), "-Fps", str(self.fps),
                "-Width", str(self.size[0]), "-Height", str(self.size[1])]
        if not self.hardware:
            args.append("-NoHardware")
        if self.h264_profile:
            args += ["-H264Profile", str(self.h264_profile)]
        if self.props:
            args += ["-Props", self.props]
        self._proc = subprocess.Popen(_ps(ENCODE_PS1, *args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
        line = self._proc.stdout.readline().strip()
        if line != "READY":
            rest = ""
            try:
                rest = self._proc.stdout.read()[:600]
            except Exception:  # noqa: BLE001
                pass
            self._proc.wait()
            self._proc = None
            raise EncodeError(f"encode.ps1: {line} {rest}".strip())
        for _ in range(200):
            try:
                self._pipe = open(rf"\\.\pipe\{self._pipe_name}", "wb", buffering=0)
                return
            except OSError:
                time.sleep(0.05)
        self._proc.kill()
        self._proc = None
        raise EncodeError("인코더 파이프에 붙지 못했습니다")

    def write(self, frame: np.ndarray) -> None:
        if frame.shape[1] != self.size[0] or frame.shape[0] != self.size[1]:
            raise ValueError(f"프레임 크기가 다릅니다: {frame.shape[1]}x{frame.shape[0]} (기대 {self.size[0]}x{self.size[1]})")
        if self.mode == "direct":
            if frame is not self._last:
                self._last, self._last_nv = frame, bgr_to_nv12(frame).tobytes()
            try:
                self._pipe.write(self._last_nv)
            except OSError as e:
                tail = ""
                try:
                    tail = self._proc.stdout.read()[:400]
                except Exception:  # noqa: BLE001
                    pass
                self.abort()
                raise EncodeError(f"인코더가 중간에 끊겼습니다({e}) {tail}".strip()) from None
        else:
            self._vw.write(frame)
        self.n += 1

    def abort(self) -> None:
        for f in (self._pipe,):
            try:
                if f:
                    f.close()
            except OSError:
                pass
        if self._proc and self._proc.poll() is None:
            self._proc.kill()
        if self._vw is not None:
            self._vw.release()
        for p in (self._tmp_out, self._tmp_mid):
            try:
                p.unlink()
            except OSError:
                pass

    def close(self) -> dict:
        """마무리하고 출력 파일로 옮긴다 → {mode, frames, seconds, note}."""
        if self.mode == "direct":
            self._pipe.close()
            res = (self._proc.stdout.read() or "").strip().splitlines()
            self._proc.wait()
            last = res[-1] if res else ""
            if not last.startswith("OK") or not self._tmp_out.exists():
                self.abort()
                raise EncodeError(f"encode.ps1 실패: {' / '.join(res[-3:])}")
            self.note = last
        else:
            self._vw.release()
            self._vw = None
            ok = False
            for extra in ([], ["-NoHardware"]):          # 하드웨어 가속으로 해 보고, 안 되면 소프트웨어로
                r = subprocess.run(_ps(TRANSCODE_PS1, "-In", str(self._tmp_mid), "-Out", str(self._tmp_out), "-Bitrate", str(self.bitrate),
                                       "-Fps", str(self.fps), "-Width", str(self.size[0]), "-Height", str(self.size[1]),
                                       *(["-Props", self.props] if self.props else []), *extra),
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
                last = ((r.stdout or "").strip().splitlines() or [""])[-1]
                if last.startswith("OK") and self._tmp_out.exists() and self._tmp_out.stat().st_size > 1000:
                    ok, self.note = True, last + (" (소프트웨어 인코더)" if extra else "")
                    break
                self.say(f"transcode.ps1 {'(-NoHardware) ' if extra else ''}실패: {last or (r.stderr or '').strip()[:200]}")
            try:
                self._tmp_mid.unlink()
            except OSError:
                pass
            if not ok:
                self.abort()
                raise EncodeError("중간 파일을 H.264 로 바꾸지 못했습니다")
        self.out.parent.mkdir(parents=True, exist_ok=True)
        if self.out.exists():
            self.out.unlink()
        shutil.move(str(self._tmp_out), str(self.out))
        return {"mode": self.mode, "frames": self.n, "seconds": round(time.perf_counter() - self.t0, 1), "note": self.note,
                "quality": self.quality, "nominal_bitrate": self.bitrate}


def probe(path, count: bool = False) -> dict:
    """mp4 를 다시 열어 코덱·해상도·fps·길이를 읽는다(경로에 한글이 있으면 ASCII 임시 이름으로 복사해 연다)."""
    path = Path(path)
    src, tmp = path, None
    if not str(path).isascii():
        TMP.mkdir(parents=True, exist_ok=True)
        tmp = TMP / f"probe_{os.getpid()}_{int(time.time() * 1000) % 1_000_000}{path.suffix}"
        shutil.copyfile(path, tmp)
        src = tmp
    try:
        cap = cv2.VideoCapture(str(src))
        if not cap.isOpened():
            raise OSError(f"영상을 열 수 없습니다: {path}")
        fourcc = int(cap.get(cv2.CAP_PROP_FOURCC))
        info = {"codec": "".join(chr((fourcc >> (8 * k)) & 0xFF) for k in range(4)).strip("\0 "),
                "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                "fps": round(cap.get(cv2.CAP_PROP_FPS), 3), "frames": int(cap.get(cv2.CAP_PROP_FRAME_COUNT))}
        if count:
            n = 0
            while cap.grab():
                n += 1
            info["frames"] = n
        cap.release()
    finally:
        if tmp:
            try:
                tmp.unlink()
            except OSError:
                pass
    info["duration"] = round(info["frames"] / info["fps"], 3) if info["fps"] else 0.0
    info["bytes"] = path.stat().st_size
    info["mbps"] = round(info["bytes"] * 8 / info["duration"] / 1e6, 3) if info["duration"] else 0.0
    return info


def read_frames(path, indices) -> dict[int, np.ndarray]:
    """영상의 몇 번째 프레임들(0부터)을 차례로 풀어 돌려준다(정확한 프레임을 얻으려고 처음부터 순서대로 읽는다)."""
    path = Path(path)
    src, tmp = path, None
    if not str(path).isascii():
        TMP.mkdir(parents=True, exist_ok=True)
        tmp = TMP / f"read_{os.getpid()}_{int(time.time() * 1000) % 1_000_000}{path.suffix}"
        shutil.copyfile(path, tmp)
        src = tmp
    want = sorted(set(int(i) for i in indices))
    out: dict[int, np.ndarray] = {}
    try:
        cap = cv2.VideoCapture(str(src))
        k = 0
        for target in want:
            while k < target:
                if not cap.grab():
                    break
                k += 1
            ok, fr = cap.read()
            k += 1
            if not ok:
                break
            out[target] = fr
        cap.release()
    finally:
        if tmp:
            try:
                tmp.unlink()
            except OSError:
                pass
    return out
