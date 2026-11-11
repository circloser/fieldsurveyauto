"""현장 맥락(위치·조사구역·시각·기상·조사자) — 특허 기술설명자료 12절.

양식 정의의 항목마다 '맥락 출처'(ctx)를 정한다(라벨로 자동). 현장에서 바로 쓸 때는 휴대전화가 그 출처의 값을 칸에 채우고,
종이를 옮겨 적을 때는 같은 출처로 옮겨 적은 값을 검증한다(입력 화면 worker/ctx_core.js — 같은 규칙, tests/ctx_vectors.json).

  ctx         채우기(현장)                          검증(옮겨 적기·현장 모두)
  zone        기기 위치가 든 조사구역 이름           좌표가 그 구역 밖이면 경고 + 한 자리 고친 좌표 후보
  zone_code   그 구역 코드                           -
  lat·lon·coord 기기 위치(종이 표기: 도·분·초 또는 십진수) 한국 범위·구역 안
  date·time   오늘 · 지금(기록을 시작할 때)          미래 날짜
  weather·temp 위치·시각의 기상 관측(Open-Meteo)을 양식의 날씨 선택지로   그날 그 시각 관측과 다르면 확인
  surveyor·org·license 조사자 링크의 서명 토큰 프로필(잠금)   서버가 서명을 검증해 보낸 사람을 인증
  approver    PC 담당자의 승인(이름·날짜)            승인 뒤 값이 바뀌면 승인 무효
  species·sci 종 목록(국가생물종목록 등)에서 고르기 · 학명 자동   목록에 없는 종명 → 비슷한 이름 후보
조사구역 파일: GeoJSON(다각형·여러 다각형·선 + 완충 폭·점 + 반경) 또는 KML. 좌표는 [위도, 경도]로 바꿔 둔다.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
import defusedxml.ElementTree as ET   # 외부 엔티티·XML 폭탄 방지(KML 등 올린 파일을 읽으므로)

from core.cross_check import jamo, jamo_dist, norm_text

# ------------------------------------------------------------------ 맥락 출처 자동 지정(라벨)

_RULES = [  # (출처, 라벨 정규식, 허용 유형)
    ("zone_code", r"(구역|지점|구간|조사\s*지)\s*(코드|번호|ID)", ("text", "number")),
    ("zone", r"조사\s*(지역|구역|지점|장소|구간)|지점\s*명|구간\s*명|조사지\b|^지점$|^장소$", ("text", "choice")),
    ("lat", r"위도|latitude|^lat$", ("text", "number")),
    ("lon", r"경도|longitude|^(lon|lng)$", ("text", "number")),
    ("coord", r"좌표|경위도|GPS|^위치$", ("text",)),
    ("date", r"조사\s*(일자|일시|날짜|일)$|^(일자|날짜)$", ("date", "datetime")),
    ("time", r"(시작|조사)\s*(시각|시간)$", ("time", "datetime")),
    ("weather", r"날씨|기상\s*(상태|상황)?$|^기상$|일기|천기", ("choice", "text")),
    ("temp", r"기온|온도", ("number", "text")),
    ("surveyor", r"^(조사\s*(자|원)|작성자|기록자)\s*(\d+|이름|성명|명|\(.*\))?$", ("text",)),   # '조사자 소속'·'조사 자료'는 아님
    ("org", r"^(조사\s*기관|(조사자\s*)?소속(\s*기관)?|기관\s*명|기관)\s*(\(.*\))?$", ("text",)),
    ("license", r"자격\s*(번호|증)", ("text",)),
    ("approver", r"확인자|검토자|승인자|감독자", ("text",)),
    ("species", r"종\s*명|국\s*명|수\s*종|species|^종$", ("text",)),
    ("sci", r"학\s*명|scientific", ("text",)),
]


def detect_ctx(label: str, ftype: str) -> str | None:
    t = unicodedata.normalize("NFKC", str(label or "")).strip()
    t = re.sub(r"^P\d+_", "", t)
    for ctx, pat, types in _RULES:
        if ftype in types and re.search(pat, t, re.I):
            return ctx
    return None


def annotate(definition: dict) -> dict:
    """양식 정의 항목에 ctx(맥락 출처), 표 열에 col_ctx 를 붙인다(이미 정한 값은 그대로). 좌표 칸은 표기 형식(ctx_fmt)."""
    for f in definition.get("fields", []):
        if f.get("type") == "table":
            cc = dict(f.get("col_ctx") or {})
            for c in f.get("columns") or []:
                k = detect_ctx(c, "text")
                if k in ("species", "sci") and c not in cc:
                    cc[c] = k
            if cc:
                f["col_ctx"] = cc
            continue
        if "ctx" not in f:
            k = detect_ctx(f.get("label") or f.get("key"), f.get("type") or "text")
            if k:
                f["ctx"] = k
        if f.get("ctx") in ("lat", "lon", "coord") and "ctx_fmt" not in f:
            hint = " ".join(str(f.get(x) or "") for x in ("label", "key", "hint", "unit", "group"))
            f["ctx_fmt"] = "dms" if re.search(r"DMS|도\s*분\s*초|°", hint, re.I) else "dec"
    # 조사자 링크로 잠글 칸 — 역할마다 하나(양식 순서의 첫 칸). 웹(서버 강제)과 입력 화면이 이 값을 함께 쓴다
    if "locks" not in definition:
        locks = {}
        for f in definition.get("fields", []):
            r = f.get("ctx")
            if r in ("surveyor", "org", "license") and r not in locks:
                locks[r] = f["key"]
        if locks:
            definition["locks"] = locks
    return definition


# ------------------------------------------------------------------ 좌표

def parse_coord(s, kind: str = "") -> float | None:
    """'37.30039' · '37° 18' 01.4"' · '37 18 1.4' · 'N37°18′01.4″' · '37도 18분 01.4초' → 십진수. 못 읽으면 None."""
    if isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        return float(s)
    t = unicodedata.normalize("NFKC", str(s or "")).strip()
    if not t:
        return None
    neg = bool(re.search(r"[SsWw]|남위|서경", t)) or t.lstrip().startswith("-")
    nums = re.findall(r"\d+(?:\.\d+)?", t)
    if not nums or len(nums) > 3:
        return None
    v = [float(x) for x in nums]
    if len(v) >= 2 and v[1] >= 60 or len(v) == 3 and v[2] >= 60:
        return None
    val = v[0] + (v[1] / 60 if len(v) > 1 else 0) + (v[2] / 3600 if len(v) > 2 else 0)
    lim = 90 if kind == "lat" else 180
    if val > lim:
        return None
    return -val if neg else val


def fmt_coord(v: float, fmt: str = "dec") -> str:
    """종이 표기로 — dms: 37° 18' 01.4"  · dec: 37.300389"""
    if fmt != "dms":
        return f"{v:.6f}"
    a = abs(v)
    d = int(a)
    m = int((a - d) * 60)
    s = math.floor((((a - d) * 60 - m) * 60) * 10 + 0.5) / 10     # 반올림(입력 화면 ctxFmt 와 같게)
    if s >= 60:
        s, m = 0.0, m + 1
    if m >= 60:
        m, d = 0, d + 1
    return f"{'-' if v < 0 else ''}{d}° {m:02d}' {s:04.1f}\""


def in_korea(lat, lon) -> bool:
    return lat is not None and lon is not None and 33.0 <= lat <= 38.9 and 124.5 <= lon <= 132.0


# ------------------------------------------------------------------ 조사구역

def _xy(lat, lon, lat0, lon0):
    return ((lon - lon0) * math.cos(math.radians(lat0)) * 111320.0, (lat - lat0) * 110540.0)


def _seg_dist(p, a, b) -> float:
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _pip(lat, lon, ring) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        yi, xi = ring[i]
        yj, xj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-30) + xi:
            inside = not inside
        j = i
    return inside


def zone_state(lat: float, lon: float, acc: float, z: dict) -> tuple[str, float]:
    """구역과 위치(정확도 원 반지름 acc m)의 관계 → ('in'|'edge'|'out', 경계까지 거리 m — 안이면 음수)."""
    p = (0.0, 0.0)
    acc = max(0.0, float(acc or 0))
    if z.get("kind") == "poly":
        inside = False
        d = math.inf
        for poly in z.get("polys") or []:
            if poly and _pip(lat, lon, poly[0]) and not any(_pip(lat, lon, h) for h in poly[1:]):
                inside = True
            for ring in poly:
                for i in range(len(ring)):
                    a, b = ring[i - 1], ring[i]
                    d = min(d, _seg_dist(p, _xy(a[0], a[1], lat, lon), _xy(b[0], b[1], lat, lon)))
        sd = -d if inside else d
    elif z.get("kind") == "line":
        pts = z.get("line") or []
        d = min((_seg_dist(p, _xy(a[0], a[1], lat, lon), _xy(b[0], b[1], lat, lon)) for a, b in zip(pts, pts[1:])), default=math.inf)
        sd = d - float(z.get("buf") or 50)
    else:
        c = z.get("pt") or [0, 0]
        sd = math.hypot(*_xy(c[0], c[1], lat, lon)) - float(z.get("buf") or 100)
    state = "edge" if abs(sd) <= acc else ("in" if sd < 0 else "out")
    return state, round(sd, 1)


def zone_of(lat: float, lon: float, acc: float, zones: list[dict]) -> list[dict]:
    """위치가 들어가거나 경계에 걸친 구역들(안 → 경계, 가까운 순)."""
    out = []
    for z in zones:
        st, d = zone_state(lat, lon, acc, z)
        if st != "out":
            out.append({"zone": z, "state": st, "d": d})
    out.sort(key=lambda r: (r["state"] != "in", r["d"]))
    return out


def find_zone(name, zones: list[dict]) -> dict | None:
    """이름(또는 코드)으로 구역 — 자모 하나 차이까지."""
    t = norm_text(name)
    if not t:
        return None
    best = None
    for z in zones:
        for cand in (z.get("name"), z.get("code")):
            c = norm_text(cand)
            if not c:
                continue
            if c == t:
                return z
            d = jamo_dist(c, t)
            if d <= 1 and (best is None or d < best[0]):
                best = (d, z)
    return best[1] if best else None


def _variants(s: str):
    """한 자리 바꾸기·이웃 두 자리 자리 바꿈 — (바꾼 글, 이유)."""
    for i, ch in enumerate(s):
        if ch.isdigit():
            for dgt in "0123456789":
                if dgt != ch:
                    yield s[:i] + dgt + s[i + 1:], f"{i + 1}째 자리 {ch}→{dgt}"
    for i in range(len(s) - 1):
        if s[i].isdigit() and s[i + 1].isdigit() and s[i] != s[i + 1]:
            yield s[:i] + s[i + 1] + s[i] + s[i + 2:], f"{s[i]}{s[i + 1]} 자리 바꿈"


def fix_candidates(lat_s: str, lon_s: str, zone: dict, limit: int = 3) -> list[dict]:
    """구역 밖 좌표 → 구역 안에 드는 고친 좌표 후보(한 자리 바꾸기·자리 바꿈·위도↔경도 바꿈). 구역 가운데에 가까운 순."""
    out: list[dict] = []
    seen: set = set()

    def ok(a, b, why):
        la, lo = parse_coord(a, "lat"), parse_coord(b, "lon")
        if la is None or lo is None or (a, b) in seen:
            return
        seen.add((a, b))
        st, d = zone_state(la, lo, 0, zone)
        if st != "out":
            out.append({"lat": a, "lon": b, "why": why, "d": d})

    ok(str(lon_s), str(lat_s), "위도·경도 바꿈")
    for v, why in _variants(str(lat_s)):
        ok(v, str(lon_s), "위도 " + why)
    for v, why in _variants(str(lon_s)):
        ok(str(lat_s), v, "경도 " + why)
    out.sort(key=lambda r: r["d"])
    return out[:limit]


def _simplify(pts: list, tol: float) -> list:
    """더글러스-포이커(도 단위) — 꼭짓점이 많은 구역 파일을 휴대전화에 실어 보낼 만큼 줄인다."""
    if len(pts) < 5:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = pts[a][1], pts[a][0]
        bx, by = pts[b][1], pts[b][0]
        best, bi = -1.0, -1
        for i in range(a + 1, b):
            d = _seg_dist((pts[i][1], pts[i][0]), (ax, ay), (bx, by))
            if d > best:
                best, bi = d, i
        if best > tol and bi > 0:
            keep[bi] = True
            stack += [(a, bi), (bi, b)]
    return [p for p, k in zip(pts, keep) if k]


def _prop(props: dict, *names) -> str:
    low = {str(k).lower(): v for k, v in (props or {}).items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, ""):
            return str(v).strip()[:60]
    return ""


def _ll(c) -> list[float]:
    return [round(float(c[1]), 6), round(float(c[0]), 6)]


def load_zones(data: bytes, name: str = "") -> list[dict]:
    """조사구역 파일(GeoJSON·KML) → [{name, code, kind: poly|line|point, polys|line|pt, buf}]."""
    text = data.decode("utf-8-sig", errors="replace")
    zones: list[dict] = []
    if name.lower().endswith(".kml") or text.lstrip().startswith("<"):
        root = ET.fromstring(text)
        ns = {"k": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {}
        q = (lambda t: f"k:{t}") if ns else (lambda t: t)
        for i, pm in enumerate(root.iter(("{%s}" % ns["k"] if ns else "") + "Placemark")):
            nm = (pm.findtext(q("name"), default="", namespaces=ns) or f"구역 {i + 1}").strip()[:60]
            coords = lambda el: [_ll([float(x) for x in c.split(",")[:2]]) for c in (el.text or "").split() if "," in c]  # noqa: E731
            polys = []
            for pg in pm.iter(("{%s}" % ns["k"] if ns else "") + "Polygon"):
                rings = [coords(c) for c in pg.iter(("{%s}" % ns["k"] if ns else "") + "coordinates")]
                if rings and len(rings[0]) >= 3:
                    polys.append(rings)
            if polys:
                zones.append({"name": nm, "code": "", "kind": "poly", "polys": polys})
                continue
            for ls in pm.iter(("{%s}" % ns["k"] if ns else "") + "LineString"):
                pts = coords(ls.find(q("coordinates"), ns))
                if len(pts) >= 2:
                    zones.append({"name": nm, "code": "", "kind": "line", "line": pts, "buf": 50.0})
            for pt in pm.iter(("{%s}" % ns["k"] if ns else "") + "Point"):
                pts = coords(pt.find(q("coordinates"), ns))
                if pts:
                    zones.append({"name": nm, "code": "", "kind": "point", "pt": pts[0], "buf": 100.0})
    else:
        gj = json.loads(text)
        feats = gj.get("features") if gj.get("type") == "FeatureCollection" else [gj if gj.get("type") == "Feature" else {"type": "Feature", "geometry": gj, "properties": {}}]
        for i, ft in enumerate(feats or []):
            g = ft.get("geometry") or {}
            pr = ft.get("properties") or {}
            nm = _prop(pr, "name", "이름", "구역명", "지점명", "구간명", "NAME", "title") or f"구역 {i + 1}"
            code = _prop(pr, "code", "코드", "id", "구역코드", "지점코드")
            buf = pr.get("buffer") or pr.get("buffer_m") or pr.get("폭") or pr.get("radius") or pr.get("반경")
            t, c = g.get("type"), g.get("coordinates")
            if t == "Polygon":
                zones.append({"name": nm, "code": code, "kind": "poly", "polys": [[[_ll(p) for p in ring] for ring in c]]})
            elif t == "MultiPolygon":
                zones.append({"name": nm, "code": code, "kind": "poly", "polys": [[[_ll(p) for p in ring] for ring in poly] for poly in c]})
            elif t in ("LineString", "MultiLineString"):
                lines = [c] if t == "LineString" else c
                for ln in lines:
                    zones.append({"name": nm, "code": code, "kind": "line", "line": [_ll(p) for p in ln], "buf": float(buf or 50)})
            elif t == "Point":
                zones.append({"name": nm, "code": code, "kind": "point", "pt": _ll(c), "buf": float(buf or 100)})
    if not zones:
        raise ValueError("조사구역을 찾지 못했습니다 — 다각형·선·점이 든 GeoJSON 또는 KML 파일인지 확인하세요.")
    n = sum(len(r) for z in zones for p in z.get("polys", []) for r in p) + sum(len(z.get("line", [])) for z in zones)
    tol = 0.0 if n <= 8000 else 0.00002 * (n / 8000)
    if tol:
        for z in zones:
            if z["kind"] == "poly":
                z["polys"] = [[_simplify(r, tol) for r in p] for p in z["polys"]]
            elif z["kind"] == "line":
                z["line"] = _simplify(z["line"], tol)
    return zones


# ------------------------------------------------------------------ 기상(Open-Meteo WMO 날씨 부호 → 양식 선택지)

_WMO = [((0,), "맑음"), ((1, 2), "구름조금"), ((3,), "흐림"), ((45, 48), "안개"), ((51, 53, 55, 56, 57), "이슬비"),
        ((61, 63, 65, 66, 67, 80, 81, 82), "비"), ((71, 73, 75, 77, 85, 86), "눈"), ((95, 96, 99), "뇌우")]
_SYN = {"맑음": ["맑음", "쾌청", "청명", "맑"], "구름조금": ["구름조금", "구름 조금", "대체로맑음", "구름", "맑음"],
        "흐림": ["흐림", "구름많음", "흐리", "흐"], "안개": ["안개", "연무", "흐림"], "이슬비": ["이슬비", "비", "강우"],
        "비": ["비", "강우", "소나기", "우천"], "눈": ["눈", "강설"], "뇌우": ["뇌우", "천둥", "비"]}


def wmo_kind(code) -> str:
    try:
        c = int(code)
    except (TypeError, ValueError):
        return ""
    return next((k for codes, k in _WMO if c in codes), "")


def weather_option(code, options: list[str]) -> str:
    """기상 부호 → 양식의 날씨 선택지(없으면 ''). 선택지 글자에 동의어가 들어 있으면 그것."""
    kind = wmo_kind(code)
    if not kind:
        return ""
    for syn in _SYN.get(kind, [kind]):
        for o in options or []:
            if norm_text(o) == norm_text(syn):
                return o
    for syn in _SYN.get(kind, [kind]):
        for o in options or []:
            if norm_text(syn) and norm_text(syn) in norm_text(o):
                return o
    return ""


def weather_conflict(typed: str, code, precip_mm) -> str:
    """옮겨 적은 날씨가 관측과 맞지 않으면 이유(맑음인데 비 1mm 이상, 비인데 강수 0·맑음 부호)."""
    t = norm_text(typed)
    if not t:
        return ""
    kind = wmo_kind(code)
    p = float(precip_mm or 0)
    dry = any(norm_text(s) in t for s in ("맑음", "쾌청", "구름조금", "흐림"))
    wet = any(norm_text(s) in t for s in ("비", "눈", "소나기", "뇌우", "강우"))
    if dry and not wet and (p >= 1.0 or kind in ("비", "눈", "뇌우")):
        return f"관측: {kind or '강수'} · 강수 {p:g}mm"
    if wet and not dry and p == 0 and kind in ("맑음", "구름조금"):
        return f"관측: {kind} · 강수 0mm"
    return ""


__all__ = ["detect_ctx", "annotate", "parse_coord", "fmt_coord", "in_korea", "zone_state", "zone_of", "find_zone",
           "fix_candidates", "load_zones", "wmo_kind", "weather_option", "weather_conflict", "jamo"]
