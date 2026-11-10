"""웹 저장공간 절약(core/web_storage) — 받아 보관한 사진은 정한 날·백업 뒤에만 웹에서 지우고, 끝난 양식은 웹에서 비운다.

가짜 웹은 tests/test_forms.py 의 _Cloud(worker 의 releasePhotos·archive 와 같은 규칙: 해시가 같을 때만 지움, 지운 사진은
표시만 남기고 410, 닫은 뒤 7일이 지나야 비우기, 비운 양식은 410). 백업 폴더는 시험마다 임시 폴더(실제 '문서'에 쓰지 않음).
"""
from __future__ import annotations

import base64
import hashlib
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as app_main
from core import forms, web_storage
from tests.test_forms import _Cloud, _iso, _jpeg, _now, _phone_submit, cloud  # noqa: F401 — cloud 는 fixture

FIELD = "현장사진"


@pytest.fixture
def ws(cloud, tmp_path, monkeypatch):  # noqa: F811
    data = tmp_path / "exe" / "data"                         # 오토다타 폴더(exe) 안의 data — 백업은 그 밖으로
    reg = forms.FormRegistry(data / "forms.json", data / "forms")
    monkeypatch.setattr(app_main, "_FORMS", reg)
    bk = tmp_path / "backup"
    monkeypatch.setattr(web_storage, "default_backup_dir", lambda: bk)
    c = TestClient(app_main.app)
    r = c.post("/api/forms/publish", json={"template": "시험양식"})
    assert r.status_code == 200, r.text
    fid = r.json()["form"]["id"]
    return {"c": c, "reg": reg, "fid": fid, "wk": reg.get(fid)["write_key"], "origin": cloud["origin"], "data": data,
            "bk": bk, "sf": web_storage.settings_path(reg), "client": app_main._forms_client()}


def _submit(ws, i, color=(40, 130, 210)):
    jpg = _jpeg(color)
    e = {"id": f"entry{i:010d}", "created": _iso(_now()), "values": {"조사지역": f"곳{i}"}, "meta": {},
         "photos": {FIELD: "data:image/jpeg;base64," + base64.b64encode(jpg).decode()}}
    assert _phone_submit(ws["origin"], ws["fid"], ws["wk"], e)[0] == 201
    return e["id"], jpg


def _release(ws, days=0, **kw):
    return web_storage.release_due(ws["reg"], ws["client"], ws["fid"], ws["sf"], ws["data"], force=True,
                                   now=_now() + timedelta(days=days), **kw)


def test_sync_records_photo_hash_and_web_size(ws):
    eid, jpg = _submit(ws, 1)
    forms.sync(ws["reg"], ws["client"], ws["fid"])
    rec = ws["reg"].load_entries(ws["fid"])[0]
    assert rec["photo_sha"][FIELD] == hashlib.sha256(jpg).hexdigest() and forms._utc(rec["photo_saved"][FIELD])
    assert ws["reg"].get(ws["fid"])["web_bytes"] >= len(jpg)


def test_release_waits_needs_backup_and_verifies_both_copies(ws):
    reg, fid, cl = ws["reg"], ws["fid"], _Cloud.forms
    e1, _ = _submit(ws, 1)
    e2, _ = _submit(ws, 2, (200, 40, 40))
    e3, _ = _submit(ws, 3, (10, 10, 10))
    forms.sync(reg, ws["client"], fid)
    r = _release(ws, days=5)                                  # 30일 전 — 지우지도, 백업하지도 않는다
    assert r["released_now"] == 0 and r["waiting"] == 3 and not list(ws["bk"].glob("*.zip"))
    web_storage.update_settings(ws["sf"], ws["data"], {"auto_backup_days": 0})
    r = _release(ws, days=31)                                 # 날은 지났지만 백업이 없다(자동 백업 끔)
    assert r["released_now"] == 0 and r["need_backup"] == 3 and not list(ws["bk"].glob("*.zip"))
    recs = {x["id"]: x for x in reg.load_entries(fid)}
    (reg.root / fid / recs[e2]["photos"][FIELD]).write_bytes(b"broken")   # 이 PC 의 파일이 상함 → 웹 것을 남긴다
    mime, raw = cl[fid]["photos"][(e3, FIELD)]
    cl[fid]["photos"][(e3, FIELD)] = (mime, raw + b"x")       # 웹의 사진이 받은 것과 다름 → 웹이 지우지 않는다
    web_storage.update_settings(ws["sf"], ws["data"], {"auto_backup_days": 7})
    r = _release(ws, days=31)                                 # 자동 백업을 만든 뒤 지운다
    assert (r["released_now"], r["kept"], r["mismatch"]) == (1, 1, 1), r
    zips = list(ws["bk"].glob("AutoData_백업_*.zip"))
    assert len(zips) == 1
    with zipfile.ZipFile(zips[0]) as z:
        names = z.namelist()
    assert "data/forms.json" in names and f"data/forms/{fid}/entries.json" in names
    assert sum(1 for n in names if n.startswith(f"data/forms/{fid}/photos/")) == 3
    assert (e1, FIELD) not in cl[fid]["photos"] and (e2, FIELD) in cl[fid]["photos"] and (e3, FIELD) in cl[fid]["photos"]
    rec1 = next(x for x in reg.load_entries(fid) if x["id"] == e1)
    assert rec1["photo_released"][FIELD] and (reg.root / fid / rec1["photos"][FIELD]).exists()   # 이 PC 에는 그대로
    st = web_storage.photo_stats(reg, fid, ws["sf"])
    assert st["released"] == 1 and st["local"] == 3
    assert ws["c"].get(f"/api/forms/{fid}/excel").status_code == 200
    r = _release(ws, days=31)                                 # 다시 해도 같은 사진을 두 번 지우지 않는다
    assert r["released_now"] == 0


def test_release_off_does_nothing(ws):
    _submit(ws, 1)
    forms.sync(ws["reg"], ws["client"], ws["fid"])
    web_storage.update_settings(ws["sf"], ws["data"], {"photo_release": False})
    assert _release(ws, days=90) == {"on": False, "released": 0}
    assert len(_Cloud.forms[ws["fid"]]["photos"]) == 1


def test_fresh_pc_does_not_ask_for_released_photos(ws, tmp_path):
    e1, _ = _submit(ws, 1)
    forms.sync(ws["reg"], ws["client"], ws["fid"])
    web_storage.make_backup(ws["data"], ws["sf"])
    assert _release(ws, days=31)["released_now"] == 1
    other = tmp_path / "pc2" / "data"                         # 이 PC 가 자료를 잃고 처음부터 다시 받는 경우
    reg2 = forms.FormRegistry(other / "forms.json", other / "forms")
    reg2.add({**ws["reg"].get(ws["fid"]), "last_seq": 0})
    gets = _Cloud.photo_gets
    forms.sync(reg2, ws["client"], ws["fid"])
    rec = reg2.load_entries(ws["fid"])[0]
    assert rec["photos"][FIELD] == "" and FIELD in rec["photo_gone"] and rec["photo_released"][FIELD]
    assert _Cloud.photo_gets == gets                          # 지운 사진은 받으러 가지 않는다(다음 가져오기에서도)
    forms.sync(reg2, ws["client"], ws["fid"])
    assert _Cloud.photo_gets == gets
    # 그 새 PC 는 받은 사진이 없으니 아무것도 지우지 않는다
    sf2 = web_storage.settings_path(reg2)
    assert web_storage.release_due(reg2, ws["client"], ws["fid"], sf2, other, force=True,
                                   now=_now() + timedelta(days=90))["released_now"] == 0


def test_web_clear_after_close_and_late_window(ws):
    reg, fid, c = ws["reg"], ws["fid"], ws["c"]
    _submit(ws, 1)
    forms.sync(reg, ws["client"], fid)
    ok, why = web_storage.clear_ready(reg.get(fid))
    assert not ok and "닫으세요" in why
    forms.set_closed(reg, ws["client"], fid, True)
    forms.sync(reg, ws["client"], fid)
    ok, why = web_storage.clear_ready(reg.get(fid))
    assert not ok and "일 남음" in why
    r = c.post(f"/api/forms/{fid}/web_clear")
    assert r.status_code == 400 and "일 남음" in r.json()["error"]
    past = _iso(_now() - timedelta(days=8))                   # 8일 전에 닫은 것으로
    _Cloud.forms[fid]["closed_at"] = past
    reg.update(fid, closed_at=past)
    recs = reg.load_entries(fid)
    recs[0]["photos"][FIELD] = ""                             # 사진을 아직 못 받은 상태 + 다시 받기도 끊김
    reg.save_entries(fid, recs)
    _Cloud.photo_fail = 5
    r = c.post(f"/api/forms/{fid}/web_clear")
    assert r.status_code == 400 and "받지 못한 사진" in r.json()["error"] and not _Cloud.forms[fid].get("archived")
    _Cloud.photo_fail = 0
    r = c.post(f"/api/forms/{fid}/web_clear")                 # 이번엔 다시 받아 지고 → 백업 → 비우기
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["web_cleared"] and Path(d["backup"]["path"]).exists() and d["form"]["web_cleared"]
    assert _Cloud.forms[fid]["archived"] and not _Cloud.forms[fid]["photos"] and not _Cloud.forms[fid]["entries"]
    s = forms.sync(reg, ws["client"], fid)                    # 받을 것이 없다 — 이 PC 자료로 건수만
    assert s["web_cleared"] and s["total"] == 1
    assert c.get(f"/api/forms/{fid}/excel").status_code == 200
    assert c.get(f"/api/forms/{fid}/pdf").status_code == 200
    with pytest.raises(forms.FormsError):
        forms.set_closed(reg, ws["client"], fid, False)
    e = {"id": "entry9999999999", "created": _iso(_now()), "values": {}, "meta": {}}
    assert _phone_submit(ws["origin"], fid, ws["wk"], e)[0] == 410
    assert c.post(f"/api/forms/{fid}/delete").status_code == 200 and fid not in _Cloud.forms


def test_backup_dir_rules_and_keeps_last_three(ws):
    sf, data, bk = ws["sf"], ws["data"], ws["bk"]
    with pytest.raises(forms.FormsError, match="폴더 밖"):
        web_storage.update_settings(sf, data, {"backup_dir": str(data.parent / "백업")})
    with pytest.raises(forms.FormsError, match="전체 경로"):
        web_storage.update_settings(sf, data, {"backup_dir": "상대 경로"})
    s = web_storage.update_settings(sf, data, {"days": 3, "auto_backup_days": 200})
    assert s["days"] == 7 and s["auto_backup_days"] == 90 and s["backup_dir"] == str(bk)
    made = [web_storage.make_backup(data, sf) for _ in range(5)]
    assert len({m["path"] for m in made}) == 5
    left = sorted(bk.glob("AutoData_백업_*.zip"))
    assert len(left) == 3 and [str(p) for p in left] == sorted(m["path"] for m in made[-3:])
    assert web_storage.latest_backup(web_storage.load_settings(sf))["path"] == made[-1]["path"]
    Path(made[-1]["path"]).unlink()                           # 최근 백업을 지우면 그 앞의 것으로 판단한다
    assert web_storage.latest_backup(web_storage.load_settings(sf))["path"] == made[-2]["path"]


def test_settings_and_backup_endpoints(ws):
    c = ws["c"]
    d = c.get("/api/forms/web_storage").json()
    assert d["settings"]["photo_release"] is True and d["settings"]["days"] == 30 and d["backup"] is None
    assert d["forms"][0]["id"] == ws["fid"] and d["forms"][0]["can_clear"] is False
    d = c.post("/api/forms/web_storage", json={"days": 45, "auto_backup_days": 0}).json()
    assert d["settings"]["days"] == 45 and d["settings"]["auto_backup_days"] == 0
    r = c.post("/api/forms/web_storage", json={"backup_dir": "상대"})
    assert r.status_code == 400
    r = c.post("/api/forms/backup")
    assert r.status_code == 200 and Path(r.json()["made"]["path"]).parent == ws["bk"] and r.json()["backup"]
