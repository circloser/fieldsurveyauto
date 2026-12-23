"""조사 프로젝트(관리자·부관리자·조사자) — 도우미 쪽 규칙. 서버(worker)와 실제로 주고받는 흐름은 tools/e2e_projects.py."""
from __future__ import annotations

import json

import pytest

from core import forms, projects
from core.forms import FormsError


def _rec(i, member=None, client="", **meta):
    m = dict(meta)
    if member:
        m["member"] = {"id": member, "n": member.upper()}
    return {"seq": i, "id": f"entry{i:010d}", "client_id": client, "values": {"n": i}, "photos": {}, "meta": m}


def test_member_records_follow_member_not_device():
    a = _rec(1, member="mema0001", client="phoneA")
    # 같은 회원이 다른 기기에서 고침 — 받아들인다
    fix = _rec(2, member="mema0001", client="phoneB", replaces=a["id"])
    assert [r["id"] for r in forms.current_records([a, fix])[0]] == [fix["id"]]
    # 같은 기기라도 다른 회원(함께 쓰는 휴대전화) — 무시
    other = _rec(3, member="memb0002", client="phoneA", replaces=a["id"], deleted=True)
    cur, s = forms.current_records([a, other])
    assert [r["id"] for r in cur] == [a["id"]]                     # 대상이 남는다(요청은 받은 삭제 요청 수에만)
    # 회원이 아닌 요청(공유 링크만)도 회원의 기록은 못 고친다 — 기기 표시가 같아도
    anon = _rec(4, client="phoneA", replaces=a["id"])
    assert a["id"] in [r["id"] for r in forms.current_records([a, anon])[0]]
    # 같은 회원의 지우기 요청 — 대상과 요청이 빠진다
    dele = _rec(5, member="mema0001", client="phoneC", replaces=a["id"], deleted=True)
    cur2, s2 = forms.current_records([a, dele])
    assert cur2 == [] and s2["deleted"] == 1
    # 회원이 아닌 기록은 예전 규칙 그대로(같은 기기만)
    b = _rec(6, client="phoneA")
    assert [r["id"] for r in forms.current_records([b, _rec(7, client="phoneA", replaces=b["id"])])[0]] == ["entry0000000007"]
    assert [r["id"] for r in forms.current_records([b, _rec(8, client="phoneZ", replaces=b["id"])])[0]] == [b["id"], "entry0000000008"]


def test_project_copy_guards(tmp_path):
    from core import fieldctx, web_storage
    reg = forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms")
    copy = {"id": "abcdef1234", "title": "t", "admin_key": "ps.proj123456.tok", "origin": "http://x", "project": "proj123456",
            "closed": True, "closed_at": "2020-01-01T00:00:00Z"}
    reg.add(copy)
    assert forms.is_project_copy(copy) and not forms.is_project_copy({"admin_key": "abc"}) and not forms.is_project_copy(None)
    with pytest.raises(FormsError, match="조사자 링크"):
        fieldctx.issue_surveyor(reg, "abcdef1234", "홍길동")
    ok, why = web_storage.clear_ready(reg.get("abcdef1234"))
    assert not ok and "만든 PC" in why

    class _NoCall:
        def __getattr__(self, k):
            raise AssertionError(f"웹에 {k} 를 부르면 안 됨")
    forms.delete(reg, _NoCall(), "abcdef1234")       # 받아 온 사본은 이 PC 에서만 지운다
    assert reg.get("abcdef1234") is None


def test_parse_project_url_and_store(tmp_path):
    assert projects.parse_project_url("https://a.example.org/p/abcdef1234?j=xyz12345") == ("https://a.example.org", "abcdef1234", "xyz12345")
    assert projects.parse_project_url(" http://localhost:8787/p/abcdef1234 ") == ("http://localhost:8787", "abcdef1234", "")
    for bad in ("", "ftp://a/p/abcdef1234", "https://a/f/abcdef1234", "https://a/p/AB", "javascript:alert(1)"):
        with pytest.raises(FormsError):
            projects.parse_project_url(bad)
    st = projects.ProjectStore(tmp_path / "projects.json")
    assert st.list() == []
    st.put({"id": "abcdef1234", "title": "A", "token": "secret-token", "role": "owner"})
    st.put({"id": "zzzzzz9999", "title": "B", "token": "t2", "role": "admin"})
    st.put({"id": "abcdef1234", "title": "A2", "token": "t3", "role": "owner"})
    assert [p["id"] for p in st.list()] == ["abcdef1234", "zzzzzz9999"] and st.get("abcdef1234")["title"] == "A2"
    assert "token" not in projects.public(st.get("abcdef1234"))
    st.remove("zzzzzz9999")
    assert [p["id"] for p in st.list()] == ["abcdef1234"]
    (tmp_path / "projects.json").write_text("{깨진", encoding="utf-8")
    assert st.list() == []                                  # 깨진 파일로 화면이 멈추지 않게
    with pytest.raises(FormsError):
        projects.need(st, "abcdef1234")


def test_api_hides_session_token(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as app_main
    monkeypatch.setattr(app_main, "_FORMS", forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms"))
    projects.ProjectStore(tmp_path / "projects.json").put({"id": "abcdef1234", "title": "A", "token": "SECRET-SESSION", "role": "owner",
                                                           "origin": "http://127.0.0.1:9", "portal": "http://127.0.0.1:9/p/abcdef1234"})
    c = TestClient(app_main.app)
    r = c.get("/api/projects")
    assert r.status_code == 200 and "SECRET-SESSION" not in r.text and r.json()["projects"][0]["id"] == "abcdef1234"
    assert c.get("/api/projects/zzzzzz9999").status_code == 404
    # 다른 출처의 POST 는 막는다(작업 화면에서만)
    assert c.post("/api/projects", json={}, headers={"origin": "https://evil.example"}).status_code == 403


def test_sync_drops_phone_input_state(tmp_path):
    reg = forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms")
    reg.add({"id": "abcdef1234", "title": "t", "admin_key": "k", "origin": "http://x", "last_seq": 0, "count": 0})
    reg.save_entries("abcdef1234", [])

    class _C:
        origin = "http://x"

        def entries(self, fid, key, since=0):
            if since:
                return {"entries": [], "last_seq": 1, "total": 1}
            return {"entries": [{"seq": 1, "id": "entry0000000001", "created": "2026-12-18T01:00:00Z", "received": "2026-12-18T01:00:01Z",
                                 "client_id": "p", "values": {"a": 1}, "photos": [],
                                 "meta": {"member": {"id": "mema0001", "n": "김"}, "fs": {"sv": {"a": 1}}}}],
                    "last_seq": 1, "total": 1, "closed": False, "definition": {}}
    forms.sync(reg, _C(), "abcdef1234")
    e = reg.load_entries("abcdef1234")[0]
    assert "fs" not in e["meta"] and e["meta"]["member"]["id"] == "mema0001"
    assert "fs" not in json.dumps(e)


def test_review_states_and_server_merge(tmp_path):
    """검수 — 보완 요청은 승인이 아니고, 고쳐 보내면 '보완해 보냄', 웹의 더 새 검수는 들인다."""
    from datetime import datetime, timedelta, timezone
    from core import fieldctx
    reg = forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms")
    reg.add({"id": "formabc123", "title": "t", "definition": {"fields": []}})
    a = _rec(1, member="mema0001")
    reg.save_entries("formabc123", [a])
    r = fieldctx.request_fix(reg, "formabc123", a["id"], "검토자", "다시 세어 주세요")       # 웹 없음 — 이 PC 에만
    assert r["state"] == "fix" and r["note"] == "다시 세어 주세요" and r["warn"] == ""
    ap = fieldctx.load_approvals(reg, "formabc123")
    assert fieldctx.approval_of(a, ap) is None                               # 보완 요청은 확인자 칸에 안 들어간다
    with pytest.raises(FormsError):
        fieldctx.request_fix(reg, "formabc123", a["id"], "검토자", "  ")
    fix = {**_rec(2, member="mema0001", replaces=a["id"]), "values": {"n": 9}}
    reg.save_entries("formabc123", [a, fix])
    cur, _ = forms.current_records(reg.load_entries("formabc123"))
    assert fieldctx.review_of(cur[0], ap)["state"] == "resub"
    fieldctx.approve(reg, "formabc123", fix["id"], "검토자")
    ap = fieldctx.load_approvals(reg, "formabc123")
    assert fieldctx.review_of(cur[0], ap)["state"] == "ok" and fieldctx.approval_of(cur[0], ap)["valid"]
    # 웹에 더 새 검수(다른 관리자 PC 의 보완 요청) — 들인다. 같은 시각이거나 오래된 것은 그대로
    root = a["id"]
    later = lambda m: (datetime.now(timezone.utc) + timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%S.000Z")   # noqa: E731
    n = fieldctx.merge_server_reviews(reg, "formabc123", [{"root": root, "entry_id": fix["id"], "status": "fix", "note": "사진 흐림",
                                                         "by": "최부관", "at": later(60)}], [a, fix])
    ap = fieldctx.load_approvals(reg, "formabc123")
    rv = fieldctx.review_of(cur[0], ap)
    assert n == 1 and rv["state"] == "fix" and rv["name"] == "최부관"
    assert fieldctx.merge_server_reviews(reg, "formabc123", [{"root": root, "entry_id": fix["id"], "status": "ok", "by": "x",
                                                            "at": later(30)}], [a, fix]) == 0


def test_parse_roster():
    rows = projects.parse_roster("이름,소속,자격번호\n김 하늘 ,A,1\n김하늘,B,\n\n이나래,,L\n".encode("utf-8-sig"), "m.csv")
    assert rows == [{"name": "김 하늘", "org": "A", "license": "1"}, {"name": "이나래", "org": "", "license": "L"}]   # 띄어쓰기만 다른 이름은 한 번
    assert [r["name"] for r in projects.parse_roster("홍길동\n임꺽정\n".encode("cp949"), "m.csv")] == ["홍길동", "임꺽정"]   # 머리글 없음
    with pytest.raises(FormsError):
        projects.parse_roster(b"\n\n", "m.csv")
    with pytest.raises(FormsError):
        projects.parse_roster(("이름\n" + "\n".join(f"사람{i}" for i in range(301))).encode(), "m.csv")


def test_review_offline_and_cancel_merge(tmp_path):
    """웹에 못 알린 이 PC 의 더 새 검수는 웹의 옛 값에 덮이지 않고, 웹에서 지워진 검수(알린 적 있는 것)는 지운다."""
    from core import fieldctx
    reg = forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms")
    reg.add({"id": "formabc123", "title": "t", "definition": {"fields": []}})
    a = _rec(1, member="mema0001")
    reg.save_entries("formabc123", [a])
    fieldctx.approve(reg, "formabc123", a["id"], "검토자")                      # 웹 없음 — sat 없음(나중에 알림)
    old = [{"root": a["id"], "entry_id": a["id"], "status": "fix", "note": "옛 요청", "by": "x", "at": "2020-01-01T00:00:00.000Z"}]
    assert fieldctx.merge_server_reviews(reg, "formabc123", old, [a]) == 0
    assert fieldctx.review_of(a, fieldctx.load_approvals(reg, "formabc123"))["state"] == "ok"
    # 웹에서 받은(알린 적 있는) 검수가 웹에서 사라지면 지운다
    ap = fieldctx.load_approvals(reg, "formabc123"); ap[a["id"]]["sat"] = "2026-01-01T00:00:00.000Z"
    fieldctx._save_approvals(reg, "formabc123", ap)
    assert fieldctx.merge_server_reviews(reg, "formabc123", [], [a]) == 1
    assert fieldctx.review_of(a, fieldctx.load_approvals(reg, "formabc123"))["state"] == ""
    # 사진만 다시 찍어 보내도(값 같음) 보완 요청 뒤에 다시 보냈으면 '보완해 보냄'
    fieldctx.request_fix(reg, "formabc123", a["id"], "검토자", "사진 흐림")
    again = _rec(2, member="mema0001", replaces=a["id"]); again["values"] = dict(a["values"])
    reg.save_entries("formabc123", [a, again])
    cur, _ = forms.current_records(reg.load_entries("formabc123"))
    assert fieldctx.review_of(cur[0], fieldctx.load_approvals(reg, "formabc123"))["state"] == "resub"
