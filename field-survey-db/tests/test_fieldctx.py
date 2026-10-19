"""현장 맥락 PC 쪽(core/fieldctx) — 조사자 링크 서명, 종 목록 읽기, 조사구역 올리기, 확인자 승인·무효."""
from __future__ import annotations

import io
import json
import time

import pytest

from core import fieldctx, forms
from tests.test_forms import BOXES


class Cloud:
    origin = "http://web.test"

    def __init__(self):
        self.zones = self.species = None
        self.revoked = []

    def create(self, definition):
        return {"id": "fctx01", "write_key": "w" * 16, "admin_key": "A" * 32, "share_url": f"{self.origin}/f/fctx01?k={'w' * 16}"}

    def put_page(self, *a, **k):
        return {"ok": True}

    def set_zones(self, fid, ak, zones):
        assert ak == "A" * 32
        self.zones = zones
        return {"ok": True}

    def set_species(self, fid, ak, sp):
        self.species = sp
        return {"ok": True}

    def revoke(self, fid, ak, sid, exp=0):
        assert exp > time.time()
        self.revoked.append(sid)
        return {"ok": True}


@pytest.fixture
def env(tmp_path):
    reg = forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms")
    cloud = Cloud()
    boxes = [dict(b) for b in BOXES]
    form = forms.publish(reg, cloud, "맥락", boxes, None)
    return reg, cloud, form


def test_token_sign_verify_and_surveyor_link(env):
    reg, cloud, form = env
    tok = fieldctx.sign_token("A" * 32, {"s": "x1", "n": "김조사", "e": int(time.time()) + 60})
    assert fieldctx.verify_token("A" * 32, tok)["n"] == "김조사"
    assert fieldctx.verify_token("B" * 32, tok) is None
    body, sig = tok.split(".")
    assert fieldctx.verify_token("A" * 32, body[:-2] + "AA." + sig) is None
    item = fieldctx.issue_surveyor(reg, form["id"], "  이 현장 ", "국립생태원", "제2026-01호", days=30)
    assert item["name"] == "이 현장" and item["url"].startswith(form["share_url"] + "&p=")
    p = fieldctx.verify_token("A" * 32, item["url"].split("&p=", 1)[1])
    assert p["n"] == "이 현장" and p["o"] == "국립생태원" and p["l"] == "제2026-01호" and p["e"] > time.time() + 29 * 86400
    assert reg.get(form["id"])["surveyors"][0]["sid"] == p["s"]
    fieldctx.revoke_surveyor(reg, cloud, form["id"], p["s"])
    assert cloud.revoked == [p["s"]] and reg.get(form["id"])["surveyors"][0]["revoked"] is True
    with pytest.raises(forms.FormsError):
        fieldctx.issue_surveyor(reg, form["id"], " ")


def test_load_species_formats():
    csv_utf = "번호,국명,학명,분류\n1,중대백로,Ardea alba,조류\n2,왜가리,Ardea cinerea,조류\n3,중대백로,Ardea alba,조류\n".encode("utf-8-sig")
    assert fieldctx.load_species(csv_utf, "sp.csv") == [["중대백로", "Ardea alba"], ["왜가리", "Ardea cinerea"]]
    csv_cp = "국명\t학명\n흰뺨검둥오리\tAnas zonorhyncha\n".encode("cp949")
    assert fieldctx.load_species(csv_cp, "sp.txt") == [["흰뺨검둥오리", "Anas zonorhyncha"]]
    assert fieldctx.load_species("쇠백로,Egretta garzetta\n".encode(), "x.csv") == [["쇠백로", "Egretta garzetta"]]
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Scientific name", "국문명"])
    ws.append(["Platalea minor", "저어새"])
    buf = io.BytesIO()
    wb.save(buf)
    assert fieldctx.load_species(buf.getvalue(), "list.xlsx") == [["저어새", "Platalea minor"]]
    with pytest.raises(forms.FormsError):
        fieldctx.load_species(b"", "e.csv")


def test_upload_zones_and_species(env):
    reg, cloud, form = env
    gj = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"name": "습지 A", "code": "A"},
          "geometry": {"type": "Polygon", "coordinates": [[[127.1, 37.3], [127.11, 37.3], [127.11, 37.31], [127.1, 37.3]]]}}]}
    r = fieldctx.upload_zones(reg, cloud, form["id"], json.dumps(gj).encode(), "z.geojson")
    assert r["zones"] == [{"name": "습지 A", "code": "A", "kind": "poly"}] and cloud.zones[0]["kind"] == "poly"
    assert reg.get(form["id"])["zones"][0]["name"] == "습지 A"
    with pytest.raises(forms.FormsError, match="조사구역"):
        fieldctx.upload_zones(reg, cloud, form["id"], b"not json", "z.geojson")
    r2 = fieldctx.upload_species(reg, cloud, form["id"], "국명,학명\n중대백로,Ardea alba\n".encode(), "s.csv")
    assert r2["species"] == 1 and cloud.species == [["중대백로", "Ardea alba"]] and reg.get(form["id"])["species_n"] == 1


def test_approval_valid_then_void_after_correction(env, tmp_path):
    reg, cloud, form = env
    fid = form["id"]
    d = reg.get(fid)["definition"]
    approver = next((f["key"] for f in d["fields"] if f.get("ctx") == "approver"), None)
    e1 = {"id": "a" * 16, "seq": 1, "client_id": "c1", "created": "2026-10-19T01:00:00Z", "values": {"조사지역": "가온천"}, "photos": {}, "meta": {}}
    reg.save_entries(fid, [e1])
    a = fieldctx.approve(reg, fid, e1["id"], "박확인")
    assert a["valid"] and a["name"] == "박확인"
    cur, _ = forms.current_records(reg.load_entries(fid))
    assert fieldctx.approval_of(cur[0], fieldctx.load_approvals(reg, fid))["valid"] is True
    if approver:
        out = fieldctx.with_approvals(d, cur, fieldctx.load_approvals(reg, fid))
        assert out[0]["values"][approver].startswith("박확인 (승인 ")
    # 조사자가 고쳐 보냄 → 같은 사슬(뿌리 id)의 승인이지만 값이 달라 무효
    e2 = {"id": "b" * 16, "seq": 2, "client_id": "c1", "created": "2026-10-19T02:00:00Z", "values": {"조사지역": "탄천"},
          "photos": {}, "meta": {"replaces": e1["id"]}}
    reg.save_entries(fid, [e1, e2])
    cur, _ = forms.current_records(reg.load_entries(fid))
    assert cur[0]["id"] == e2["id"] and cur[0]["root"] == e1["id"]
    assert fieldctx.approval_of(cur[0], fieldctx.load_approvals(reg, fid))["valid"] is False
    xlsx = tmp_path / "o.xlsx"
    forms.export_excel(reg, fid, xlsx)
    import openpyxl
    ws = openpyxl.load_workbook(xlsx).worksheets[0]
    head = [c.value for c in ws[1]]
    assert "승인" in head
    col = head.index("승인") + 1
    assert str(ws.cell(row=2, column=col).value).startswith("무효")
    fieldctx.unapprove(reg, fid, e2["id"])
    assert fieldctx.load_approvals(reg, fid) == {}


def test_continuity_flags_impossible_travel():
    d = {"fields": [{"key": "일자", "type": "date", "ctx": "date"}, {"key": "시각", "type": "time", "ctx": "time"},
                    {"key": "위도", "type": "text", "ctx": "lat"}, {"key": "경도", "type": "text", "ctx": "lon"}]}
    rec = lambda seq, t, lat, lon, who="김": {"seq": seq, "values": {"일자": "2026-05-13", "시각": t, "위도": lat, "경도": lon}, "meta": {"sender": who}}  # noqa: E731
    recs = [rec(1, "10:00", "37.3040", "127.1050"), rec(2, "10:05", "37.4800", "127.1050"),      # 5분에 약 19km
            rec(3, "13:00", "37.4810", "127.1060"), rec(4, "10:02", "37.4800", "127.1050", "이")]
    got = fieldctx.continuity(d, recs)
    assert len(got) == 1 and got[0]["a"] == 1 and got[0]["b"] == 2 and got[0]["km"] > 18 and got[0]["kmh"] > 200
    gps = [{"seq": 9, "values": {}, "created": "2026-05-13T01:00:00Z", "meta": {"sender": "박", "gps": {"lat": 37.3, "lon": 127.1}}},
           {"seq": 10, "values": {}, "created": "2026-05-13T01:30:00Z", "meta": {"sender": "박", "gps": {"lat": 37.31, "lon": 127.1}}}]
    assert fieldctx.continuity(d, gps) == []


def test_excel_approval_stays_valid_with_approver_field(tmp_path):
    """확인자 칸이 있는 양식 — 확인자 칸에 승인자를 넣어 내보내도 승인 판정은 넣기 전 값으로(무효로 바뀌지 않게)."""
    reg = forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms")
    boxes = [dict(b) for b in BOXES] + [{"field": "확인자", "page": 0, "x0": 300, "y0": 100, "x1": 400, "y1": 122, "mode": "text", "order": 9}]
    form = forms.publish(reg, Cloud(), "승인", boxes, None)
    fid = form["id"]
    assert reg.get(fid)["definition"]["fields"][-1].get("ctx") == "approver"
    reg.save_entries(fid, [{"id": "a" * 16, "seq": 1, "client_id": "c", "created": "2026-10-19T01:00:00Z", "values": {"조사지역": "가온천"}, "photos": {}, "meta": {}}])
    fieldctx.approve(reg, fid, "a" * 16, "박확인")
    out = tmp_path / "o.xlsx"
    forms.export_excel(reg, fid, out)
    import openpyxl
    ws = openpyxl.load_workbook(out).worksheets[0]
    head = [c.value for c in ws[1]]
    row = {h: ws.cell(row=2, column=i + 1).value for i, h in enumerate(head)}
    assert str(row["승인"]).startswith("박확인 ") and str(row["확인자"]).startswith("박확인 (승인 ")


def test_crafted_or_odd_records_do_not_crash():
    """휴대전화가 보낸 대조 기록(meta.xv)의 형식이 틀리거나 시각이 '24:00' 이어도 전사 품질·출처·연속성이 멈추지 않는다."""
    from core import cross_check as xc
    d = {"fields": [{"key": "일자", "type": "date", "ctx": "date"}, {"key": "시각", "type": "time", "ctx": "time"},
                    {"key": "관찰 기록", "type": "table", "columns": ["종명"]}], "view": {"items": {}}}
    bad = {"seq": 1, "values": {"일자": "2026-02-30", "시각": "24:00"}, "created": "x",
           "meta": {"sender": ["x"], "sheet": "s", "xv": {"ms": "abc", "n": "?", "fields": "notalist", "items": {"관찰 기록#a,b": {"v": "missing", "e": "zz"}, "y": "str"}}}}
    q = xc.quality(d["fields"], [bad])
    assert q["sheets"] == 1
    assert fieldctx.provenance_of(d, bad) == {}
    assert fieldctx.continuity(d, [bad, bad]) == []
