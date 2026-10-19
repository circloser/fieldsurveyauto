"""현장 맥락(core/context) — 맥락 출처 자동 지정·좌표·조사구역·교정 후보·날씨 선택지, 입력 화면(worker/ctx_core.js)과 같은 답."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from core import context as cx

ROOT = Path(__file__).resolve().parents[1]
# 가상의 조사구역(지어낸 자리) — 하천 하류 습지(다각형), 상류 구간(중심선 + 완충 60m), 관찰 지점(점 + 반경 80m)
WETLAND = {"name": "가온천 하류 습지", "code": "GO-01", "kind": "poly",
           "polys": [[[[37.3000, 127.1000], [37.3000, 127.1100], [37.3080, 127.1100], [37.3080, 127.1000], [37.3000, 127.1000]]]]}
UPPER = {"name": "가온천 상류 구간", "code": "GO-02", "kind": "line", "line": [[37.3300, 127.1200], [37.3400, 127.1300]], "buf": 60}
SPOT = {"name": "관찰 지점 3", "code": "P3", "kind": "point", "pt": [37.2900, 127.0900], "buf": 80}
ZONES = [WETLAND, UPPER, SPOT]


def test_detect_ctx_from_labels():
    d = {"fields": [{"key": "조사지역", "label": "조사지역", "type": "text"}, {"key": "위도", "label": "위도", "type": "text"},
                    {"key": "경도", "label": "경도(DMS)", "type": "text"}, {"key": "날씨", "label": "날씨", "type": "choice", "options": ["맑음", "흐림", "비"]},
                    {"key": "조사자", "label": "조사자 1", "type": "text"}, {"key": "조사기관", "label": "조사기관", "type": "text"},
                    {"key": "확인자", "label": "확인자", "type": "text"}, {"key": "조사일자", "label": "조사일자", "type": "date"},
                    {"key": "시작 시각", "label": "시작 시각", "type": "time"}, {"key": "기온", "label": "기온", "type": "number"},
                    {"key": "관찰", "label": "관찰 기록", "type": "table", "columns": ["종명", "학명", "개체수"]},
                    {"key": "특이사항", "label": "특이사항", "type": "text"}]}
    cx.annotate(d)
    got = {f["key"]: f.get("ctx") for f in d["fields"]}
    assert got == {"조사지역": "zone", "위도": "lat", "경도": "lon", "날씨": "weather", "조사자": "surveyor", "조사기관": "org",
                   "확인자": "approver", "조사일자": "date", "시작 시각": "time", "기온": "temp", "관찰": None, "특이사항": None}
    by = {f["key"]: f for f in d["fields"]}
    assert by["경도"]["ctx_fmt"] == "dms" and by["위도"]["ctx_fmt"] == "dec"
    assert by["관찰"]["col_ctx"] == {"종명": "species", "학명": "sci"}
    assert d["locks"] == {"surveyor": "조사자", "org": "조사기관"}                 # 조사자 링크로 잠글 칸(역할마다 하나)
    for lab, want in [("조사자 소속", "org"), ("조사 인원", None), ("조사 자료", None), ("조사자명", "surveyor"), ("조사원 2", "surveyor")]:
        assert cx.detect_ctx(lab, "text") == want, lab


def test_coords_parse_and_format():
    assert cx.parse_coord("37° 18' 01.4\"", "lat") == pytest.approx(37.300389, abs=1e-6)
    assert cx.parse_coord("127도 06분 21.5초", "lon") == pytest.approx(127.105972, abs=1e-6)
    assert cx.parse_coord("37.30039") == pytest.approx(37.30039)
    assert cx.parse_coord("S33 52 10") < 0 and cx.parse_coord("37 61 0") is None and cx.parse_coord("abc") is None
    assert cx.parse_coord("95", "lat") is None
    assert cx.fmt_coord(37.300389, "dms") == "37° 18' 01.4\"" and cx.fmt_coord(37.300389) == "37.300389"
    assert cx.fmt_coord(127.999999, "dms") == "128° 00' 00.0\""
    assert cx.in_korea(37.3, 127.1) and not cx.in_korea(37.3, 117.1)


def test_zone_states_and_lookup():
    assert cx.zone_state(37.3040, 127.1050, 10, WETLAND)[0] == "in"
    st, d = cx.zone_state(37.3001, 127.1050, 30, WETLAND)          # 남쪽 경계에서 약 11m 안 — 정확도 30m 면 경계
    assert st == "edge" and -15 < d < 0
    assert cx.zone_state(37.2950, 127.1050, 10, WETLAND)[0] == "out"
    assert cx.zone_state(37.3350, 127.1250, 5, UPPER)[0] == "in"    # 중심선 위
    assert cx.zone_state(37.3350, 127.1270, 5, UPPER)[0] == "out"   # 중심선에서 약 125m
    assert cx.zone_state(37.2905, 127.0900, 5, SPOT)[0] == "in"
    assert [r["zone"]["code"] for r in cx.zone_of(37.3040, 127.1050, 10, ZONES)] == ["GO-01"]
    assert cx.find_zone("가온천하류습지", ZONES) is WETLAND and cx.find_zone("GO-02", ZONES) is UPPER
    assert cx.find_zone("가운천 하류 습지", ZONES) is WETLAND and cx.find_zone("다른 곳", ZONES) is None


def test_fix_candidates_one_digit_and_swap():
    # 옮겨 적다 경도 한 자리를 틀림(127.1050 → 127.7050): 구역 밖 → '7→1' 후보가 구역 안
    c = cx.fix_candidates("37.3040", "127.7050", WETLAND)
    assert c and c[0]["lon"] == "127.1050" and "경도" in c[0]["why"]
    # 위도·경도를 바꿔 적음
    c2 = cx.fix_candidates("127.1050", "37.3040", WETLAND)
    assert c2[0] == {"lat": "37.3040", "lon": "127.1050", "why": "위도·경도 바꿈", "d": c2[0]["d"]}
    # 도·분·초에서 자리 바꿈(18′ → 81′ 은 읽을 수 없으니 분 01 ↔ 10 같은 경우)
    lat_dms = cx.fmt_coord(37.3040, "dms")                         # 37° 18' 14.4"
    bad = lat_dms.replace("14.4", "41.4")
    assert cx.zone_state(cx.parse_coord(bad, "lat"), 127.105, 0, WETLAND)[0] == "out"
    assert any(x["lat"] == lat_dms for x in cx.fix_candidates(bad, "127.1050", WETLAND, limit=10))


def test_load_zones_geojson_and_kml():
    gj = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"이름": "습지", "코드": "W1"},
         "geometry": {"type": "Polygon", "coordinates": [[[127.1, 37.3], [127.11, 37.3], [127.11, 37.308], [127.1, 37.308], [127.1, 37.3]]]}},
        {"type": "Feature", "properties": {"name": "상류", "buffer_m": 40}, "geometry": {"type": "LineString", "coordinates": [[127.12, 37.33], [127.13, 37.34]]}},
        {"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": [127.09, 37.29]}}]}
    z = cx.load_zones(json.dumps(gj, ensure_ascii=False).encode("utf-8"), "zones.geojson")
    assert [(x["name"], x["code"], x["kind"]) for x in z] == [("습지", "W1", "poly"), ("상류", "", "line"), ("구역 3", "", "point")]
    assert z[0]["polys"][0][0][0] == [37.3, 127.1] and z[1]["buf"] == 40.0
    kml = ('<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark><name>습지 B</name><Polygon>'
           '<outerBoundaryIs><LinearRing><coordinates>127.1,37.3 127.11,37.3 127.11,37.308 127.1,37.3</coordinates></LinearRing>'
           '</outerBoundaryIs></Polygon></Placemark></Document></kml>')
    zk = cx.load_zones(kml.encode("utf-8"), "a.kml")
    assert zk[0]["name"] == "습지 B" and zk[0]["kind"] == "poly" and len(zk[0]["polys"][0][0]) == 4
    with pytest.raises(ValueError):
        cx.load_zones(b'{"type": "FeatureCollection", "features": []}', "x.geojson")


def test_weather_mapping():
    opts = ["맑음", "흐림", "비", "눈", "기타"]
    assert cx.weather_option(0, opts) == "맑음" and cx.weather_option(2, opts) == "맑음" and cx.weather_option(3, opts) == "흐림"
    assert cx.weather_option(61, opts) == "비" and cx.weather_option(53, opts) == "비" and cx.weather_option(73, opts) == "눈"
    assert cx.weather_option(2, ["맑음", "구름조금", "흐림"]) == "구름조금" and cx.weather_option(45, ["맑음", "비"]) == ""
    assert cx.weather_conflict("맑음", 61, 2.4) == "관측: 비 · 강수 2.4mm"
    assert cx.weather_conflict("비", 0, 0) == "관측: 맑음 · 강수 0mm" and cx.weather_conflict("흐림", 3, 0) == ""


def _vectors():
    V = []
    for s in ["37° 18' 01.4\"", "127도 06분 21.5초", "37.30039", "S33 52 10", "37 61 0", "abc", "95", "", "N37°18′01.4″", "-36.5"]:
        V.append({"f": "parse", "a": [s, "lat"]})
    for v in [37.300389, 127.999999, -36.5, 33.0, 127.10597]:
        V.append({"f": "fmt", "a": [v, "dms"]}); V.append({"f": "fmt", "a": [v, "dec"]})
    for lat, lon, acc in [(37.304, 127.105, 10), (37.3001, 127.105, 30), (37.295, 127.105, 10), (37.335, 127.125, 5), (37.335, 127.127, 5), (37.2905, 127.09, 5)]:
        for z in ZONES:
            V.append({"f": "state", "a": [lat, lon, acc, z]})
    for a, b in [("37.3040", "127.7050"), ("127.1050", "37.3040"), ("37° 18' 41.4\"", "127.1050"), ("37.3940", "127.1050")]:
        V.append({"f": "fix", "a": [a, b, WETLAND, 5]})
    for n in ["가온천하류습지", "GO-02", "가운천 하류 습지", "다른 곳"]:
        V.append({"f": "find", "a": [n, ZONES]})
    for code in [0, 2, 3, 45, 53, 61, 73, 95, "x"]:
        V.append({"f": "wopt", "a": [code, ["맑음", "흐림", "비", "눈", "기타"]]})
    for t, c, p in [("맑음", 61, 2.4), ("비", 0, 0), ("흐림", 3, 0), ("맑음 후 비", 61, 3), ("", 61, 3), ("맑음", 0, 1.2)]:
        V.append({"f": "wcon", "a": [t, c, p]})
    return V


def _py(v):
    f, a = v["f"], v["a"]
    if f == "parse":
        return cx.parse_coord(*a)
    if f == "fmt":
        return cx.fmt_coord(*a)
    if f == "state":
        return list(cx.zone_state(*a))
    if f == "fix":
        return cx.fix_candidates(*a[:3], limit=a[3])
    if f == "find":
        z = cx.find_zone(*a)
        return z["code"] if z else None
    if f == "wopt":
        return cx.weather_option(*a)
    return cx.weather_conflict(*a)


def test_js_context_rules_match_python(tmp_path):
    node = shutil.which("node")
    w = ROOT.parent / "worker"
    if not node or not (w / "ctx_core.js").exists():
        pytest.skip("node 또는 worker/ctx_core.js 없음")
    V = _vectors()
    vf = tmp_path / "ctx_vectors.json"
    vf.write_text(json.dumps(V, ensure_ascii=False), encoding="utf-8")
    script = ("import { XV_CORE } from " + json.dumps((w / "xv_core.js").as_uri()) + ";"
              "import { CTX_CORE } from " + json.dumps((w / "ctx_core.js").as_uri()) + ";"
              "import { readFileSync } from 'node:fs';"
              "const F = new Function(XV_CORE + CTX_CORE + '; return {ctxParse, ctxFmt, ctxState, ctxFix, ctxFind, ctxWeatherOpt, ctxWeatherConflict};')();"
              "const V = JSON.parse(readFileSync(process.argv[1], 'utf8'));"
              "const out = V.map((v) => { const a = v.a; switch (v.f) {"
              " case 'parse': return F.ctxParse(...a); case 'fmt': return F.ctxFmt(...a); case 'state': return F.ctxState(...a);"
              " case 'fix': return F.ctxFix(...a); case 'find': { const z = F.ctxFind(...a); return z ? z.code : null; }"
              " case 'wopt': return F.ctxWeatherOpt(...a); default: return F.ctxWeatherConflict(...a); } });"
              "process.stdout.write(JSON.stringify(out));")
    r = subprocess.run([node, "--input-type=module", "-e", script, str(vf)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)

    def same(a, b):
        if isinstance(a, float) or isinstance(b, float):
            return a is not None and b is not None and abs(a - b) < 0.11
        if isinstance(a, list) and isinstance(b, list):
            return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
        return a == b
    diff = [(v, g, _py(v)) for v, g in zip(V, got) if not same(g, _py(v))]
    assert not diff, diff[:4]
