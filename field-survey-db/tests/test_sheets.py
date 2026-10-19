"""종이 원본 대조 PC 쪽(core/sheets) — 원본 올리기·목록·전사 품질·주의 칸. 웹은 메모리 안의 가짜 클라이언트."""
from __future__ import annotations

import base64
import importlib.util
import json
import secrets
from pathlib import Path

import pytest

import app.main as app_main
from core import form_auto, forms, sheets
from core.pdf_reader import read_pdf
from tests import xv_synth
from tests.test_cross_check import VALUES

ROOT = Path(__file__).resolve().parents[1]


class FakeCloud:
    """오토다타 웹 흉내 — 양식 만들기·쪽 그림·원본(sheets)·주의 칸."""
    origin = "http://web.test"

    def __init__(self):
        self.forms: dict = {}
        self.offline = False

    def create(self, definition):
        fid = "f" + secrets.token_hex(4)
        self.forms[fid] = {"definition": definition, "admin": "a" * 32, "sheets": [], "caution": [], "tkey": ""}
        return {"id": fid, "write_key": "w" * 16, "admin_key": "a" * 32, "share_url": f"{self.origin}/f/{fid}?k={'w' * 16}"}

    def put_page(self, fid, ak, page, data, mime="image/png"):
        return {"ok": True}

    def add_sheet(self, fid, ak, body):
        f = self.forms[fid]
        assert ak == f["admin"] and body["pages"] and body["signals"]["v"] == 1
        for p in body["pages"]:
            assert p["img"].startswith("data:image/jpeg;base64,") and base64.b64decode(p["img"].split(",", 1)[1])[:2] == b"\xff\xd8"
        f["tkey"] = f["tkey"] or "t" * 16
        sid = secrets.token_hex(6)
        f["sheets"].append({"sid": sid, "seq": len(f["sheets"]) + 1, "name": body["name"], "record": None, "done": None,
                            "pages": [p["page"] for p in body["pages"]], "signals": body["signals"]})
        return {"ok": True, "sid": sid, "seq": len(f["sheets"]), "tkey": f["tkey"]}

    def sheets(self, fid, ak):
        if self.offline:
            raise forms.FormsError("연결 안 됨")
        f = self.forms[fid]
        return {"sheets": [{k: v for k, v in s.items() if k != "signals"} for s in f["sheets"]], "tkey": f["tkey"]}

    def delete_sheet(self, fid, ak, sid):
        self.forms[fid]["sheets"] = [s for s in self.forms[fid]["sheets"] if s["sid"] != sid]
        return {"ok": True}

    def set_caution(self, fid, ak, keys):
        self.forms[fid]["caution"] = list(keys)
        return {"ok": True, "caution": list(keys)}


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("sheets")
    spec = importlib.util.spec_from_file_location("make_examples", ROOT / "tools" / "make_examples.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    blank = tmp / "빈양식.pdf"
    mod.blank_form(blank)
    doc = read_pdf(str(blank))
    auto = form_auto.auto_form(app_main._suggest_all(doc, str(blank)), doc, str(blank))
    return tmp, blank, auto["boxes"]


@pytest.fixture
def env(made, tmp_path):
    _tmp, blank, boxes = made
    reg = forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms")
    cloud = FakeCloud()
    form = forms.publish(reg, cloud, "예제", boxes, blank, title="원본 대조")
    return reg, cloud, form, blank


def _originals(env, n=2) -> bytes:
    import cv2
    import fitz
    reg, _cloud, form, blank = env
    d = reg.get(form["id"])["definition"]
    pdf = fitz.open()
    for i in range(n):
        out = Path(reg.root) / f"작성{i}.pdf"
        xv_synth.fill_pdf(str(blank), str(out), d["view"], d["fields"], VALUES, seed=i)
        img, _ = xv_synth.distort(xv_synth.render(str(out)), seed=i, angle=0.6 + i, jpeg=80)
        ok, buf = cv2.imencode(".jpg", img)
        pg = pdf.new_page(width=595, height=842)
        pg.insert_image(pg.rect, stream=buf.tobytes())
    return pdf.tobytes()


def test_upload_list_and_local_copies(env):
    reg, cloud, form, _ = env
    fid = form["id"]
    steps = []
    r = sheets.upload(reg, cloud, fid, [("현장.pdf", _originals(env))], use_ocr=False, progress=lambda i, n, m: steps.append(i))
    assert len(r["sheets"]) == 2 and r["ocr"] is False and steps[-1] == 4
    assert r["transcribe_url"] == form["share_url"] + "&t=" + "t" * 16
    assert reg.get(fid)["transcribe_key"] == "t" * 16
    web = cloud.forms[fid]["sheets"]
    assert [s["name"] for s in web] == ["현장 1쪽", "현장 2쪽"]
    assert web[0]["signals"]["cells"]["조사 방법"]["sel"] == ["차량"]
    d = sheets.sheet_dir(reg, fid)
    for s in r["sheets"]:
        assert (d / f"{s['sid']}.json").exists() and sheets.sheet_page(reg, fid, s["sid"], 0) is not None
        assert s["pages"][0]["score"] >= 0.9 and "signals" not in s
    lst = sheets.list_sheets(reg, cloud, fid)
    assert lst["offline"] is False and [x["pages"] for x in lst["sheets"]] == [[0], [0]]
    assert lst["sheets"][0]["align"][0]["method"].endswith("ecc") and lst["sheets"][0]["done"] is None
    cloud.offline = True                                        # 웹에 못 닿으면 이 PC 에 남은 것만
    off = sheets.list_sheets(reg, cloud, fid)
    assert off["offline"] is True and len(off["sheets"]) == 2
    cloud.offline = False
    sheets.delete_sheet(reg, cloud, fid, r["sheets"][0]["sid"])
    assert len(cloud.forms[fid]["sheets"]) == 1 and not list(d.glob(r["sheets"][0]["sid"] + "*"))
    assert sheets.sheet_page(reg, fid, "../../x", 0) is None


def test_unrelated_page_warns(env):
    """이 양식이 아닌 종이(빈 흰 종이에 다른 표)는 '정합 불확실'로 알린다."""
    import cv2
    import numpy as np
    reg, cloud, form, _ = env
    img = np.full((1650, 1170, 3), 255, np.uint8)
    for y in range(200, 1500, 90):
        cv2.line(img, (100, y), (1070, y + 15), (0, 0, 0), 2)
    ok, buf = cv2.imencode(".png", img)
    r = sheets.upload(reg, cloud, form["id"], [("다른표.png", buf.tobytes())], use_ocr=False)
    assert any("정합 불확실" in w for w in r["sheets"][0]["warnings"])


def test_form_without_pdf_cannot_take_originals(env, made):
    reg, cloud, _form, _ = env
    _tmp, _blank, boxes = made
    f2 = forms.publish(reg, cloud, "그림 없음", boxes, None)
    with pytest.raises(forms.FormsError, match="양식 PDF"):
        sheets.upload(reg, cloud, f2["id"], [("x.pdf", b"%PDF-1.4")], use_ocr=False)


def test_quality_report_and_caution(env):
    reg, cloud, form, _ = env
    fid = form["id"]
    xv = lambda items: {"sid": "s1", "ms": 30000, "n": {"cells": 30}, "fields": ["조사자", "관찰 기록"], "items": items}  # noqa: E731
    reg.save_entries(fid, [
        {"id": "e" * 16, "seq": 1, "created": "2026-10-19T01:00:00Z", "values": {}, "photos": {},
         "meta": {"sender": "김", "sheet": "s1", "xv": xv({"조사자": {"v": "missing", "e": 1}, "관찰 기록#0,1": {"v": "mismatch", "a": 1}})}},
        {"id": "f" * 16, "seq": 2, "created": "2026-10-19T01:01:00Z", "values": {}, "photos": {},
         "meta": {"sender": "김", "sheet": "s2", "xv": xv({"관찰 기록#1,1": {"v": "mismatch", "a": 1}})}},
    ])
    q = sheets.quality_report(reg, fid)
    assert q["sheets"] == 2 and q["fixed"] == 3
    top = q["fields"][0]
    assert top["key"] == "관찰 기록" and top["fixed"] == 2 and top["rate"] == 1.0 and top["caution"] is True
    assert q["senders"][0]["avg_sec"] == 30.0
    r = sheets.set_caution(reg, cloud, fid, ["관찰 기록", "없는 칸"])
    assert r["caution"] == ["관찰 기록"] and cloud.forms[fid]["caution"] == ["관찰 기록"]
    snap = json.loads(reg.snapshot_path(fid).read_text(encoding="utf-8"))
    assert [b["field"] for b in snap["boxes"] if b.get("caution")] == ["관찰 기록"]
    assert sheets.quality_report(reg, fid)["caution"] == ["관찰 기록"]


def test_learned_corrections_feed_next_upload(env):
    """옮겨 적기에서 사람이 판독과 다르게 확정한 값 → 다음 원본의 판독 후보를 바로잡는다(채택한 칸은 배우지 않음)."""
    reg, cloud, form, _ = env
    fid = form["id"]
    def rec(i, items):
        return {"id": f"e{i:015d}", "seq": i, "created": "2026-10-19T01:00:00Z", "values": {}, "photos": {},
                "meta": {"xv": {"sid": f"s{i}", "ms": 1000, "n": {"cells": 3}, "fields": ["조사지역", "관찰 기록"], "items": items}}}
    keep = {"v": "mismatch", "t": "가온천 하류 습지", "f": "가온천 하류 습지", "o": "가운천 하류 습지", "c": 0.6, "a": 0, "k": 1, "e": 0}
    fixed = {"v": "mismatch", "t": "중대백토", "f": "중대백로", "o": "중대백토", "c": 0.9, "a": 0, "k": 0, "e": 1}
    ignored = {"v": "weak", "t": "13", "f": "13", "o": "12", "c": 0.5, "a": 0, "k": 0, "e": 0}        # 약한 경고를 그냥 넘김 — 배우지 않음
    adopted = {"v": "mismatch", "t": "17", "f": "12", "o": "12", "c": 1, "a": 1, "k": 0, "e": 1}       # 원본대로 — 판독이 맞음
    reg.save_entries(fid, [rec(1, {"조사지역": keep, "관찰 기록#0,0": fixed, "관찰 기록#0,1": ignored}),
                           rec(2, {"조사지역": keep, "관찰 기록#1,0": fixed, "관찰 기록#1,1": adopted})])
    learned = sheets.learn_corrections(reg, fid)
    assert learned == {"조사지역": {"가운천하류습지": "가온천 하류 습지"}, "관찰 기록#0": {"중대백토": "중대백로"}}   # 두 번 확정 · 표는 열마다
    reg.save_entries(fid, [rec(1, {"조사지역": keep})])
    assert sheets.learn_corrections(reg, fid) == {}                                          # 한 번만으로는 쓰지 않음
    sig = {"cells": {"조사지역": {"ink": 0.04, "ocr": "가운천 하류 습지", "conf": 0.95},
                     "관찰 기록": {"cells": [[{"ink": 0.03, "ocr": "중대백토", "conf": 0.7}, {"ink": 0.02, "ocr": "중대백토", "conf": 1.0}]]}}}
    assert sheets.apply_corrections(sig, learned) == 2
    assert sig["cells"]["조사지역"] == {"ink": 0.04, "ocr": "가온천 하류 습지", "conf": 0.79, "ocr_raw": "가운천 하류 습지", "learned": True}
    assert sig["cells"]["관찰 기록"]["cells"][0][1]["ocr"] == "중대백토"                        # 다른 열(개체수)에는 쓰지 않음
    assert (sheets.sheet_dir(reg, fid) / "ocr_learn.json").exists()


def test_proof_pdf_marks_and_original_page(env):
    """증빙판 PDF — 칸 모서리 출처 표시와, 종이 원본을 옮겨 적은 기록의 원본 대조 쪽."""
    import fitz
    reg, cloud, form, _ = env
    fid = form["id"]
    r = sheets.upload(reg, cloud, fid, [("현장.pdf", _originals(env, 1))], use_ocr=False)
    sid = r["sheets"][0]["sid"]
    xv = {"sid": sid, "ms": 9000, "n": {"cells": 30}, "fields": ["조사지역", "조사자", "관찰 기록"],
          "items": {"조사자": {"v": "missing", "t": "", "f": "김조사", "a": 0, "k": 0, "e": 1},
                    "관찰 기록#0,1": {"v": "mismatch", "t": "17", "f": "12", "o": "12", "a": 1, "k": 0, "e": 1}}}
    vals = dict(VALUES)
    reg.save_entries(fid, [{"id": "p" * 16, "seq": 1, "created": "2026-10-19T01:00:00Z", "values": vals, "photos": {},
                            "meta": {"sheet": sid, "xv": xv, "auto": {"조사일자": "기기 시계"}}}])
    from core import fieldctx
    cur, _ = forms.current_records(reg.load_entries(fid))
    prov = fieldctx.provenance_of(reg.get(fid)["definition"], cur[0])
    assert prov["조사지역"] == "대" and prov["조사자"] == "고" and prov["관찰 기록"] == "고" and prov["조사일자"] == "자"
    out = Path(reg.root) / "proof.pdf"
    res = forms.export_pdf(reg, fid, out, proof=True)
    doc = fitz.open(str(out))
    assert res["pages"] == 2 and doc.page_count == 2                       # 양식 1쪽 + 원본 대조 1쪽
    assert "종이 원본 대조 증빙" in doc[1].get_text() and "칸 출처" in doc[0].get_text()
    assert doc[1].get_images()                                             # 펴 놓은 원본 그림
    plain = forms.export_pdf(reg, fid, Path(reg.root) / "plain.pdf")
    assert plain["pages"] == 1
