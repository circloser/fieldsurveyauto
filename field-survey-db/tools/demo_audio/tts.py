# -*- coding: utf-8 -*-
"""내레이션 합성과 캐시 — Azure 음성(신경망 TTS, REST).

    from tools.demo_audio import Narrator
    nar = Narrator()                                   # ko-KR-YuJinNeural, 기본 속도
    c = nar.clip("QR 코드를 휴대전화로 찍으면 입력 화면이 열립니다.")
    c.path, c.duration, c.spoken                       # 48kHz 16bit mono WAV · 초 · 실제로 읽힌 문장
    nar.duration("자막", say="읽기용 문장")             # 자막을 띄워 둘 시간 정하기(캐시에 없으면 합성해서 잰다)
    nar.verify(c)                                      # 받아쓰기(STT)로 되읽어 비교 — 잘못 읽은 낱말 찾기

보안: 키는 환경변수 AZURE_SPEECH_KEY / AZURE_SPEECH_REGION 에서만 읽고, 화면·로그·파일·예외 어디에도 남기지 않는다.
Azure 로 보내는 것은 읽을 문장(TTS)과 그 합성 음성(STT 확인)뿐이다. 다른 주소로는 아무것도 보내지 않는다
(지역 이름은 영문·숫자만 받고, 다른 주소로 넘기는 응답(redirect)은 따라가지 않는다).
"""
from __future__ import annotations

import difflib
import hashlib
import http.client
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .common import (PKG, SR, TTS_CACHE, active_rms, dbfs, envelope, fade_edges, parse_wav, peak, read_wav, resample,
                     rms, wav_bytes, write_wav)

VOICE = "ko-KR-YuJinNeural"                 # 사용자가 샘플을 듣고 고른 목소리
LEAD, TAIL = 0.04, 0.12                     # 클립에 남기는 앞·뒤 무음(초)
TARGET_DB, PEAK_DB = -20.0, -1.0            # 말소리 RMS · 피크 상한(dBFS)
TRIM_DB = 50.0                              # 가장 큰 소리보다 이만큼 작은 데까지를 말소리로 본다
CPS = 5.5                                   # 기본 속도에서 초당 글자 수(공백 제외) — estimate() 용
PRONOUNCE = PKG / "pronounce.json"
_PROC = f"lead{LEAD}/tail{TAIL}/rms{TARGET_DB}/peak{PEAK_DB}/trim{TRIM_DB}/v1"     # 다듬기 기준(바뀌면 원음에서 다시 다듬는다)
_UA = "demo-video-narration"


class SpeechError(RuntimeError):
    """Azure 음성 요청 실패. 메시지에 키·요청 머리글은 들어가지 않는다."""


# ---------------------------------------------------------------- Azure 요청(키는 여기서만 다룬다)
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):      # 키가 다른 주소로 따라가지 않게
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)
_RETRY_HTTP = {408, 429, 500, 502, 503, 504}
_WAITS = (2.0, 5.0, 10.0)                   # 재시도 3번의 간격(초)


def escape(s: str) -> str:
    """XML 글자 이스케이프(&, <, >)."""
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _credentials() -> tuple[str, str]:
    key = os.environ.get("AZURE_SPEECH_KEY", "").strip()
    region = os.environ.get("AZURE_SPEECH_REGION", "").strip().lower()
    if not key or not region:
        raise SpeechError("환경변수 AZURE_SPEECH_KEY / AZURE_SPEECH_REGION 이 없습니다 — 캐시에 없는 문장은 합성할 수 없습니다.")
    if not re.fullmatch(r"[a-z0-9]{3,40}", region):
        raise SpeechError("AZURE_SPEECH_REGION 이 지역 이름 꼴(영문 소문자·숫자, 예: koreacentral)이 아닙니다.")
    if not re.fullmatch(r"[\x21-\x7e]{8,200}", key):
        raise SpeechError("AZURE_SPEECH_KEY 에 쓸 수 없는 글자(공백·줄바꿈·한글 등)가 있습니다.")
    return key, region


def have_credentials() -> bool:
    try:
        _credentials()
        return True
    except SpeechError:
        return False


def _scrub(text: str, key: str) -> str:
    if key:
        text = text.replace(key, "***")
    return re.sub(r"\s+", " ", text).strip()[:300]


def _post(service: str, path_qs: str, body: bytes, headers: dict, what: str, timeout: float = 60.0) -> bytes:
    """https://{지역}.{tts|stt}.speech.microsoft.com 으로 POST. 네트워크 오류·429·5xx 는 간격을 두고 3번까지 다시 한다."""
    key, region = _credentials()
    url = f"https://{region}.{service}.speech.microsoft.com{path_qs}"
    last, code = "", None
    for attempt in range(len(_WAITS) + 1):
        wait = _WAITS[min(attempt, len(_WAITS) - 1)]
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={**headers, "Ocp-Apim-Subscription-Key": key, "User-Agent": _UA})
        try:
            with _OPENER.open(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                detail = e.read(600).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                detail = ""
            last = "HTTP " + _scrub(f"{code} {e.reason} {detail}", key)
            if code not in _RETRY_HTTP:
                break
            if code == 429:                                   # 요청 한도 — 더 길게 쉰다(서버가 알려 주면 그만큼)
                wait *= 3
            after = (e.headers.get("Retry-After") or "") if e.headers else ""
            if after.isdigit():
                wait = min(60.0, max(wait, float(after)))
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:      # 시간 초과·연결 끊김 포함
            code = None
            reason = getattr(e, "reason", e)
            last = _scrub(f"네트워크 오류 {type(reason).__name__}: {reason}", key)
        except Exception as e:  # noqa: BLE001  — 뜻밖의 오류는 종류만 남긴다(메시지에 요청 값이 섞일 수 있다)
            code, last = None, f"{type(e).__name__}"
            break
        if attempt < len(_WAITS):
            time.sleep(wait)
    hint = {400: " (문장·목소리 이름·속도 값을 확인하세요)", 401: " (키 또는 지역이 맞지 않습니다)",
            403: " (키 또는 지역이 맞지 않습니다)", 429: " (요청이 몰렸습니다 — 잠시 뒤 다시 하세요)"}.get(code, "")
    raise SpeechError(f"{what} 실패 — {last}{hint}")


def _ssml(voice: str, text: str, rate: str | None) -> str:
    inner = escape(text)
    if rate:
        inner = f"<prosody rate='{rate}'>{inner}</prosody>"
    return ("<speak version='1.0' xml:lang='ko-KR' xmlns='http://www.w3.org/2001/10/synthesis'>"
            f"<voice name='{voice}'>{inner}</voice></speak>")


def _norm_rate(rate) -> str | None:
    """속도: None(기본) · '+8%' · '-5%' · 1.08(배) → SSML prosody rate 값."""
    if rate is None or rate == "":
        return None
    if isinstance(rate, str) and re.fullmatch(r"\d(\.\d+)?", rate.strip()):      # 명령줄에서 온 배수("1.08")
        rate = float(rate)
    if isinstance(rate, (int, float)):
        pct = round((float(rate) - 1.0) * 100)
        return None if pct == 0 else f"{pct:+d}%"
    s = str(rate).strip()
    if re.fullmatch(r"[+-]?\d{1,3}(\.\d+)?%", s):
        if float(s[:-1]) == 0:
            return None
        return s if s[0] in "+-" else "+" + s
    if s in ("x-slow", "slow", "medium", "fast", "x-fast"):
        return None if s == "medium" else s
    raise ValueError(f"속도 값 '{rate}' — '+8%' 같은 퍼센트나 1.08 같은 배수로 주세요.")


# ---------------------------------------------------------------- 자막 → 읽기용 문장
_BRACKETS = "[]〔〕【】「」『』〈〉《》<>＜＞"
_QUOTES = "\"'“”‘’`´＂＇"
_ARROW = re.compile(r"\s*(?:→|⇒|➜|➔|➡|⟶|▶|▸|->|=>)\s*")
_MIDDOT = re.compile(r"\s*[·ㆍ‧・•]\s*")
_NATIVE_ONES = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"]
_NATIVE_TENS = {1: "열", 2: "스물", 3: "서른", 4: "마흔", 5: "쉰", 6: "예순", 7: "일흔", 8: "여든", 9: "아흔"}
_COUNTER_STOP = {"개": "월국소년", "장": "소", "건": "물", "명": "령"}        # 3개월·3개국… 은 한자어로 읽는다 — 바꾸지 않는다


def native_number(n: int) -> str | None:
    """1~99 를 단위 앞 고유어 꼴로(한·두·세·네·…·열한·스무·스물한). 그 밖은 None."""
    if not 1 <= n <= 99:
        return None
    tens, ones = divmod(n, 10)
    if ones == 0:
        return "스무" if n == 20 else _NATIVE_TENS[tens]
    return (_NATIVE_TENS[tens] if tens else "") + _NATIVE_ONES[ones]


def load_pronounce(path=None) -> dict:
    """발음 사전(pronounce.json): {"words": {"QR": "큐알", …}, "native_counters": ["장", "건", …]}."""
    p = Path(path) if path else PRONOUNCE
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        d = {}
    words = {str(k): str(v) for k, v in (d.get("words") or {}).items() if k and not str(k).startswith("_")}
    return {"words": words, "native_counters": [str(c) for c in (d.get("native_counters") or []) if c]}


def _word_pattern(word: str, to: str) -> re.Pattern:
    """사전 낱말 찾기 — 영문·숫자로 된 낱말은 더 긴 영문 낱말의 일부일 때는 건드리지 않는다(대소문자 무시).
    바꿀 말이 여러 낱말이면(hwpx → '한글 파일') 바로 뒤에 같은 끝 낱말이 또 오는 것도 함께 삼킨다('hwpx 파일' → '한글 파일')."""
    pat = re.escape(word)
    if re.fullmatch(r"[A-Za-z0-9]+", word):
        pat = r"(?<![A-Za-z0-9])" + pat + r"(?![A-Za-z0-9])"
    last = to.split()[-1] if " " in to.strip() else ""
    if last:
        pat += r"(?:\s*" + re.escape(last) + r")?"
    return re.compile(pat, re.IGNORECASE)


def to_spoken(text: str, pronounce: dict | None = None) -> str:
    """자막 → 읽기용 문장.

    줄바꿈→공백, 대괄호·꺾쇠·따옴표 제거, 화살표(→)·가운뎃점(·)→쉼표, 발음 사전, '숫자+단위'의 고유어 읽기
    (사전의 native_counters 에 있는 단위만: 3장→세 장). 그 밖의 숫자·기호 읽기는 say 로 직접 준다.
    """
    pronounce = pronounce if pronounce is not None else load_pronounce()
    s = unicodedata.normalize("NFC", text or "")
    s = re.sub(r"\s+", " ", s)
    s = _ARROW.sub(", ", s)                                   # 화살표 먼저('->' 의 '>' 가 꺾쇠로 지워지기 전에)
    s = s.translate({ord(c): None for c in _BRACKETS + _QUOTES})
    s = _MIDDOT.sub(", ", s)
    for word in sorted(pronounce["words"], key=len, reverse=True):
        to = pronounce["words"][word]
        s = _word_pattern(word, to).sub(lambda m, to=to: to, s)
    counters = sorted(pronounce["native_counters"], key=len, reverse=True)
    if counters:
        pat = re.compile(r"(?<![\d.,~\-–/제])(\d{1,2}) ?(" + "|".join(map(re.escape, counters)) + r")(?![0-9])")

        def repl(m: re.Match) -> str:
            n, unit = int(m.group(1)), m.group(2)
            nxt = m.string[m.end():m.end() + 1]
            word = native_number(n)
            if word is None or (nxt and nxt in _COUNTER_STOP.get(unit, "")):
                return m.group(0)
            if unit == "번째" and n == 1:
                word = "첫"
            return f"{word} {unit}"
        s = pat.sub(repl, s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+([,.!?])", r"\1", s)
    s = re.sub(r",(?:\s*,)+", ",", s)
    return s.strip(" ,")


# ---------------------------------------------------------------- 음질 다듬기
def _limit(y: np.ndarray, sr: int, ceil: float) -> np.ndarray:
    """피크만 살짝 누른다(2ms 앞을 내다보는 리미터) — 전체 음량은 그대로 둔다."""
    from numpy.lib.stride_tricks import sliding_window_view
    need = np.minimum(1.0, ceil / np.maximum(np.abs(y.astype(np.float64)), 1e-9))
    w = max(3, int(sr * 0.002) | 1)
    pad = w // 2
    g = sliding_window_view(np.pad(need, pad, mode="edge"), w).min(axis=1)        # 미리 내리고 늦게 올린다
    g = np.convolve(np.pad(g, pad, mode="edge"), np.ones(w) / w, mode="valid")    # 부드럽게
    return (y * np.minimum(g, need)).astype(np.float32)


def speech_bounds(x: np.ndarray, sr: int) -> tuple[int, int]:
    """말소리가 시작하는 표본과 끝나는 표본(끝은 포함하지 않음)."""
    env = envelope(x, sr)
    top = float(env.max()) if len(env) else 0.0
    if top < 10 ** (-60 / 20):
        raise SpeechError("합성 결과가 무음입니다.")
    thr = max(top * 10 ** (-TRIM_DB / 20), 10 ** (-75 / 20))
    on = np.flatnonzero(env > thr)
    return int(on[0]), int(on[-1]) + 1


def polish(x: np.ndarray, sr: int) -> tuple[np.ndarray, dict]:
    """Azure 가 준 원음 → 클립: 앞뒤 무음 자르기(앞 LEAD·뒤 TAIL 만 남김), 음량 맞추기(말소리 RMS TARGET_DB, 피크 PEAK_DB 이하)."""
    if sr != SR:
        x = resample(x, sr, SR)
    a, b = speech_bounds(x, SR)
    lead, tail = int(round(LEAD * SR)), int(round(TAIL * SR))
    head, rest = x[max(0, a - lead):a], x[b:b + tail]
    y = np.concatenate([np.zeros(lead - len(head), np.float32), head, x[a:b], rest,
                        np.zeros(tail - len(rest), np.float32)]).astype(np.float32)
    y = fade_edges(y, SR, 0.005, 0.010)
    target, ceil = 10 ** (TARGET_DB / 20), 10 ** (PEAK_DB / 20)
    gain, limited = 1.0, False
    for _ in range(4):                     # 음량 맞추기 → 넘는 피크만 누르기. 눌러서 음량이 줄었으면 한 번 더 맞춘다
        g = target / max(active_rms(y, SR), 1e-9)
        y, gain = y * g, gain * g
        if peak(y) <= ceil:
            break
        y, limited = _limit(y, SR, ceil), True
        if abs(dbfs(active_rms(y, SR)) - TARGET_DB) <= 0.3:
            break
    y = y.astype(np.float32)
    return y, {"raw_duration": round(len(x) / SR, 4), "cut_head": round(a / SR, 4), "cut_tail": round((len(x) - b) / SR, 4),
               "gain_db": round(dbfs(gain), 2), "limited": bool(limited), "rms_db": round(dbfs(active_rms(y, SR)), 2),
               "rms_all_db": round(dbfs(rms(y)), 2), "peak_db": round(dbfs(peak(y)), 2)}


# ---------------------------------------------------------------- 받아쓰기 비교
_LETTER = dict(zip("abcdefghijklmnopqrstuvwxyz",
                   "에이 비 시 디 이 에프 지 에이치 아이 제이 케이 엘 엠 엔 오 피 큐 알 에스 티 유 브이 더블유 엑스 와이 제트".split()))
_SINO = "영일이삼사오육칠팔구"


def sino_number(n: int) -> str:
    """정수를 한자어로(12 → 십이, 300 → 삼백, 12345 → 만이천삼백사십오)."""
    if n == 0:
        return "영"
    out = ""
    for unit, name in ((10 ** 8, "억"), (10 ** 4, "만"), (1, "")):
        q, n = divmod(n, unit)
        if not q:
            continue
        part = ""
        for d, dn in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
            k, q = divmod(q, d)
            if k:
                part += ("" if (k == 1 and dn) else _SINO[k]) + dn
        out += ("" if (name == "만" and part == "일") else part) + name
    return out


_SYMBOL = {"+": "플러스", "%": "퍼센트"}       # 목소리가 이렇게 읽는 기호(비교할 때만 쓴다)
_NUM = re.compile(r"\d+(?:\.\d+)?")


def _plain(s: str) -> str:
    """글자 그대로 견주기 — 소문자로, 한글·영문·숫자만."""
    return "".join(ch for ch in unicodedata.normalize("NFKC", s).lower() if ch.isalnum())


def _sound(s: str) -> str:
    """소리로 견주기(숫자 없는 토막) — 영문은 글자 이름으로, 기호는 읽는 말로 풀고 한글만 남긴다."""
    s = unicodedata.normalize("NFKC", s).lower()
    s = "".join(_SYMBOL.get(ch, ch) for ch in s)
    s = re.sub(r"[a-z]", lambda m: _LETTER[m.group(0)], s)
    return "".join(ch for ch in s if ch.isalnum())


def _number_readings(tok: str) -> list[str]:
    """숫자 토막을 읽는 길 — 한자어(먼저), 1~99 정수는 고유어(한·두·세…)도."""
    whole, _, frac = tok.partition(".")
    if len(whole) > 9 or (len(whole) > 1 and whole[0] == "0"):
        return ["".join("공" if c == "0" else _SINO[int(c)] for c in whole + frac)]
    out = [sino_number(int(whole)) + ("점" + "".join(_SINO[int(c)] for c in frac) if frac else "")]
    if not frac and native_number(int(whole)):
        out.append(native_number(int(whole)))
    return out


def _reading(s: str) -> str:
    """받아쓴 문장을 소리 꼴로 — 숫자는 한자어로 읽은 것으로 친다."""
    s = re.sub(r"(?<=\d),(?=\d{3})", "", unicodedata.normalize("NFKC", s))
    return _sound(_NUM.sub(lambda m: _number_readings(m.group(0))[0], s))


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _expected(spoken: str, got: str) -> tuple[str, list[dict]]:
    """읽으려던 문장의 소리 꼴. 숫자마다 한자어·고유어 가운데 받아쓴 소리(got)에 더 잘 맞는 읽기를 고른다
    → (소리 꼴, [{'written': '2', 'read': '두'}, …])."""
    s = re.sub(r"(?<=\d),(?=\d{3})", "", unicodedata.normalize("NFKC", spoken))
    parts, pos = [], 0
    for m in _NUM.finditer(s):
        parts.append([_sound(s[pos:m.start()])])
        parts.append(_number_readings(m.group(0)))
        pos = m.end()
    parts.append([_sound(s[pos:])])
    chosen = [alts[0] for alts in parts]
    for i, alts in enumerate(parts):
        if len(alts) > 1:
            chosen[i] = max(alts, key=lambda a: _ratio("".join(chosen[:i] + [a] + chosen[i + 1:]), got))
    numbers = [{"written": m.group(0), "read": chosen[2 * k + 1]} for k, m in enumerate(_NUM.finditer(s))]
    return "".join(chosen), numbers


def compare(spoken: str, heard: list[str]) -> dict:
    """읽으려던 문장과 받아쓴 문장(소리 나는 대로·표시 꼴 등 여러 꼴)을 견준다 → 가장 잘 맞는 꼴의 유사도와 다른 대목.

    소리로 견주는 것이 기본이다(숫자·영문을 읽는 말로 풀어서). 숫자가 없는 문장은 글자 그대로도 견줘 더 잘 맞는 쪽을 쓴다
    (받아쓰기가 'Windows' 처럼 영문 낱말로 적은 경우).
    """
    best = None
    for h in heard:
        if not h:
            continue
        got = _reading(h)
        want, numbers = _expected(spoken, got)
        cands = [(want, got, numbers)]
        if not _NUM.search(spoken):
            cands.append((_plain(spoken), _plain(h), []))
        for w, g, nums in cands:
            r = _ratio(w, g)
            if best is None or r > best[0]:
                best = (r, w, g, nums)
    if best is None:
        want = _expected(spoken, "")[0]
        return {"similarity": 0.0, "expected": want, "heard": "", "diff": [[want, ""]], "numbers": []}
    ratio, want, got, numbers = best
    diff = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, want, got, autojunk=False).get_opcodes():
        if tag != "equal":
            diff.append([want[max(0, i1 - 2):i2 + 2], got[max(0, j1 - 2):j2 + 2]])
    return {"similarity": round(ratio, 4), "expected": want, "heard": got, "diff": diff, "numbers": numbers}


# ---------------------------------------------------------------- 내레이터
@dataclass(frozen=True)
class Clip:
    path: Path                  # 48kHz 16bit mono WAV(앞 0.04초·뒤 0.12초 무음 포함)
    duration: float             # 초
    text: str                   # 자막
    spoken: str                 # 실제로 읽힌 문장
    cached: bool = False        # 이번에 Azure 를 부르지 않았다
    lead: float = LEAD          # 클립 시작부터 첫 소리까지(초)
    rms_db: float = 0.0         # 말소리 RMS(dBFS)
    peak_db: float = 0.0
    key: str = ""               # 캐시 키


class Narrator:
    """자막 문장을 음성 클립으로 — 같은 (목소리, 속도, 읽기용 문장)은 캐시에서 꺼내고 Azure 를 부르지 않는다."""

    def __init__(self, voice: str = VOICE, rate=None, cache_dir=None, pronounce=None, offline: bool = False):
        if not re.fullmatch(r"[A-Za-z0-9\-:]{3,80}", voice or ""):
            raise ValueError(f"목소리 이름 '{voice}' 이(가) 이상합니다.")
        self.voice = voice
        self.rate = _norm_rate(rate)
        self.cache_dir = Path(cache_dir) if cache_dir else TTS_CACHE
        self.pronounce = pronounce if isinstance(pronounce, dict) else load_pronounce(pronounce)
        self.offline = offline          # True 면 캐시에 없는 문장에서 Azure 를 부르지 않고 오류를 낸다
        self.stats = {"synth_calls": 0, "synth_chars": 0, "cache_hits": 0, "stt_calls": 0}

    # ---- 문장
    def spoken(self, text: str, say: str | None = None) -> str:
        """읽기용 문장 — say 가 있으면 그대로(공백만 정리), 없으면 자막에서 자동으로."""
        if say is not None and say.strip():
            return re.sub(r"\s+", " ", say).strip()
        return to_spoken(text, self.pronounce)

    def estimate(self, text: str, say: str | None = None) -> float:
        """Azure 없이 어림한 길이(초) — 글자 수 ÷ 5.5 + 앞뒤 무음. 속도를 바꿨으면 그만큼 보정한다."""
        n = len(re.sub(r"[\s,.!?]", "", self.spoken(text, say)))
        speed = 1.0
        if self.rate and self.rate.endswith("%"):
            speed = 1.0 + float(self.rate[:-1]) / 100.0
        return round(n / (CPS * speed) + LEAD + TAIL, 2)

    # ---- 캐시
    def _key(self, spoken: str) -> str:
        return hashlib.sha256(f"v1\n{self.voice}\n{self.rate or ''}\n{spoken}".encode("utf-8")).hexdigest()[:24]

    def _paths(self, key: str) -> tuple[Path, Path, Path]:
        d = self.cache_dir
        return d / f"{key}.wav", d / f"{key}.json", d / f"{key}.raw.wav"

    @staticmethod
    def _read_meta(path: Path) -> dict | None:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    @staticmethod
    def _write_meta(path: Path, meta: dict) -> None:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def cached(self, text: str, say: str | None = None) -> bool:
        """이 문장이 캐시에 있는가(Azure 를 부르지 않고 clip() 이 되는가)."""
        wav, meta_p, raw = self._paths(self._key(self.spoken(text, say)))
        meta = self._read_meta(meta_p)
        return raw.exists() or bool(meta and meta.get("proc") == _PROC and wav.exists())

    # ---- 합성
    def clip(self, text: str, say: str | None = None) -> Clip:
        """자막 한 줄 → 음성 클립. 캐시에 있으면 그대로, 없으면 Azure 로 합성해 다듬어 캐시에 넣는다."""
        spoken = self.spoken(text, say)
        if not re.search(r"[0-9A-Za-z가-힣]", spoken):
            raise ValueError(f"읽을 글자가 없는 문장입니다: {text!r}")
        key = self._key(spoken)
        wav, meta_p, raw_p = self._paths(key)
        meta = self._read_meta(meta_p)
        if meta and meta.get("proc") == _PROC and wav.exists():
            self.stats["cache_hits"] += 1
            return self._clip(wav, meta, text, spoken, key, True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        fresh = not raw_p.exists()
        if fresh:
            if self.offline:
                raise SpeechError(f"캐시에 없는 문장입니다(offline): {spoken!r}")
            data = _post("tts", "/cognitiveservices/v1", _ssml(self.voice, spoken, self.rate).encode("utf-8"),
                         {"Content-Type": "application/ssml+xml", "X-Microsoft-OutputFormat": "riff-48khz-16bit-mono-pcm"},
                         "음성 합성")
            self.stats["synth_calls"] += 1
            self.stats["synth_chars"] += len(spoken)
            try:
                x, sr = parse_wav(data)
            except ValueError as e:
                raise SpeechError(f"음성 합성 응답이 WAV 가 아닙니다({e}).") from None
            tmp = raw_p.with_name(f"{raw_p.name}.{os.getpid()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, raw_p)
            x = x[:, 0]
        else:
            self.stats["cache_hits"] += 1
            x, sr = read_wav(raw_p)
        y, info = polish(x, sr)
        write_wav(wav, y, SR)
        old = meta or {}
        meta = {"voice": self.voice, "rate": self.rate, "spoken": spoken, "duration": round(len(y) / SR, 4), "lead": LEAD,
                "tail": TAIL, "proc": _PROC, "created": time.strftime("%Y-%m-%d %H:%M:%S"), **info}
        if isinstance(old.get("stt_raw"), dict):              # 원음의 받아쓰기는 다듬기 기준이 바뀌어도 그대로다
            meta["stt_raw"] = old["stt_raw"]
        self._write_meta(meta_p, meta)
        return self._clip(wav, meta, text, spoken, key, not fresh)

    def warm(self, items) -> list[Clip]:
        """녹화 전에 문장들을 미리 합성해 캐시에 넣는다 — 녹화 중 duration() 이 Azure 를 기다리며 멈추지 않게.
        items: 자막 문장, (자막, 읽기용), {"text": …, "say": …} 가 섞인 목록. 돌려주는 것은 같은 순서의 Clip 목록."""
        out = []
        for it in items:
            if isinstance(it, dict):
                text, say = it.get("text") or it.get("say") or "", it.get("say")
            elif isinstance(it, (tuple, list)):
                text, say = it[0], (it[1] if len(it) > 1 else None)
            else:
                text, say = str(it), None
            out.append(self.clip(text, say))
        return out

    @staticmethod
    def _clip(wav: Path, meta: dict, text: str, spoken: str, key: str, cached: bool) -> Clip:
        return Clip(path=wav, duration=float(meta["duration"]), text=text, spoken=spoken, cached=cached,
                    lead=float(meta.get("lead", LEAD)), rms_db=float(meta.get("rms_db", 0.0)),
                    peak_db=float(meta.get("peak_db", 0.0)), key=key)

    def duration(self, text: str, say: str | None = None) -> float:
        """이 자막을 읽는 데 걸리는 시간(초, 앞뒤 무음 포함) — 캐시에 없으면 합성해서 잰다."""
        return self.clip(text, say).duration

    # ---- 확인
    def verify(self, clip, say: str | None = None, force: bool = False, raw: bool = False, threshold: float = 0.9) -> dict:
        """클립을 Azure 받아쓰기(STT)로 되읽어 읽으려던 문장과 견준다 — 잘못 읽은 낱말(숫자·영문 약어) 찾기.

        clip 은 Clip 이나 자막 문장. 결과: {transcript(받아쓴 문장), lexical(소리 나는 대로), similarity(0~1),
        diff([기대, 들린 것] 목록), numbers(숫자를 어떻게 읽었나), ok(similarity ≥ threshold), …}.
        결과는 캐시에 적어 두고 다음에는 다시 보내지 않는다(force=True 면 다시 받아쓴다). raw=True 면 다듬기 전 원음을 받아쓴다.
        받아쓰기도 틀린다(드문 낱말·문장 첫 음절) — ok 가 아니면 diff 를 보고 사람이 판단한다.
        """
        if not isinstance(clip, Clip):
            clip = self.clip(str(clip), say)
        wav, meta_p, raw_p = self._paths(clip.key or self._key(clip.spoken))
        slot = "stt_raw" if raw else "stt"
        meta = self._read_meta(meta_p) or {}
        got = meta.get(slot)
        if force or not isinstance(got, dict):
            if self.offline:
                raise SpeechError("받아쓰기 결과가 캐시에 없습니다(offline).")
            x, sr = read_wav(raw_p if raw else clip.path)
            pad = np.zeros(int(sr * 0.3), np.float32)             # 받아쓰기가 첫 소리를 놓치지 않게 앞뒤에 무음을 붙여 보낸다
            x16 = resample(np.concatenate([pad, x, pad]), sr, 16000)
            body = _post("stt", "/speech/recognition/conversation/cognitiveservices/v1?language=ko-KR&format=detailed&profanity=raw",
                         wav_bytes(x16, 16000),
                         {"Content-Type": "audio/wav; codecs=audio/pcm; samplerate=16000", "Accept": "application/json"},
                         "받아쓰기", timeout=90.0)
            self.stats["stt_calls"] += 1
            try:
                d = json.loads(body.decode("utf-8"))
            except ValueError:
                raise SpeechError("받아쓰기 응답을 읽을 수 없습니다.") from None
            best = (d.get("NBest") or [{}])[0]
            got = {"status": d.get("RecognitionStatus"), "display": best.get("Display") or d.get("DisplayText") or "",
                   "lexical": best.get("Lexical") or "", "itn": best.get("ITN") or "",
                   "confidence": best.get("Confidence"), "audio_s": round((d.get("Duration") or 0) / 1e7, 2)}
            meta = self._read_meta(meta_p) or meta
            if meta:
                meta[slot] = got
                self._write_meta(meta_p, meta)
        cmp_ = compare(clip.spoken, [got.get("lexical", ""), got.get("display", ""), got.get("itn", "")])
        return {"spoken": clip.spoken, "transcript": got.get("display", ""), "lexical": got.get("lexical", ""),
                "status": got.get("status"), "confidence": got.get("confidence"), **cmp_,
                "ok": bool(got.get("status") == "Success" and cmp_["similarity"] >= threshold)}

    def verify_trim(self, clip, say: str | None = None, force: bool = False) -> dict:
        """앞뒤 무음을 자르면서 첫·끝 음절을 잃지 않았는지 — 다듬은 클립과 다듬기 전 원음을 각각 받아써 첫 3자·끝 3자를 견준다.

        (받아쓰기는 첫 낱말을 가끔 다르게 듣는다 — 원음에서도 똑같이 들었다면 자르기 탓이 아니다.)
        """
        if not isinstance(clip, Clip):
            clip = self.clip(str(clip), say)
        a, b = self.verify(clip, force=force), self.verify(clip, force=force, raw=True)
        ha, hb = _reading(a["lexical"] or a["transcript"]), _reading(b["lexical"] or b["transcript"])
        head, tail = bool(ha) and ha[:3] == hb[:3], bool(ha) and ha[-3:] == hb[-3:]
        return {"head_same": head, "tail_same": tail, "ok": head and tail, "clip": a["lexical"] or a["transcript"],
                "raw": b["lexical"] or b["transcript"], "similarity": a["similarity"], "raw_similarity": b["similarity"]}
