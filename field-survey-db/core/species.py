"""종 사전 — 국가생물종목록(국립생물자원관, 매년 발표)을 분류군 식별자(KTSN) 기준의 사전으로 만들어 종명 칸에 쓴다.

무엇을 하나
  · 국가생물종목록 엑셀(전체 목록 시트: KTSN·관리분류군·계통·학명·명명자·대표국명)을 읽어 이 PC 에 한 번 저장한다(data/species/).
  · 이명(옛 이름) — 목록 엑셀에는 이명이 없다. ① 이전 판 목록을 올리면 바뀐 옛 학명·옛 국명을 이명으로(같은 KTSN, 또는
    새 번호를 받은 분류군은 학명·대표국명으로 이어서), ② 기관 이명표(CSV·엑셀: 이명 → 정명·학명)를, ③ 학명의 모양 차이
    (명명자·아속 괄호·띄어쓰기)를 같은 분류군으로 묶고, ④ GBIF 분류 체계의 학명 동의어·한글 이름을 가져온다.
  · 같은 이름이 여러 분류군을 가리킬 때(동명이종: 뜸부기 = 새·바닷말, 종·아종이 같은 국명) — 양식의 조사 분류군
    (관리분류군: 조류·어류·관속식물류 …)으로 먼저 거르고, 그래도 여럿이면 종 단위를 아종·변종·품종보다 앞에 둔다.
  · 양식마다 조사 분류군만 골라 웹(입력 화면)에 보낸다 — {"v": 2, "taxa": [[KTSN, 국명, 학명, 계급]], "alias": [[이름, KTSN]]}.

이름 비교는 cross_check.norm_text(NFKC·글자와 숫자만·소문자)로 — 입력 화면(xv_core.js xvNorm)과 같은 규칙.
"""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

from core.cross_check import CONF_STRONG, norm_text
from core.forms import FormsError, _atomic_write, _read_text, _utc_now

RANKS = {"species": 0, "subsp": 1, "var": 2, "f": 3}          # 계급 — 같은 이름이면 종 단위를 앞에
MAX_WEB_TAXA = 30000                                            # 웹에 보낼 수 있는 분류군 수
WEB_BUDGET = 1_750_000                                          # 웹 종 사전 한도(요청 2MB·저장 1.8M 글자 안) — 줄인 JSON 의 UTF-8 바이트
#: 양식 제목·칸 이름의 낱말 → 관리분류군(국가생물종목록의 '관리분류군' 값)
GROUP_WORDS = [
    (r"(?<![해녹홍규갈남윤착황대롱편모와부])조류|탐조|물새|산새|맹금", ["조류"]),   # 해조류·녹조류·규조류 … 는 새가 아니다
    (r"어류|물고기|어종", ["어류"]),
    (r"양서|파충|양서\s*파충|개구리|뱀", ["양서류", "파충류"]),
    (r"포유|포유류|야생\s*동물|흔적", ["포유류"]),
    (r"곤충|나비|잠자리|딱정벌레|나방", ["곤충류"]),
    (r"식물|식생|수목|초본|목본|관속|식물상|교목|관목", ["관속식물류"]),
    (r"저서|무척추|패류|갑각|연체|대형\s*무척추", ["무척추동물류(곤충제외)"]),
    (r"선태|이끼", ["선태류"]),
    (r"버섯|균류", ["균류"]),
    (r"지의", ["지의류"]),
    (r"해조|녹조|홍조|갈조", ["녹조류", "홍조류", "대롱편모조류"]),             # 갈조류(갈색 바닷말)는 목록의 대롱편모조류
]
_AUTHOR = re.compile(r"\s+(\(?[A-Z][^()]*\)?|\(.+\)).*$")
_HANGUL = re.compile(r"[가-힣]")
GBIF_SOURCES = ("GBIF", "GBIF 국명")                            # GBIF 에서 가져온 이명의 출처 표시(이 둘만 — 파일 이름으로 짐작하지 않음)
MAX_WEB_ALIAS = 30000                                           # 웹이 받는 이명 수(worker setSpecies 와 같음)


def dir_of(registry) -> Path:
    return Path(registry.path).parent / "species"


def _sci_parts(s) -> list[str]:
    """학명의 속·종(·아종 등) 낱말 — 아속 괄호·명명자('ex'·'de' 같은 소문자 낱말 포함)·계급 표시를 뺀다."""
    t = re.sub(r"\([^)]*\)", " ", str(s or ""))
    words = [w for w in re.split(r"\s+", t.strip()) if w]
    marks = ("subsp.", "var.", "f.", "ssp.")
    keep, author, nxt = [], False, False
    for i, w in enumerate(words):
        if i == 0:
            keep.append(w)
        elif w in marks:                                         # 'Rosa multiflora Thunb. var. adenochaeta' — 명명자 뒤의 변종도
            author, nxt = False, True
        elif nxt or (not author and w[:1].islower()):
            keep.append(w)
            nxt = False
        else:
            author = True                                        # 대문자로 시작하는 낱말부터는 명명자(다음 계급 표시까지)
    return keep


def sci_key(s) -> str:
    """학명 비교용 — 아속 괄호·명명자를 빼고 속·종(·아종 등)만. 'Xenarcha (Pseudophanomeris) insularis (Belo…)' → 'xenarchainsularis'."""
    return norm_text(" ".join(_sci_parts(s)))


# ---------------------------------------------------------------- 국가생물종목록 읽기
def _cells(ws):
    for row in ws.iter_rows(values_only=True):
        yield ["" if v is None else str(v).strip() for v in row]


def _find_cols(h1: list[str], h2: list[str]) -> dict | None:
    """머리글 두 줄(1줄: KTSN·Phylum·…·학명·대표국명, 2줄: Name·국명·subsp.·var.·f.) → 열 번호."""
    if "KTSN" not in h1 or "학명" not in h1:
        return None
    col = {"ktsn": h1.index("KTSN"), "sci": h1.index("학명")}
    for k, names in (("group", ("관리분류군",)), ("author", ("명명자",)), ("year", ("명명년도",)), ("ko", ("대표국명", "국명"))):
        col[k] = next((h1.index(n) for n in names if n in h1), None)
    for rank in ("Genus", "Family", "Species"):                  # 계통 열 — 1줄의 이름 자리(Name) 바로 다음이 국명
        if rank in h1:
            col[rank.lower()] = h1.index(rank)
    for mark, key in (("subsp.", "subsp"), ("var.", "var"), ("f.", "f")):
        if mark in h2:
            col[key] = h2.index(mark)
    return col if col["ko"] is not None else None


def is_nsl(data: bytes, name: str) -> bool:
    if not name.lower().endswith((".xlsx", ".xlsm")):
        return False
    try:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            for ws in wb.worksheets:
                it = _cells(ws)
                h1 = next(it, [])
                if "KTSN" in h1 and "학명" in h1:
                    return True
        finally:
            wb.close()
    except Exception:  # noqa: BLE001 — 엑셀이 아니면 보통 종 목록
        return False
    return False


def parse_nsl(data: bytes, name: str) -> dict:
    """국가생물종목록 엑셀 → {"ver", "taxa": [[KTSN, 관리분류군, 학명, 명명자, 년도, 대표국명, 계급, 종 학명, 종 국명, 속, 과]]}.
    전체 목록 시트(행이 가장 많은 KTSN 시트)를 쓴다."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        raise FormsError(f"국가생물종목록 엑셀을 열지 못했습니다: {e}", 400) from None
    best = None
    try:
        for ws in wb.worksheets:
            it = _cells(ws)
            h1, h2 = next(it, []), next(it, [])
            col = _find_cols(h1, h2)
            if col and (best is None or (ws.max_row or 0) > best[0]):
                best = ((ws.max_row or 0), ws.title, col)
        if not best:
            raise FormsError("국가생물종목록 형식(KTSN·학명·대표국명 머리글)을 찾지 못했습니다.", 400)
        ws, col = wb[best[1]], best[2]
        taxa, seen = [], set()
        for i, r in enumerate(_cells(ws)):
            if i < 2:
                continue
            g = lambda k: (r[col[k]] if col.get(k) is not None and col[k] < len(r) else "")   # noqa: E731
            key, sci = g("ktsn"), g("sci")
            if not key or not sci or key in seen:
                continue
            seen.add(key)
            rank = "f" if g("f") else ("var" if g("var") else ("subsp" if g("subsp") else "species"))
            sp = col.get("species")
            sp_name = r[sp] if sp is not None and sp < len(r) else ""
            sp_ko = r[sp + 1] if sp is not None and sp + 1 < len(r) else ""
            genus = g("genus")
            parent = f"{genus} {sp_name}".strip() if rank != "species" and sp_name else ""
            taxa.append([key, g("group"), sci, g("author"), g("year"), g("ko"), rank, parent,
                         sp_ko if rank != "species" else "", genus, g("family")])
    finally:
        wb.close()
    if not taxa:
        raise FormsError("국가생물종목록에서 분류군을 읽지 못했습니다.", 400)
    return {"ver": re.sub(r"\.xlsx?$|\.xlsm$", "", Path(name).name, flags=re.I), "taxa": taxa, "made": _utc_now()}


# ---------------------------------------------------------------- 저장 · 이명
def save_nsl(root: Path, nsl: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _atomic_write(root / "nsl.json", json.dumps(nsl, ensure_ascii=False))


def load_nsl(root: Path) -> dict | None:
    try:
        d = json.loads((root / "nsl.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and d.get("taxa") else None
    except (OSError, ValueError):
        return None


def _load_json(path: Path, ok) -> dict | None:
    """없으면 None. 읽기·형식 오류는 FormsError — 빈 것으로 여기고 다시 저장하면 쌓아 둔 이명·답이 사라진다."""
    try:
        text = _read_text(path)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise FormsError(f"{path} 을 읽지 못했습니다: {e}", 500) from None
    try:
        d = json.loads(text)
    except ValueError:
        d = None
    if not ok(d):
        raise FormsError(f"{path} 의 형식이 잘못되었습니다 — 파일을 고치거나 다른 곳으로 옮긴 뒤 다시 하세요.", 500)
    return d


def load_aliases(root: Path) -> dict:
    d = _load_json(root / "aliases.json", lambda d: isinstance(d, dict) and isinstance(d.get("items"), list))
    return d if d is not None else {"items": [], "sources": []}


def is_gbif(a) -> bool:
    return len(a) > 2 and a[2] in GBIF_SOURCES


def alias_order(items: list) -> list:
    """이명을 쓰는 순서 — 다른 출처(이전 판·이명표) 먼저, GBIF 는 한글 이름 → 학명 동의어. 같은 글자가 여러 분류군에 걸리면
    앞의 것을 쓴다(PC Index·웹 종 사전·입력 화면 spLoad 모두 같은 순서·같은 규칙)."""
    return [a for a in items if not is_gbif(a)] + sorted((a for a in items if is_gbif(a)), key=lambda a: not _HANGUL.search(str(a[0])))


def save_aliases(root: Path, al: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _atomic_write(root / "aliases.json", json.dumps(al, ensure_ascii=False))


class Index:
    """이름 → 분류군(KTSN) 찾기. 국명·학명·이명 모두. 조사 분류군(groups)으로 거른 사전."""

    def __init__(self, nsl: dict, aliases: dict | None = None, groups=None):
        gs = set(groups or [])
        self.taxa = {t[0]: t for t in nsl["taxa"] if not gs or t[1] in gs}
        self.names: dict[str, list[str]] = {}
        self._jamo_names = None                                    # ocr_candidates 가 처음 쓸 때 만든다
        self.alias_of: dict[str, str] = {}                       # 이명(정리한 글자) → 원래 글자
        for t in self.taxa.values():
            for nm in (t[5], t[2]):
                self._add(norm_text(nm), t[0])
            self._add(sci_key(t[2]), t[0])
        accepted = set(self.names)
        for item in alias_order((aliases or {}).get("items") or []):   # 이명 — 정명과 같은 글자면 정명이 먼저(입력 화면 spResolve 와 같은 규칙)
            name, key = str(item[0]), str(item[1])
            if key in self.taxa:
                for k in {norm_text(name), sci_key(name) if re.search(r"[A-Za-z]", name) else ""} - {""}:
                    if k in accepted or (k in self.names and key not in self.names[k]):
                        continue
                    self.alias_of.setdefault(k, name)
                    self._add(k, key)

    def _add(self, k: str, key: str) -> None:
        if k:
            lst = self.names.setdefault(k, [])
            if key not in lst:
                lst.append(key)

    def lookup(self, name) -> list[str]:
        """이름 → 분류군 후보(종 단위 먼저). 없으면 []."""
        t = str(name or "")
        keys = self.names.get(norm_text(t)) or (self.names.get(sci_key(t)) if re.search(r"[A-Za-z]", t) else None) or []
        return sorted(keys, key=lambda k: RANKS.get(self.taxa[k][6], 9))

    def resolve(self, name) -> dict | None:
        """이름 → {key, ko, sci, alias(이명이면 True), many(같은 이름 여럿)} — 종 단위가 하나면 그것으로 정한다."""
        keys = self.lookup(name)
        if not keys:
            return None
        sp = [k for k in keys if self.taxa[k][6] == "species"]
        key = sp[0] if len(sp) == 1 else keys[0]
        t = self.taxa[key]
        n = norm_text(name)
        accepted = n in (norm_text(t[5]), norm_text(t[2])) or sci_key(name) == sci_key(t[2])
        return {"key": key, "ko": t[5], "sci": t[2], "alias": not accepted, "many": len(sp) > 1 or (not sp and len(keys) > 1),
                "cands": keys[:6]}


def _sci_words(s) -> set[str]:
    """학명의 속·종소명 낱말(아속 괄호·명명자 뺌) — 'Cicindela (Callytron) inspeculare' → {'cicindela', 'inspeculare'}."""
    return {w.lower() for w in _sci_parts(s)}


def diff_aliases(old: dict, cur: dict) -> list[list[str]]:
    """이전 판 목록과 지금 목록을 맞대어 바뀐 학명·국명을 이명으로 → [[옛 이름, KTSN, '판 이름']].
    KTSN 이 같으면 바뀐 이름을 잇는다. 이전 판에만 있는 KTSN(속을 옮기는 등 이름이 바뀌며 새 번호를 받은 분류군)은
    같은 관리분류군에서 학명, 또는 대표국명이 하나로 맞고 속·종소명 낱말을 하나라도 같이 쓰는 지금 분류군에 잇는다
    ('Pica pica(까치)' → 'Pica serica(까치)')."""
    now = {t[0]: t for t in cur["taxa"]}
    by_sci: dict[tuple, list[str]] = {}
    by_ko: dict[tuple, list[str]] = {}
    for t in cur["taxa"]:
        by_sci.setdefault((t[1], sci_key(t[2])), []).append(t[0])
        if t[5]:
            by_ko.setdefault((t[1], norm_text(t[5])), []).append(t[0])
    ver = old.get("ver", "")
    out, seen = [], set()
    for t in old["taxa"]:
        c = now.get(t[0])
        if not c:
            hit = by_sci.get((t[1], sci_key(t[2]))) or []
            if len(hit) != 1 and t[5]:
                hit = [k for k in by_ko.get((t[1], norm_text(t[5]))) or [] if _sci_words(t[2]) & _sci_words(now[k][2])]
            if len(hit) != 1:
                continue
            c = now[hit[0]]
        for nm, changed in ((t[2], sci_key(t[2]) != sci_key(c[2])), (t[5], norm_text(t[5]) != norm_text(c[5]))):
            if nm and changed and (nm, c[0]) not in seen:
                seen.add((nm, c[0]))
                out.append([nm, c[0], ver])
    nk = lambda a: sci_key(a[0]) if re.search(r"[A-Za-z]", a[0]) else norm_text(a[0])   # noqa: E731
    keys: dict[str, set] = {}
    for a in out:
        keys.setdefault(nk(a), set()).add(a[1])
    return [a for a in out if len(keys[nk(a)]) == 1]             # 옛 이름 하나가 둘 이상으로 나뉜 분류군 — 어느 쪽인지 모르니 뺀다


def parse_alias_table(data: bytes, name: str, idx: Index) -> tuple[list[list[str]], list[str]]:
    """기관 이명표(CSV·엑셀) — 머리글에서 이명(이명·구명·옛이름·synonym) 열과 정명(정명·국명·학명·accepted) 열을 찾는다.
    → ([[이명, KTSN, '이명표']], 정명을 사전에서 못 찾은 줄들)."""
    rows: list[list[str]] = []
    if name.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        rows = [r for r in _cells(wb.worksheets[0])]
        wb.close()
    else:
        for enc in ("utf-8-sig", "cp949"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise FormsError("이명표의 글자를 읽지 못했습니다(UTF-8·CP949 CSV 또는 엑셀).", 400)
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text))]
    rows = [r for r in rows if any(r)]
    if len(rows) < 2:
        raise FormsError("이명표가 비어 있습니다.", 400)
    h = [c.replace(" ", "").lower() for c in rows[0]]
    syn = next((i for i, c in enumerate(h) if any(k in c for k in ("이명", "구명", "옛이름", "synonym", "이전"))), None)
    acc = next((i for i, c in enumerate(h) if i != syn and any(k in c for k in ("정명", "국명", "학명", "accepted", "현재"))), None)
    if syn is None or acc is None:
        raise FormsError("이명표 머리글에서 '이명'과 '정명(또는 국명·학명)' 열을 찾지 못했습니다.", 400)
    out, miss = [], []
    for r in rows[1:]:
        a, b = (r[syn] if syn < len(r) else ""), (r[acc] if acc < len(r) else "")
        if not a or not b:
            continue
        hit = idx.resolve(b)
        if hit:
            out.append([a[:80], hit["key"], "이명표"])
        else:
            miss.append(b)
    return out, miss


def guess_groups(text: str, nsl: dict) -> list[str]:
    """양식 제목·칸 이름 → 조사 분류군 후보(목록에 있는 관리분류군만)."""
    have = {t[1] for t in nsl["taxa"]}
    out: list[str] = []
    for pat, gs in GROUP_WORDS:
        if re.search(pat, text or ""):
            out += [g for g in gs if g in have and g not in out]
    return out


def group_counts(nsl: dict) -> list[dict]:
    c: dict[str, int] = {}
    for t in nsl["taxa"]:
        c[t[1]] = c.get(t[1], 0) + 1
    return [{"name": k, "n": v} for k, v in sorted(c.items(), key=lambda kv: -kv[1])]


# ---------------------------------------------------------------- 내보내기 — 종명 칸의 정명·학명·원기재명·KTSN
TAXON_COLS = ("정명", "학명", "원기재명", "KTSN")


def taxon_info(registry, form: dict):
    """국가생물종목록을 쓰는 양식이면 (이름, 기록의 meta.taxa 칸 값) → {정명, 학명, 원기재명, KTSN} 를 돌려주는 함수, 아니면 None.
    분류군은 기록이 보낸 KTSN 으로 지금 목록에서 다시 찾는다 — 목록이 새 판으로 바뀌면 정명·학명도 새 판으로."""
    groups = (form or {}).get("sp_groups")
    if not groups:
        return None
    root = dir_of(registry)
    nsl = load_nsl(root)
    if not nsl:
        return None
    idx = Index(nsl, load_aliases(root), groups)

    def info(name, tx=None) -> dict:
        name = str(name or "").strip()
        key = tx.get("k") if isinstance(tx, dict) else None
        t = idx.taxa.get(str(key)) if key else None
        if not t and name:
            hit = idx.resolve(name)
            t = idx.taxa.get(hit["key"]) if hit else None
        if not t:
            return dict.fromkeys(TAXON_COLS, "")
        orig = str(tx.get("o") or "") if isinstance(tx, dict) else ""
        if not orig and name and norm_text(name) != norm_text(t[5]) and sci_key(name) != sci_key(t[2]):
            orig = name                                          # 이명을 그대로 둔 기록 — 적은 이름이 원기재명
        return {"정명": t[5], "학명": t[2], "원기재명": orig, "KTSN": t[0]}
    return info


# ---------------------------------------------------------------- 출현 기록(같은 조사구역·같은 철에 나온 종) — 사전확률
#   occ = {자리: {달("1"~"12"): {KTSN: 건수}}}. 자리 = 'z:조사구역(정리한 글자)' 또는 'g:위도,경도'(0.1° 칸, 내림).
#   이 PC 에 받아 둔 기록(국가생물종목록을 쓰는 양식이 아니어도 종명 칸이 있으면)과 올린 출현 기록 CSV 로 만든다.
def site_key(zone="", lat=None, lon=None) -> str:
    import math
    z = norm_text(zone)
    if z:
        return "z:" + z
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return ""
    if not (math.isfinite(la) and math.isfinite(lo)) or abs(la) > 90 or abs(lo) > 180 or (la == 0 and lo == 0):
        return ""
    return f"g:{math.floor(la * 10) / 10:.1f},{math.floor(lo * 10) / 10:.1f}"


def month_of(s) -> int:
    m = re.search(r"(\d{4})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})", str(s or ""))
    mm = int(m.group(2)) if m else 0
    return mm if 1 <= mm <= 12 else 0


def _add(occ: dict, site: str, month: int, key: str, n: int = 1) -> None:
    if site and 1 <= month <= 12 and key:
        d = occ.setdefault(site, {}).setdefault(str(month), {})
        d[key] = d.get(key, 0) + n


def merge_occ(*occs: dict) -> dict:
    out: dict = {}
    for o in occs:
        for site, months in (o or {}).items():
            for m, keys in months.items():
                for k, n in keys.items():
                    _add(out, site, int(m), k, int(n))
    return out


def occurrence_from_records(registry, idx: Index, nsl: dict | None = None, aliases: dict | None = None) -> dict:
    """이 PC 에 받아 둔 기록 → occ. 종명 칸(맥락 출처 species, 표의 종명 열)·조사구역·좌표(또는 기록의 위치)·조사일자(또는 기록 시각).
    분류군은 기록이 보낸 KTSN(meta.taxa)을 먼저, 없으면 그 양식의 조사 분류군 사전으로 찾는다(동명이종이 다른 분류군으로 세어지지 않게)."""
    from core.forms import FormsError as _FE, current_records
    occ: dict = {}
    for form in registry.list():
        fidx = Index(nsl, aliases, form["sp_groups"]) if nsl and form.get("sp_groups") else idx
        fields = (form.get("definition") or {}).get("fields") or []
        by = {}
        for f in fields:
            if f.get("ctx"):
                by.setdefault(f["ctx"], f["key"])
        sp_fields = [f for f in fields if f.get("ctx") == "species" or "species" in (f.get("col_ctx") or {}).values()]
        if not sp_fields:
            continue
        try:
            cur, _ = current_records(registry.load_entries(form["id"]))
        except _FE:
            continue
        for e in cur:
            v = e.get("values") if isinstance(e.get("values"), dict) else {}
            meta = e.get("meta") if isinstance(e.get("meta"), dict) else {}
            tx = meta.get("taxa") if isinstance(meta.get("taxa"), dict) else {}
            zone = v.get(by.get("zone", ""), "")
            zone = zone[0] if isinstance(zone, list) and zone else (zone if isinstance(zone, str) else "")
            g = meta.get("gps") or {}
            lat, lon = v.get(by.get("lat", "")), v.get(by.get("lon", ""))
            if (lat in (None, "") or lon in (None, "")) and isinstance(g, dict):
                lat, lon = g.get("lat"), g.get("lon")
            site = site_key(zone, lat, lon)
            month = month_of(v.get(by.get("date", ""))) or month_of(e.get("created"))
            cells = []                                           # (이름, 칸 키)
            for f in sp_fields:
                if f.get("type") == "table":
                    allc = list(f.get("columns") or [])
                    cols = [c for c, k in (f.get("col_ctx") or {}).items() if k == "species" and c in allc]
                    rows = v.get(f["key"]) if isinstance(v.get(f["key"]), list) else []
                    for ri, row in enumerate(rows):
                        if isinstance(row, dict):
                            cells += [(row.get(c), f"{f['key']}#{ri},{allc.index(c)}") for c in cols]
                else:
                    cells.append((v.get(f["key"]), f["key"]))
            for nm, ck in cells:
                t = tx.get(ck) if isinstance(tx.get(ck), dict) else {}
                if t.get("k") and str(t["k"]) in fidx.taxa:
                    _add(occ, site, month, str(t["k"]))
                    continue
                hit = fidx.resolve(nm) if isinstance(nm, str) and nm.strip() else None
                if hit:
                    _add(occ, site, month, hit["key"])
    return occ


def occurrence_from_csv(data: bytes, name: str, idx: Index) -> tuple[dict, int, list[str], int]:
    """출현 기록 CSV·엑셀(종명·국명·학명 / 조사구역·지점 / 위도·경도 / 날짜·조사일) → (occ, 쓴 줄 수, 종을 못 찾은 이름들,
    날짜·자리를 읽지 못해 건너뛴 줄 수)."""
    rows: list[list[str]] = []
    if name.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        rows = list(_cells(wb.worksheets[0]))
        wb.close()
    else:
        for enc in ("utf-8-sig", "cp949"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise FormsError("출현 기록의 글자를 읽지 못했습니다(UTF-8·CP949 CSV 또는 엑셀).", 400)
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text))]
    rows = [r for r in rows if any(r)]
    if len(rows) < 2:
        raise FormsError("출현 기록이 비어 있습니다.", 400)
    h = [c.replace(" ", "").lower() for c in rows[0]]
    pick = lambda *ks: next((i for i, c in enumerate(h) if any(k in c for k in ks)), None)   # noqa: E731
    sp, zone = pick("종명", "국명", "학명", "species"), pick("조사구역", "지점", "구역", "site", "장소")
    la, lo, dt = pick("위도", "lat"), pick("경도", "lon", "lng"), pick("날짜", "조사일", "일자", "date")
    if sp is None or dt is None or (zone is None and (la is None or lo is None)):
        raise FormsError("출현 기록 머리글에서 종명·날짜와 조사구역(또는 위도·경도) 열을 찾지 못했습니다.", 400)
    occ, used, miss, skipped = {}, 0, [], 0
    g = lambda r, i: (r[i] if i is not None and i < len(r) else "")   # noqa: E731
    for r in rows[1:]:
        hit = idx.resolve(g(r, sp))
        site = site_key(g(r, zone), g(r, la), g(r, lo))
        month = month_of(g(r, dt))
        if not hit:
            if g(r, sp):
                miss.append(g(r, sp))
            continue
        if site and month:
            _add(occ, site, month, hit["key"])
            used += 1
        else:
            skipped += 1
    return occ, used, miss, skipped


def load_occ(root: Path) -> dict:
    try:
        d = json.loads((root / "occurrence.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_occ(root: Path, occ: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _atomic_write(root / "occurrence.json", json.dumps(occ, ensure_ascii=False))


def prior(occ: dict, key: str, site: str = "", month: int = 0) -> tuple[int, int]:
    """(그 종의 건수, 전체 건수) — 자리를 주면 그 자리만, 달을 주면 앞뒤 한 달까지(입력 화면 spOcc 와 같은 규칙)."""
    months = {((month - 2 + d) % 12) + 1 for d in (0, 1, 2)} if 1 <= month <= 12 else None
    n = tot = 0
    for s, ms in (occ or {}).items():
        if site and s != site:
            continue
        for m, keys in ms.items():
            if months and int(m) not in months:
                continue
            tot += sum(keys.values())
            n += keys.get(key, 0)
    return n, tot


# 출현 기록의 무게 — tools/sp_experiment.py(합성 손글씨 400개 × 조류·어류·관속식물): 0.1(로그)이 가장 좋고 출현 기록에 없는 종도
# 사전만 쓸 때와 같음. 0.35(선형)는 자모 하나의 닮음 차이를 넘어 흔한 종으로 잘못 바꾸는 일이 생겼다(어류 −0.8%p, 기록에 없는 종 −4.6%p).
PRIOR_W, PRIOR_MODE = 0.1, "log"


def _prior_boost(c: int, top: int, w: float, mode: str) -> float:
    import math
    if mode == "tie":                            # 같은 거리일 때만 — 글자 닮음 차이(자모 하나 ≈ 0.08~0.15)보다 늘 작게
        return 0.01 * c / max(1, top)
    if mode == "log":
        return w * math.log1p(c) / math.log1p(max(1, top))
    return w * c / max(1, top)


def ocr_candidates(raw: str, idx: Index, occ: dict | None = None, site: str = "", month: int = 0, n: int = 3,
                   w: float | None = None, mode: str | None = None) -> list[dict]:
    """손글씨 판독 글자 → 종 사전에서 가까운 이름 후보(자모 편집거리) — 같은 자리·같은 철의 출현 건수로 순위를 다시 매긴다.
    점수 = 글자 닮음(1 - 거리/길이) + PRIOR_W × log(1+그 종 건수) / log(1+그곳 가장 흔한 종 건수). → [{name, key, dist, score, occ}]"""
    from core.cross_check import jamo, edit_distance
    t = norm_text(raw)
    if not t or re.search(r"[A-Za-z]", t):
        return []
    tj = jamo(t)
    lim = max(1, len(tj) // 3)
    seen: dict[str, dict] = {}
    if getattr(idx, "_jamo_names", None) is None:                 # 사전의 한글 이름 자모 — 한 번만(칸마다 2만 개를 다시 풀지 않게)
        names = [(t5[5], k) for k, t5 in idx.taxa.items()] + [(nm, idx.names[k][0]) for k, nm in idx.alias_of.items() if idx.names.get(k)]
        idx._jamo_names = [(jamo(norm_text(nm)), nm, key) for nm, key in names if nm]
    for nj, nm, key in idx._jamo_names:
        if not nj or abs(len(nj) - len(tj)) > lim:
            continue
        d = edit_distance(nj, tj)
        if d > lim:
            continue
        sim = 1 - d / max(len(nj), len(tj))
        if key not in seen or sim > seen[key]["sim"]:
            seen[key] = {"name": idx.taxa[key][5], "key": key, "dist": d, "sim": sim}
    if not seen:
        return []
    counts = {k: prior(occ or {}, k, site, month)[0] for k in seen}
    top = max(counts.values()) or 1
    for k, c in seen.items():
        c["occ"] = counts[k]
        c["score"] = round(c["sim"] + _prior_boost(counts[k], top, PRIOR_W if w is None else w, PRIOR_MODE if mode is None else mode), 4)
    out = sorted(seen.values(), key=lambda c: (-c["score"], c["dist"]))[:n]
    for c in out:
        c.pop("sim", None)
    return out


def fix_species_signals(signals: dict, fields: list[dict], idx: Index, occ: dict | None = None) -> int:
    """종이 원본의 칸 신호 — 종명 칸의 손글씨 판독을 종 사전 후보로 바로잡는다(원래 판독은 raw 에, 후보는 cands 에).
    판독 글자가 이미 사전의 이름이면 그대로 두고, 사전 이름으로 바꿀 때는 신뢰도를 원래 판독보다 높이지 않는다. → 바꾼 칸 수."""
    cells = (signals or {}).get("cells") or {}
    fixed = 0

    def one(sig: dict) -> None:
        nonlocal fixed
        raw = str(sig.get("ocr") or "").strip()
        if not raw or idx.resolve(raw):
            return
        cands = ocr_candidates(raw, idx, occ)
        if not cands:
            return
        sig["raw"] = raw
        sig["cands"] = [c["name"] for c in cands]
        if len(cands) > 1 and cands[0]["dist"] == cands[1]["dist"] and cands[0]["score"] - cands[1]["score"] < 0.02:
            return                                                   # 비김 — 고르지 않고 후보만(원래 판독 그대로)
        sig["ocr"] = cands[0]["name"]
        # 사전 이름으로 바꾼 판독은 추정 — 보내기를 막는 강한 불일치가 되지 않게 신뢰도를 기준 아래로(판독 교정 되먹임과 같은 규칙)
        sig["conf"] = round(min(float(sig.get("conf") or 0), CONF_STRONG - 0.01), 3)
        fixed += 1

    for f in fields:
        sig = cells.get(f.get("key"))
        if not isinstance(sig, dict):
            continue
        if f.get("type") == "table":
            cols = f.get("columns") or []
            sp_cols = {i for i, c in enumerate(cols) if (f.get("col_ctx") or {}).get(c) == "species"}
            for row in sig.get("cells") or []:
                for ci, csig in enumerate(row or []):
                    if ci in sp_cols and isinstance(csig, dict):
                        one(csig)
        elif f.get("ctx") == "species":
            one(sig)
    return fixed


def _jsize(x) -> int:
    return len(json.dumps(x, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _fit(items: list, room: int, kv: bool = False) -> int:
    """앞에서부터 room 바이트 안에 드는 개수 — JSON 배열(kv 면 객체의 [열쇠, 값])에 하나씩 더할 때 늘어나는 만큼(쉼표 포함)."""
    used = n = 0
    for it in items:
        used += (_jsize(it[0]) + 1 + _jsize(it[1]) if kv else _jsize(it)) + 1
        if used > room:
            break
        n += 1
    return n


def occ_for_web(occ: dict, keys: set, max_sites: int = 400) -> dict:
    """웹에 보낼 출현 기록 — 고른 분류군의 종만, 기록이 많은 자리부터. {자리: [[달, KTSN, 건수]]}"""
    sites = []
    for s, ms in (occ or {}).items():
        rows = sorted(([int(m), k, int(n)] for m, ks in ms.items() for k, n in ks.items() if k in keys), key=lambda r: -r[2])[:3000]
        if rows:
            sites.append((sum(r[2] for r in rows), s, rows))
    sites.sort(key=lambda x: -x[0])
    return {s: rows for _, s, rows in sites[:max_sites]}


def web_payload(nsl: dict, aliases: dict, groups: list[str], occ: dict | None = None) -> dict:
    """웹(입력 화면)에 보낼 종 사전 — 조사 분류군만. taxa: [KTSN, 국명, 학명, 계급(0 종·1 아종·2 변종·3 품종)], alias: [[이름, KTSN]]."""
    idx = Index(nsl, aliases, groups)
    if not idx.taxa:
        raise FormsError("고른 분류군에 해당하는 종이 없습니다.", 400)
    if len(idx.taxa) > MAX_WEB_TAXA:
        raise FormsError(f"고른 분류군의 종이 너무 많습니다({len(idx.taxa)}종 — {MAX_WEB_TAXA}종까지). 조사 분류군을 좁혀 주세요.", 400)
    taxa = [[t[0], t[5], t[2], RANKS.get(t[6], 0)] for t in idx.taxa.values()]
    items = [[str(a[0])[:80], str(a[1]), a[2] if len(a) > 2 else ""] for a in alias_order((aliases or {}).get("items") or [])
             if str(a[1]) in idx.taxa]
    alias = [a[:2] for a in items if not is_gbif(a)]
    for t in idx.taxa.values():                                   # 학명 모양 차이(아속 괄호)도 이명처럼
        plain = re.sub(r"\s*\([^)]*\)\s*", " ", t[2]).strip()
        if plain != t[2]:
            alias.append([plain, t[0]])
    alias = alias[:MAX_WEB_ALIAS]
    out = {"v": 2, "ver": nsl.get("ver", ""), "groups": list(groups), "taxa": taxa, "alias": alias}
    used = _jsize(out)
    if used > WEB_BUDGET:
        raise FormsError(f"고른 분류군의 종 사전이 웹 한도를 넘습니다({len(taxa)}종) — 조사 분류군을 좁혀 주세요.", 400)
    gb = [a[:2] for a in items if is_gbif(a)]                     # 한글 이름이 앞(alias_order)
    ko, sci = [a for a in gb if _HANGUL.search(a[0])], [a for a in gb if not _HANGUL.search(a[0])]
    n = min(_fit(ko, WEB_BUDGET - used), MAX_WEB_ALIAS - len(alias))
    alias += ko[:n]
    used = _jsize(out)
    o = occ_for_web(occ or {}, set(idx.taxa))                     # 출현 기록 — 기록이 많은 자리부터, 한도 안에서
    sites = list(o.items())
    n = _fit(sites, WEB_BUDGET - used - len(',"occ":{}'), kv=True)
    if n:
        out["occ"] = dict(sites[:n])
        used = _jsize(out)
    n = min(_fit(sci, WEB_BUDGET - used), MAX_WEB_ALIAS - len(alias))   # GBIF 학명 동의어는 남는 자리만큼(PC 대조·판독에는 모두 씀)
    alias += sci[:n]
    return out


# ---------------------------------------------------------------- GBIF 이명(학명 동의어 · 한글 이름)
# GBIF(세계생물다양성정보기구) 분류 체계(GBIF Backbone Taxonomy, CC BY 4.0)에 목록의 학명을 맞춰 보고, 그 분류군의 동의어와
# 한글 일반명(대개 Catalogue of Life)을 이명으로 가져온다. 열쇠 없이 쓰는 공개 API — 분류군마다 2~3번 묻는다.
GBIF_API = "https://api.gbif.org/v1"
GBIF_CITE = "GBIF Backbone Taxonomy(GBIF Secretariat, CC BY 4.0, https://doi.org/10.15468/39omei) · 한글 이름은 Catalogue of Life 등"
GBIF_KINGDOM = {g: "Animalia" for g in ("곤충류", "무척추동물류(곤충제외)", "어류", "조류", "미삭동물", "포유류", "파충류", "양서류")}
GBIF_KINGDOM.update({g: "Plantae" for g in ("관속식물류", "선태류", "녹조류", "홍조류", "윤조류")})
GBIF_KINGDOM.update({"균류": "Fungi", "지의류": "Fungi", "세균류": "Bacteria", "남조류": "Bacteria", "고세균류": "Archaea",
                     "돌말류": "Chromista", "와편모조류": "Chromista", "대롱편모조류": "Chromista"})   # 나머지(원생동물류 등)는 계를 따지지 않음
GBIF_RANK = {"species": "SPECIES", "subsp": "SUBSPECIES", "var": "VARIETY", "f": "FORM"}
_GBIF_SYN = ("SYNONYM", "HOMOTYPIC_SYNONYM", "HETEROTYPIC_SYNONYM")      # 일부만 옮겨 간 이름(PROPARTE)·잘못 쓴 이름(MISAPPLIED)은 뺀다


def load_gbif(root: Path) -> dict:
    """GBIF 에 물어 둔 답 — {"taxa": {KTSN: {"q": 물은 학명, "m": 맞춤 여부, "n": [[이름, "sci"|"ko"]]}}}. 다시 가져올 때 묻지 않는다."""
    d = _load_json(root / "gbif.json", lambda d: isinstance(d, dict) and isinstance(d.get("taxa"), dict))
    return d if d is not None else {"taxa": {}}


def save_gbif(root: Path, cache: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _atomic_write(root / "gbif.json", json.dumps({**cache, "made": _utc_now()}, ensure_ascii=False))


def _plain_sci(s) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", " ", str(s or ""))).strip()


def _gbif_pages(get, path: str, pages: int = 3) -> list[dict]:
    out: list[dict] = []
    for i in range(pages):
        d = get(f"{path}{'&' if '?' in path else '?'}limit=300&offset={i * 300}")
        out += d.get("results") or []
        if d.get("endOfRecords", True):
            break
    return out


def gbif_one(t: list, get) -> dict:
    """분류군 하나 → GBIF 에서 찾은 이명. 학명이 계급까지 그대로 맞을 때만(엉뚱한 계의 같은 학명·비슷한 철자는 버림)."""
    from urllib.parse import urlencode
    q, rank, kg = _plain_sci(t[2]), GBIF_RANK.get(t[6], "SPECIES"), GBIF_KINGDOM.get(t[1])
    m = get("/species/match?" + urlencode({"name": q, "rank": rank, "strict": "true", **({"kingdom": kg} if kg else {})}))
    if m.get("matchType") != "EXACT" or m.get("rank") != rank or (kg and m.get("kingdom") != kg) or not m.get("usageKey"):
        return {"q": q, "m": 0, "n": []}
    names: list[list[str]] = []
    if m.get("status") in ("ACCEPTED", "DOUBTFUL"):
        for r in _gbif_pages(get, f"/species/{m['usageKey']}/synonyms"):
            if r.get("taxonomicStatus") in _GBIF_SYN and r.get("canonicalName"):
                names.append([r["canonicalName"], "sci"])
        for r in _gbif_pages(get, f"/species/{m['usageKey']}/vernacularNames"):
            v = re.sub(r"\s+", " ", str(r.get("vernacularName") or "")).strip()
            if r.get("language") == "kor" and _HANGUL.search(v) and len(v) <= 40:
                names.append([v, "ko"])
    elif m.get("status") in _GBIF_SYN and m.get("acceptedUsageKey"):   # 목록의 학명이 GBIF 에서는 동의어 — GBIF 의 정명을 이명으로
        a = get(f"/species/{m['acceptedUsageKey']}")
        if a.get("canonicalName"):
            names.append([a["canonicalName"], "sci"])
    seen, uniq = set(), []
    for nm, kind in names:
        if (nm, kind) not in seen:
            seen.add((nm, kind))
            uniq.append([nm, kind])
    return {"q": q, "m": 1, "n": uniq}


def gbif_fetch(taxa: list, get, cache: dict, progress=None, workers: int = 10) -> tuple[int, int]:
    """분류군마다 GBIF 에 묻는다(물어 둔 답이 없거나 학명이 바뀐 것만) → (물은 수, 실패 수). cache["taxa"] 를 채운다.
    잇달아 30번 실패하면(인터넷이 끊김 등) 멈춘다."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    got = cache.setdefault("taxa", {})
    todo = [t for t in taxa if (got.get(t[0]) or {}).get("q") != _plain_sci(t[2])]
    failed = streak = done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(gbif_one, t, get): t for t in todo}
        for fu in as_completed(futs):
            done += 1
            try:
                got[futs[fu][0]] = fu.result()
                streak = 0
            except Exception:  # noqa: BLE001 — 한 분류군의 실패는 다음에 다시 묻는다
                failed += 1
                streak += 1
                if streak >= 30:
                    for f in futs:
                        f.cancel()
                    raise FormsError(f"GBIF 에 연결하지 못했습니다(잇달아 {streak}번 실패) — 인터넷 연결을 확인하세요. "
                                     f"물어 둔 {done - failed}종은 저장했습니다.", 502) from None
            if progress:
                progress(done, len(todo))
    return len(todo), failed


def gbif_items(nsl: dict, cache: dict) -> list[list[str]]:
    """물어 둔 GBIF 답(모든 분류군) → [[이름, KTSN, 'GBIF'|'GBIF 국명']]. 목록의 정명과 같은 글자, 지금 학명으로 물은 답이
    아닌 것은 빼고, 여러 분류군에 걸린 이름은 종과 그 아종·변종 사이일 때만 종에 잇는다(다른 종끼리 겹치면 버림)."""
    taxa = {t[0]: t for t in nsl["taxa"]}
    accepted = {norm_text(t[5]) for t in nsl["taxa"]} | {sci_key(t[2]) for t in nsl["taxa"]}
    cand: dict[str, dict[str, list[str]]] = {}
    got = cache.get("taxa", {})
    for k in sorted(got):
        e = got[k] or {}
        if k not in taxa or e.get("q") != _plain_sci(taxa[k][2]):
            continue
        for nm, kind in e.get("n") or []:
            nk = sci_key(nm) if kind == "sci" else norm_text(nm)
            if kind == "ko" and nm[-1:] in "속과목" and norm_text(nm[:-1]) in accepted:
                continue                                         # '물총새속' — 속·과·목 이름은 종의 이명이 아니다
            if nk and nk not in accepted:
                cand.setdefault(nk, {}).setdefault(k, [nm, kind])
    out = []
    for d in cand.values():
        ks = list(d)
        if len(ks) > 1:
            sp = [k for k in ks if taxa[k][6] == "species"]
            if len(sp) != 1 or any(sci_key(taxa[k][7]) != sci_key(taxa[sp[0]][2]) for k in ks if k != sp[0]):
                continue
            ks = sp
        nm, kind = d[ks[0]]
        out.append([nm[:80], ks[0], "GBIF 국명" if kind == "ko" else "GBIF"])
    return out
