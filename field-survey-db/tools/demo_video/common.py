# -*- coding: utf-8 -*-
"""시연 영상 도구 공통 — 경로·규격 상수, 로그, 프로세스 확인, 잠금 파일(녹화 자리·포트).

산출물은 모두 build/demo_video 아래(ASCII 경로)에만 만든다. 실제 data/·dist/·설정 파일은 건드리지 않는다.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import socket
import sys
import time
from ctypes import wintypes
from pathlib import Path

PKG = Path(__file__).resolve().parent
ROOT = PKG.parents[1]                       # field-survey-db
BUILD = ROOT / "build" / "demo_video"
TAKES = BUILD / "takes"                     # 장면별 녹화 결과(프레임 + take.json)
STATE = BUILD / "state"                     # 장면 사이에 이어받는 도우미 data 폴더
LOCKS = BUILD / "locks"                     # 녹화 자리·포트 잠금 파일
PREVIEW = BUILD / "preview"                 # 장면별 미리 보기 mp4·모아 보기 PNG
WORK = BUILD / "work"                       # 도우미 임시 작업 폴더(장면마다)
OUT = BUILD / "out"                         # 합성 결과
EXAMPLES = ROOT / "examples"                # 가상의 야생조류 조사표(이 자료만 쓴다)
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"

FORMS_ORIGIN = "http://127.0.0.1:8787"      # 양식 서버(wrangler dev) — 로컬 주소만 허용
SEED_TEMPLATE_NAME = "야생조류 현장 조사표"

W, H, FPS = 1920, 1080, 30                  # 영상 규격
SCREEN_H = 960                              # 위 1920×960 = 화면 영역
BAND_H = H - SCREEN_H                       # 아래 120 = 자막 띠
PC_VIEW, PC_SCALE = (1280, 640), 1.5        # → 1920×960 프레임
PHONE_VIEW, PHONE_SCALE = (390, 844), 2     # → 780×1688 프레임
HELPER_PORTS = range(8851, 8900)
MAX_RECORDERS = 2                           # 같은 PC 에서 동시에 녹화하는 장면 수

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,63}$")


def log(*a) -> None:
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def utf8_console() -> None:
    """콘솔이 cp949 여도 한글·기호를 찍다 죽지 않게."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def check_id(name: str, what: str = "이름") -> str:
    """장면 id·상태 이름은 ASCII(영문·숫자·_·-)만 — OpenCV 가 한글 경로를 못 읽는다."""
    if not _ID.match(name or ""):
        raise ValueError(f"{what} '{name}' — 영문·숫자·_·- 만 쓸 수 있습니다(경로에 한글 금지).")
    return name


def is_local_origin(url: str) -> bool:
    return re.match(r"^http://(127\.0\.0\.1|localhost)(:\d{1,5})?(/|$)", url or "") is not None


def require_local(url: str, what: str = "주소") -> str:
    if not is_local_origin(url):
        raise RuntimeError(f"{what} '{url}' 는 로컬 주소가 아닙니다 — 이 도구는 127.0.0.1/localhost 로만 요청을 보냅니다.")
    return url


# ---------------------------------------------------------------- 프로세스(이 PC, Windows)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CreateMutexW.restype = wintypes.HANDLE
_k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.ReleaseMutex.argtypes = [wintypes.HANDLE]
_QUERY_LIMITED = 0x1000
_STILL_ACTIVE = 259


def proc_start(pid: int) -> int | None:
    """살아 있는 프로세스면 만들어진 시각(FILETIME 정수), 아니면 None. PID 재사용을 가려내려고 시각까지 본다."""
    h = _k32.OpenProcess(_QUERY_LIMITED, False, int(pid))
    if not h:
        return None
    try:
        code = wintypes.DWORD()
        if not _k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
            return None
        c, e, k, u = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            return 0
        return (c.dwHighDateTime << 32) | c.dwLowDateTime
    finally:
        _k32.CloseHandle(h)


class _Mutex:
    """잠금 파일을 살피고 고치는 짧은 구간을 한 번에 한 프로세스만(이름 있는 Windows 뮤텍스 — 주인이 죽으면 저절로 풀린다)."""

    def __init__(self, name: str = "Local\\autodata_demo_video_locks"):
        self.h = _k32.CreateMutexW(None, False, name)

    def __enter__(self):
        if self.h:
            _k32.WaitForSingleObject(self.h, 30000)
        return self

    def __exit__(self, *exc):
        if self.h:
            _k32.ReleaseMutex(self.h)
        return False


_MUTEX = _Mutex()
_HELD: set[Path] = set()


def _lock_alive(path: Path) -> bool:
    """잠금 파일의 주인이 살아 있는가 — 죽었거나(또는 같은 PID 의 다른 프로세스거나) 읽을 수 없으면 False."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return proc_start(int(d["pid"])) == int(d["start"])
    except (OSError, ValueError, KeyError, TypeError):
        try:                                   # 막 만드는 중일 수 있다 — 5초 안 된 파일은 살아 있다고 본다
            return time.time() - path.stat().st_mtime < 5
        except OSError:
            return False


def _lock_take(path: Path, note: str = "") -> bool:
    """뮤텍스 안에서 부른다. 비어 있거나 주인이 죽은 잠금이면 내 것으로 만든다."""
    if path.exists():
        if _lock_alive(path):
            return False
        try:
            path.unlink()                      # 죽은 프로세스의 잠금 회수
        except OSError:
            return False
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except OSError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "start": proc_start(os.getpid()), "note": note,
                   "at": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
    _HELD.add(path)
    return True


def lock_release(path: Path | None) -> None:
    if not path:
        return
    with _MUTEX:
        try:
            d = json.loads(Path(path).read_text(encoding="utf-8"))
            if int(d.get("pid", -1)) == os.getpid():
                Path(path).unlink()
        except (OSError, ValueError):
            pass
    _HELD.discard(Path(path))


def release_all_locks() -> None:
    for p in list(_HELD):
        lock_release(p)


def _sweep_stale() -> None:
    """뮤텍스 안에서 부른다. 주인이 죽은 잠금 파일(강제 종료 등으로 남은 것)을 치운다."""
    try:
        for p in LOCKS.glob("*.lock"):
            if not _lock_alive(p):
                try:
                    p.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def acquire_slot(note: str, wait: float = 3600.0, say=log) -> Path:
    """녹화 자리(동시에 MAX_RECORDERS 개) — 없으면 빌 때까지 기다린다."""
    LOCKS.mkdir(parents=True, exist_ok=True)
    t0, told = time.time(), False
    while True:
        with _MUTEX:
            _sweep_stale()
            for i in range(1, MAX_RECORDERS + 1):
                p = LOCKS / f"slot_{i}.lock"
                if _lock_take(p, note):
                    return p
        if time.time() - t0 > wait:
            raise TimeoutError(f"녹화 자리가 {wait:.0f}초 동안 비지 않았습니다({LOCKS}).")
        if not told:
            say(f"녹화 자리 {MAX_RECORDERS}개가 모두 쓰이는 중 — 빌 때까지 기다립니다…")
            told = True
        time.sleep(2.0)


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        if s.connect_ex(("127.0.0.1", port)) == 0:
            return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def acquire_port(note: str, skip: set[int] | None = None) -> tuple[int, Path]:
    """도우미 포트 — 지정 범위에서 아무도 안 쓰고 잠금도 없는 첫 포트(잠금 파일로 다른 녹화와 겹치지 않게)."""
    LOCKS.mkdir(parents=True, exist_ok=True)
    with _MUTEX:
        for port in HELPER_PORTS:
            if skip and port in skip:
                continue
            p = LOCKS / f"port_{port}.lock"
            if p.exists() and _lock_alive(p):
                continue
            if not port_is_free(port):
                continue
            if _lock_take(p, note):
                return port, p
    raise RuntimeError(f"빈 도우미 포트가 없습니다({HELPER_PORTS.start}–{HELPER_PORTS.stop - 1}).")


# ---------------------------------------------------------------- 그림 파일(경로에 한글이 있어도)
def imread(path) -> "object":
    import cv2
    import numpy as np
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise OSError(f"그림을 읽지 못했습니다: {path}")
    return img


def imwrite(path, img, params=None) -> None:
    import cv2
    ext = Path(path).suffix.lower() or ".png"
    ok, buf = cv2.imencode(ext, img, params or [])
    if not ok:
        raise OSError(f"그림을 쓰지 못했습니다: {path}")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    buf.tofile(str(path))


def read_len(text: str | None) -> int:
    """자막 글자 수(공백·줄바꿈 제외) — 읽는 시간 계산에 쓴다."""
    return len(re.sub(r"\s+", "", text or ""))


def read_time(text: str | None) -> float:
    """자막을 읽는 데 필요한 시간(초) = max(2.5, 글자 수 ÷ 7)."""
    return max(2.5, read_len(text) / 7.0) if text else 0.0


# ---------------------------------------------------------------- 커서 경로(녹화와 합성이 같은 식을 쓴다)
def ease(u: float) -> float:
    """가속·감속(최소 저크) — 0..1 → 0..1."""
    u = 0.0 if u < 0 else 1.0 if u > 1 else u
    return u * u * u * (10 + u * (-15 + 6 * u))


def bezier(a, c, b, s: float) -> tuple[float, float]:
    """2차 베지에 — a 에서 b 로, c 는 휘는 정도를 정하는 조절점."""
    k0, k1, k2 = (1 - s) * (1 - s), 2 * (1 - s) * s, s * s
    return k0 * a[0] + k1 * c[0] + k2 * b[0], k0 * a[1] + k1 * c[1] + k2 * b[1]


def move_point(mv: dict, t: float) -> tuple[float, float]:
    """이동 하나(mv = {t0, t1, a, b, c})에서 시각 t 의 커서 위치."""
    if t >= mv["t1"] or mv["t1"] <= mv["t0"]:
        return tuple(mv["b"])
    if t <= mv["t0"]:
        return tuple(mv["a"])
    return bezier(mv["a"], mv["c"], mv["b"], ease((t - mv["t0"]) / (mv["t1"] - mv["t0"])))


# ---------------------------------------------------------------- 한글 조합 단계(입력기로 치는 것처럼 보이게)
_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_V_FIRST = {9: 8, 10: 8, 11: 8, 14: 13, 15: 13, 16: 13, 19: 18}                 # ㅘ→ㅗ, ㅝ→ㅜ, ㅢ→ㅡ …
_T_FIRST = {3: 1, 5: 4, 6: 4, 9: 8, 10: 8, 11: 8, 12: 8, 13: 8, 14: 8, 15: 8, 18: 17}   # ㄳ→ㄱ, ㄵ→ㄴ, ㄺ→ㄹ, ㅄ→ㅂ …


def is_hangul(ch: str) -> bool:
    return len(ch) == 1 and 0xAC00 <= ord(ch) <= 0xD7A3


def hangul_stages(ch: str) -> list[str]:
    """'강' → ['ㄱ', '가', '강'] — 두벌식으로 칠 때 조합 창에 보이는 순서."""
    code = ord(ch) - 0xAC00
    lead, vowel, tail = code // 588, (code % 588) // 28, code % 28

    def syl(v: int, t: int) -> str:
        return chr(0xAC00 + lead * 588 + v * 28 + t)

    out = [_CHO[lead]]
    if vowel in _V_FIRST:
        out.append(syl(_V_FIRST[vowel], 0))
    out.append(syl(vowel, 0))
    if tail:
        if tail in _T_FIRST:
            out.append(syl(vowel, _T_FIRST[tail]))
        out.append(syl(vowel, tail))
    return out


# ---------------------------------------------------------------- 자식 프로세스 묶음(이 프로세스가 죽으면 함께 끝나게)
class ChildJob:
    """Windows 작업 개체 — 이 프로세스가 끝나면(강제로 죽어도) 묶인 자식 프로세스를 운영체제가 정리한다."""

    def __init__(self):
        self.h = None
        try:
            _k32.CreateJobObjectW.restype = wintypes.HANDLE
            _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

            class _Basic(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

            class _Io(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rt", "wt", "ot")]

            class _Ext(ctypes.Structure):
                _fields_ = [("Basic", _Basic), ("Io", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]

            h = _k32.CreateJobObjectW(None, None)
            info = _Ext()
            info.Basic.LimitFlags = 0x2000                       # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if h and _k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):
                self.h = h
        except Exception:  # noqa: BLE001
            self.h = None

    def add(self, proc) -> None:
        if self.h:
            try:
                _k32.AssignProcessToJobObject(self.h, int(proc._handle))
            except Exception:  # noqa: BLE001
                pass
