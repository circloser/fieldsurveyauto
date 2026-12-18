"""프로젝트(관리자·부관리자·조사자 계정) e2e — 이 PC 의 wrangler dev(기본 http://127.0.0.1:8787)에 대고 돌린다.

    npx wrangler@4 dev --config wrangler.jsonc --ip 127.0.0.1 --port 8787     (저장소 루트, 로컬 저장소만 씀)
    .venv\\Scripts\\python.exe tools\\e2e_projects.py [origin]

확인하는 것: 프로젝트 만들기(owner) → 양식 넣기 → 조사자 가입(이름+PIN) → 회원 기록(서버가 붙인 meta.member·잠긴 조사자 칸)
→ 내 기록·내 사진 → 가입한 조사자만 받기 → 틀린 PIN 잠금 → 부관리자 초대·수락 → 'ps.' 세션으로 기록 가져오기
→ 부관리자 정지하면 바로 못 가져감 → 조사자는 관리 기능 못 씀 → 파일 맡기기 → 지우기 요청 → 포털·입력 페이지.
실제 서버·실제 자료에는 대지 않는다(로컬 wrangler dev 전용).
"""
from __future__ import annotations

import base64
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.net import http_open  # noqa: E402 — http·https 전용

sys.stdout.reconfigure(encoding="utf-8")
ORIGIN = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787").rstrip("/")
assert ORIGIN.startswith(("http://127.0.0.1", "http://localhost")), "로컬 wrangler dev 에만 돌립니다"
JPEG = base64.b64decode("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")


def call(method, path, body=None, headers=None, raw=None, ctype=None):
    h = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["content-type"] = "application/json"
    elif raw is not None:
        data = raw
        h["content-type"] = ctype or "application/octet-stream"
    req = urllib.request.Request(ORIGIN + path, data=data, method=method, headers=h)
    try:
        with http_open(req, timeout=30) as r:
            b = r.read()
            ct = r.headers.get("content-type", "")
            return r.status, (json.loads(b) if "json" in ct else b)
    except urllib.error.HTTPError as e:
        b = e.read()
        try:
            return e.code, json.loads(b)
        except ValueError:
            return e.code, b


ok_n = 0


def check(cond, label, extra=""):
    global ok_n
    if not cond:
        raise SystemExit(f"✗ {label} {extra}")
    ok_n += 1
    print("✓", label)


def main():
    # 1. 프로젝트 만들기(owner)
    st, p = call("POST", "/api/projects", {"title": "2027 습지 시험", "name": "박관리", "password": "owner-pass-1"})
    check(st == 201 and p["member"]["role"] == "owner" and p["token"], "프로젝트 만들기", p)
    pid, owner = p["id"], p["token"]
    join_code = p["join_url"].split("j=")[1]
    st, p2 = call("POST", "/api/projects", {"title": "x", "name": "a", "password": "short"})
    check(st == 400, "관리자 비밀번호 8자 미만 거절")
    O = {"x-session": owner}

    # 2. 양식 만들고 프로젝트에 넣기
    definition = {"title": "시험 양식", "fields": [{"key": "조사자", "label": "조사자", "type": "text"},
                                                {"key": "개체수", "label": "개체수", "type": "number"},
                                                {"key": "사진", "label": "사진", "type": "image"}],
                  "locks": {"surveyor": "조사자"}}
    st, f = call("POST", "/api/forms", {"definition": definition})
    check(st == 201, "양식 만들기")
    fid, wk, ak = f["id"], f["write_key"], f["admin_key"]
    st, r = call("POST", f"/api/projects/{pid}/forms", {"form_id": fid, "admin_key": "wrong" * 7, "title": "시험 양식"}, O)
    check(st == 403, "틀린 관리 키로 양식 넣기 거절")
    st, r = call("POST", f"/api/projects/{pid}/forms", {"form_id": fid, "admin_key": ak, "title": "시험 양식"}, O)
    check(st == 200 and r["form"]["write_key"] == wk, "양식 넣기")
    st, pub = call("GET", f"/api/forms/{fid}?k={wk}")
    check(pub["project"] == pid and pub["members_only"] is False, "양식이 프로젝트를 안다")

    # 3. 조사자 가입
    st, info = call("GET", f"/api/projects/{pid}?j={join_code}")
    check(info["can_join"] is True and info["title"] == "2027 습지 시험", "가입 링크 확인")
    st, r = call("POST", f"/api/projects/{pid}/join", {"code": "badcode1", "name": "김조사", "pin": "1234"})
    check(st == 403, "틀린 가입 코드 거절")
    st, r = call("POST", f"/api/projects/{pid}/join", {"code": join_code, "name": "김조사", "pin": "12a4"})
    check(st == 400, "숫자 아닌 PIN 거절")
    st, sv = call("POST", f"/api/projects/{pid}/join", {"code": join_code, "name": "김조사", "pin": "1234"})
    check(st == 201 and sv["member"]["role"] == "surveyor", "조사자 가입")
    st, r = call("POST", f"/api/projects/{pid}/join", {"code": join_code, "name": " 김 조사 ", "pin": "5555"})
    check(st == 409, "같은 이름(띄어쓰기 달라도) 거절")
    S = sv["token"]
    st, me = call("GET", f"/api/projects/{pid}/me", headers={"x-session": S})
    check(st == 200 and me["forms"][0]["id"] == fid and "join_code" not in me, "조사자 내 정보(가입 코드 안 보임)")

    # 4. 다른 기기에서 로그인 + 회원 기록
    st, lg = call("POST", f"/api/projects/{pid}/login", {"name": "김조사", "secret": "1234"})
    check(st == 200 and lg["token"] != S, "다른 기기 로그인")
    S2 = lg["token"]
    e1 = {"id": "e2eentry0000001", "client_id": "phoneA", "created": "2026-12-18T01:00:00.000Z",
          "values": {"조사자": "가짜이름", "개체수": 3}, "meta": {"member": {"id": "fake", "n": "가짜"}, "fs": {"sv": {"개체수": "3"}}},
          "photos": {"사진": "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()}}
    st, r = call("POST", f"/api/forms/{fid}/entries?k={wk}", e1, {"x-member": f"{pid}.{S2}"})
    check(st == 201, "회원으로 기록 보내기", r)
    st, lst = call("GET", f"/api/forms/{fid}/entries?since=0", headers={"x-admin-key": ak})
    got = lst["entries"][0]
    check(got["meta"]["member"]["n"] == "김조사" and got["meta"]["member"]["id"] == sv["member"]["id"], "서버가 회원 표시(보낸 값 무시)")
    check(got["values"]["조사자"] == "김조사" and got["meta"]["sender"] == "김조사", "조사자 칸 잠금·보낸 사람")
    check(got["meta"].get("fs") == {"sv": {"개체수": "3"}}, "고치기용 입력 상태 보관")
    st, r = call("POST", f"/api/forms/{fid}/entries?k={wk}", {"id": "anonentry00001", "client_id": "x", "values": {"개체수": 1}, "meta": {"fs": {"a": 1}}})
    check(st == 201, "로그인 없이도 보냄(가입한 조사자만 받기 꺼짐)")
    st, lst = call("GET", f"/api/forms/{fid}/entries?since=0", headers={"x-admin-key": ak})
    anon = [e for e in lst["entries"] if e["id"] == "anonentry00001"][0]
    check("fs" not in anon["meta"] and "member" not in anon["meta"], "비회원 기록에는 회원 표시·입력 상태 없음")
    st, r = call("POST", f"/api/forms/{fid}/entries?k={wk}", {"id": "badsession0001", "values": {}}, {"x-member": f"{pid}.{'z' * 32}"})
    check(st == 401 and r.get("login") is True, "끊긴 세션은 401(login)")

    # 5. 내 기록·내 사진
    st, mine = call("GET", f"/api/forms/{fid}/mine", headers={"x-member": f"{pid}.{S}"})
    check(st == 200 and [e["id"] for e in mine["entries"]] == ["e2eentry0000001"] and mine["entries"][0]["photos"] == [{"field": "사진"}], "내 기록(내 것만)")
    st, one = call("GET", f"/api/forms/{fid}/mine?entry=e2eentry0000001", headers={"x-member": f"{pid}.{S}"})
    check(len(one["entries"]) == 1, "내 기록 한 건")
    st, img = call("GET", f"/api/forms/{fid}/myphotos/e2eentry0000001/%EC%82%AC%EC%A7%84", headers={"x-member": f"{pid}.{S}"})
    check(st == 200 and img == JPEG, "내 사진")
    st, img = call("GET", f"/api/forms/{fid}/myphotos/anonentry00001/%EC%82%AC%EC%A7%84", headers={"x-member": f"{pid}.{S}"})
    check(st == 403, "남의 기록 사진 거절")

    # 6. 지우기 요청(회원)
    st, r = call("POST", f"/api/forms/{fid}/entries?k={wk}", {"id": "delreq00000001", "client_id": "portal", "values": {}, "photos": {},
                                                              "meta": {"replaces": "e2eentry0000001", "deleted": True}}, {"x-member": f"{pid}.{S}"})
    check(st == 201, "회원 지우기 요청")

    # 7. 가입한 조사자만 받기
    st, r = call("POST", f"/api/projects/{pid}/settings", {"members_only": True}, O)
    check(st == 200 and r["project"]["members_only"] and not r["failed"], "가입한 조사자만 받기 켜기")
    st, r = call("POST", f"/api/forms/{fid}/entries?k={wk}", {"id": "anonentry00002", "values": {"개체수": 1}})
    check(st == 401 and r.get("login") is True, "비회원 기록 거절(401)")
    st, r = call("POST", f"/api/projects/{pid}/settings", {"join_open": False, "rotate_join": True}, O)
    check(st == 200 and r["join_url"].split("j=")[1] != join_code, "가입 닫기·코드 바꾸기")
    st, r = call("POST", f"/api/projects/{pid}/join", {"code": join_code, "name": "이조사", "pin": "1234"})
    check(st == 403, "옛 가입 코드 거절")

    # 8. 틀린 PIN 잠금(있는 이름·없는 이름 모두)
    for i in range(5):
        st, r = call("POST", f"/api/projects/{pid}/login", {"name": "김조사", "secret": "0000"})
    check(st == 401, "틀린 PIN 401")
    st, r = call("POST", f"/api/projects/{pid}/login", {"name": "김조사", "secret": "1234"})
    check(st == 429, "다섯 번 틀리면 잠금(맞는 PIN 도)")
    for i in range(5):
        st, r = call("POST", f"/api/projects/{pid}/login", {"name": "없는사람", "secret": "0000"})
    st, r = call("POST", f"/api/projects/{pid}/login", {"name": "없는사람", "secret": "0000"})
    check(st == 429, "없는 이름도 같은 잠금")

    # 9. 조사자는 관리 기능 못 씀
    st, r = call("GET", f"/api/projects/{pid}/members", headers={"x-session": S})
    check(st == 403, "조사자 회원 목록 거절")
    st, r = call("GET", f"/api/forms/{fid}/entries?since=0", headers={"x-admin-key": f"ps.{pid}.{S}"})
    check(st == 403, "조사자 세션으로 기록 가져오기 거절")

    # 10. 부관리자 초대·수락 → ps 세션으로 가져오기
    st, r = call("POST", f"/api/projects/{pid}/invite", headers={"x-session": S})
    check(st == 403, "조사자는 초대 못 함")
    st, inv = call("POST", f"/api/projects/{pid}/invite", headers=O)
    check(st == 200 and inv["code"], "부관리자 초대 코드")
    st, sub = call("POST", f"/api/projects/{pid}/accept", {"code": inv["code"], "name": "최부관", "password": "sub-pass-12"})
    check(st == 201 and sub["member"]["role"] == "admin", "부관리자 수락")
    st, r = call("POST", f"/api/projects/{pid}/accept", {"code": inv["code"], "name": "또사람", "password": "sub-pass-12"})
    check(st == 403, "초대 코드는 한 번만")
    A = sub["token"]
    st, lst = call("GET", f"/api/forms/{fid}/entries?since=0", headers={"x-admin-key": f"ps.{pid}.{A}"})
    check(st == 200 and len(lst["entries"]) == 3, "부관리자 세션으로 기록 가져오기")
    st, img = call("GET", f"/api/forms/{fid}/photos/e2eentry0000001/%EC%82%AC%EC%A7%84", headers={"x-admin-key": f"ps.{pid}.{A}"})
    check(st == 200 and img == JPEG, "부관리자 세션으로 사진")
    st, r = call("POST", f"/api/projects/{pid}/invite", headers={"x-session": A})
    check(st == 403, "부관리자는 초대 못 함")
    st, mem = call("GET", f"/api/projects/{pid}/members", headers={"x-session": A})
    roles = {m["name"]: m["role"] for m in mem["members"]}
    check(roles == {"박관리": "owner", "최부관": "admin", "김조사": "surveyor"}, "회원 목록")
    owner_id = [m["id"] for m in mem["members"] if m["role"] == "owner"][0]
    sub_id = sub["member"]["id"]
    sv_id = sv["member"]["id"]
    st, r = call("POST", f"/api/projects/{pid}/members/{owner_id}", {"status": "suspended"}, {"x-session": A})
    check(st == 403, "만든 사람 정지 거절")
    st, r = call("POST", f"/api/projects/{pid}/members/{sv_id}", {"secret": "9876"}, {"x-session": A})
    check(st == 200, "부관리자가 조사자 PIN 다시 정하기(잠금도 풀림)")
    st, r = call("POST", f"/api/projects/{pid}/login", {"name": "김조사", "secret": "9876"})
    check(st == 200, "새 PIN 으로 로그인")

    # 11. 파일 맡기기(템플릿·PDF) — 1.5MB 넘는 것도 조각으로
    big = bytes(range(256)) * 7000
    st, r = call("PUT", f"/api/projects/{pid}/forms/{fid}/files/template.pdf", raw=big, ctype="application/pdf", headers=O)
    check(st == 200 and r["size"] == len(big), "파일 맡기기(조각)")
    st, back = call("GET", f"/api/projects/{pid}/forms/{fid}/files/template.pdf", headers={"x-session": A})
    check(back == big, "부관리자가 파일 받기")
    st, fl = call("GET", f"/api/projects/{pid}/forms", headers={"x-session": A})
    check(fl["forms"][0]["files"][0]["size"] == len(big) and "admin_key" not in fl["forms"][0], "양식 목록(관리 키 없음)")

    # 12. 부관리자 정지 → 바로 못 가져감
    st, r = call("POST", f"/api/projects/{pid}/members/{sub_id}", {"status": "suspended"}, O)
    check(st == 200, "부관리자 정지")
    st, r = call("GET", f"/api/forms/{fid}/entries?since=0", headers={"x-admin-key": f"ps.{pid}.{A}"})
    check(st == 403, "정지한 부관리자 세션 거절")
    st, r = call("POST", f"/api/projects/{pid}/login", {"name": "최부관", "secret": "sub-pass-12"})
    check(st == 403, "정지한 계정 로그인 거절")

    # 13. 페이지
    st, html = call("GET", f"/p/{pid}?j=x")
    check(st == 200 and "PORTAL" not in str(html)[:0] and b"autodata_ms_" in html, "포털 페이지")
    st, html = call("GET", f"/f/{fid}?k={wk}&edit=e2eentry0000001")
    check(st == 200 and b'"members_only":true' in html and b"editFromServer" in html, "입력 페이지(프로젝트 정보)")
    st, r = call("GET", "/p/zzzzzzzz")
    check(st == 200, "없는 프로젝트 포털도 페이지는 열림(안에서 안내)")
    st, r = call("GET", "/api/projects/zzzzzzzz")
    check(st == 404, "없는 프로젝트 404")

    # 14. 양식 빼기·프로젝트 지우기
    st, r = call("DELETE", f"/api/projects/{pid}", headers={"x-session": A})
    check(st == 401, "정지한 부관리자는 지우기 못 함")
    st, r = call("DELETE", f"/api/projects/{pid}", headers=O)
    check(st == 200, "프로젝트 지우기(owner)")
    st, pub = call("GET", f"/api/forms/{fid}?k={wk}")
    check(pub["project"] == "" and pub["members_only"] is False, "양식은 남고 프로젝트 연결만 풀림")
    call("DELETE", f"/api/forms/{fid}", headers={"x-admin-key": ak})
    print(f"\n서버 시험 통과 — {ok_n}개")


def helper_flow():
    """도우미(core/projects.py) 흐름 — 만든 PC(owner)와 다른 PC(부관리자)를 임시 폴더 두 개로 흉내 낸다."""
    import tempfile
    from core import forms, projects
    from core.forms import FormsError
    print("\n— 도우미: 프로젝트 → 양식 넣기 → 다른 PC 로 받아 오기 → 가져오기")
    with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
        reg1 = forms.FormRegistry(Path(d1) / "forms.json", Path(d1) / "forms")
        reg2 = forms.FormRegistry(Path(d2) / "forms.json", Path(d2) / "forms")
        st1, st2 = projects.ProjectStore(Path(d1) / "projects.json"), projects.ProjectStore(Path(d2) / "projects.json")
        pc = projects.ProjectClient(ORIGIN, "", user_agent="AutoData-helper/e2e")
        fc = forms.CloudClient(ORIGIN, "", user_agent="AutoData-helper/e2e")
        p = projects.create(st1, pc, "도우미 시험", "박관리", "owner-pass-9")
        pid = p["id"]
        check(p["role"] == "owner" and "token" not in p and st1.get(pid)["token"], "도우미: 프로젝트 만들기(토큰은 이 PC 에만)")
        boxes = [{"field": "조사자", "type": "text"}, {"field": "개체수", "type": "number"}]
        f = forms.publish(reg1, fc, "시험양식", boxes, None, title="도우미 시험 양식")
        fid = f["id"]
        r = projects.add_form(st1, pc, reg1, pid, fid)
        check(r["files"] == ["template.json"] and reg1.get(fid)["project"] == pid, "도우미: 양식 넣기 + 템플릿 맡기기")
        ov = projects.overview(st1, pc, reg1, pid)
        check(ov["forms"][0]["here"] and not ov["forms"][0]["copy"] and ov["join_url"] and ov["addable"] == [], "도우미: 프로젝트 화면 정보")
        jc = ov["join_url"].split("j=")[1]
        stt, sv = call("POST", f"/api/projects/{pid}/join", {"code": jc, "name": "이조사", "pin": "2468"})
        S = sv["token"]
        wk = reg1.get(fid)["write_key"]
        e1 = {"id": "helperentry0001", "client_id": "phoneA", "created": "2026-12-18T02:00:00.000Z", "values": {"개체수": 4},
              "meta": {"fs": {"sv": {"개체수": "4"}}}, "photos": {}}
        stt, _ = call("POST", f"/api/forms/{fid}/entries?k={wk}", e1, {"x-member": f"{pid}.{S}"})
        check(stt == 201, "도우미: 조사자 기록")
        # 부관리자 초대 → 다른 PC 에서 수락
        code = pc.invite(pid, st1.get(pid)["token"])["code"]
        try:
            projects.login(st2, pc, reg2, pid, "이조사", "2468")
            check(False, "조사자 계정은 도우미 로그인 거절")
        except FormsError as e:
            check("조사자 계정" in str(e) and st2.list() == [], "도우미: 조사자 계정은 도우미 로그인 거절")
        p2 = projects.login(st2, pc, reg2, pid, "정부관", "sub-pass-99", code)
        check(p2["role"] == "admin", "도우미: 다른 PC 부관리자 수락")
        got = projects.import_form(st2, pc, reg2, pid, fid)
        f2 = reg2.get(fid)
        check(forms.is_project_copy(f2) and (Path(d2) / "forms" / fid / "template.json").exists() and got["title"] == "도우미 시험 양식",
              "도우미: 다른 PC 로 양식 받아 오기(템플릿 포함)")
        for reg in (reg1, reg2):
            forms.sync(reg, fc, fid)
        e_a, e_b = reg1.load_entries(fid), reg2.load_entries(fid)
        check(len(e_a) == len(e_b) == 1 and e_b[0]["meta"]["member"]["n"] == "이조사" and "fs" not in e_b[0]["meta"],
              "도우미: 두 PC 모두 가져옴(입력 상태는 PC 에 안 남김)")
        # 조사자가 다른 기기에서 고침 → 두 PC 모두 고친 값
        stt, lg = call("POST", f"/api/projects/{pid}/login", {"name": "이조사", "secret": "2468"})
        e2 = {"id": "helperentry0002", "client_id": "phoneB", "created": "2026-12-18T03:00:00.000Z", "values": {"개체수": 6},
              "meta": {"replaces": "helperentry0001"}, "photos": {}}
        call("POST", f"/api/forms/{fid}/entries?k={wk}", e2, {"x-member": f"{pid}.{lg['token']}"})
        for reg in (reg1, reg2):
            forms.sync(reg, fc, fid)
            cur, _ = forms.current_records(reg.load_entries(fid))
            check([(c["id"], c["values"]["개체수"]) for c in cur] == [("helperentry0002", 6)], "도우미: 다른 기기에서 고친 기록이 원본을 대신함")
        # 받아 온 PC 는 웹에서 비우기·양식 지우기를 못 한다
        stt, r = call("POST", f"/api/forms/{fid}/archive", {}, {"x-admin-key": f2["admin_key"]})
        check(stt == 403, "받아 온 PC 는 웹에서 비우기 못 함")
        stt, r = call("DELETE", f"/api/forms/{fid}", headers={"x-admin-key": f2["admin_key"]})
        check(stt == 403, "받아 온 PC 는 웹의 양식 지우기 못 함")
        # 만든 사람이 부관리자를 정지 → 다른 PC 는 바로 못 가져감
        mid = p2["member_id"]
        pc.set_member(pid, st1.get(pid)["token"], mid, {"status": "suspended"})
        try:
            forms.sync(reg2, fc, fid)
            check(False, "정지 뒤 가져오기 거절")
        except FormsError:
            check(True, "도우미: 정지한 부관리자 PC 는 가져오기 거절")
        forms.delete(reg2, fc, fid)
        check(reg2.get(fid) is None and fc.entries(fid, reg1.get(fid)["admin_key"])["total"] == 2, "도우미: 받아 온 사본 지우기는 이 PC 만")
        projects.logout(st2, pc, pid)
        pc.destroy(pid, st1.get(pid)["token"])
        forms.delete(reg1, fc, fid)
    print(f"\n모두 통과 — {ok_n}개")


def review_fixes():
    """검토에서 나온 것 — 역할 바꾸기 실패는 아무것도 안 바꿈, 초대 코드 한 번, PIN 바꾸기 틀린 횟수, 잠금 풀기, 양식 지우면 프로젝트에서도 빠짐."""
    print("\n— 권한 보강")
    st, r = call("POST", "/api/projects", {"title": "보강 시험", "name": "주인", "password": "owner-pass-7"})
    pid, O = r["id"], {"x-session": r["token"]}
    jc = r["join_code"]
    st, sv = call("POST", f"/api/projects/{pid}/join", {"code": jc, "name": "조사1", "pin": "1357"})
    mid = sv["member"]["id"]
    st, r = call("POST", f"/api/projects/{pid}/members/{mid}", {"role": "admin", "secret": "1234"}, O)
    check(st == 400, "역할 바꾸기 + 짧은 비밀번호 → 거절")
    st, mem = call("GET", f"/api/projects/{pid}/members", headers=O)
    check([m["role"] for m in mem["members"] if m["id"] == mid] == ["surveyor"], "거절되면 역할도 그대로")
    st, me = call("GET", f"/api/projects/{pid}/me", headers={"x-session": sv["token"]})
    check(st == 200, "거절되면 세션도 그대로")
    # PIN 새로 정하기 → 그 사람의 로그인 끊김
    st, r = call("POST", f"/api/projects/{pid}/members/{mid}", {"secret": "2468"}, O)
    st, me = call("GET", f"/api/projects/{pid}/me", headers={"x-session": sv["token"]})
    check(st == 401, "PIN 새로 정하면 기존 기기 로그인 끊김")
    # PIN 바꾸기 — 틀린 지금 PIN 5번이면 로그아웃·잠금
    st, lg = call("POST", f"/api/projects/{pid}/login", {"name": "조사1", "secret": "2468"})
    S = {"x-session": lg["token"]}
    st2, lg2 = call("POST", f"/api/projects/{pid}/login", {"name": "조사1", "secret": "2468"})
    codes = [call("POST", f"/api/projects/{pid}/secret", {"old": f"000{i}", "new": "9999"}, S)[0] for i in range(5)]
    check(codes == [403, 403, 403, 403, 401], "PIN 바꾸기 틀린 횟수 — 5번째에 로그아웃", codes)
    st, r = call("POST", f"/api/projects/{pid}/login", {"name": "조사1", "secret": "2468"})
    check(st == 429, "그 뒤 로그인 잠김")
    st, mem = call("GET", f"/api/projects/{pid}/members", headers=O)
    check([m["locked"] for m in mem["members"] if m["id"] == mid] == [True], "회원 목록에 잠김 표시")
    st, r = call("POST", f"/api/projects/{pid}/members/{mid}", {"unlock": True}, O)
    st, lg = call("POST", f"/api/projects/{pid}/login", {"name": "조사1", "secret": "2468"})
    check(st == 200, "관리자가 잠금 풀기")
    st, r = call("POST", f"/api/projects/{pid}/secret", {"old": "2468", "new": "8642"}, {"x-session": lg["token"]})
    st_me, _ = call("GET", f"/api/projects/{pid}/me", headers={"x-session": lg["token"]})
    check(st == 200 and st_me == 200, "PIN 바꾸기 성공 — 이 기기는 그대로")
    # owner 잠금 — 남이 틀린 비밀번호로 잠가도 owner 가 자기 세션으로 풀 수 있다
    for i in range(5):
        call("POST", f"/api/projects/{pid}/login", {"name": "주인", "secret": f"wrong-{i}-xx"})
    st, r = call("POST", f"/api/projects/{pid}/login", {"name": "주인", "secret": "owner-pass-7"})
    check(st == 429, "owner 도 틀리면 잠김")
    oid = [m["id"] for m in call("GET", f"/api/projects/{pid}/members", headers=O)[1]["members"] if m["role"] == "owner"][0]
    st, r = call("POST", f"/api/projects/{pid}/members/{oid}", {"unlock": True, "status": "suspended"}, O)
    check(st == 403, "owner 계정은 잠금 풀기 말고는 못 바꿈")
    st, r = call("POST", f"/api/projects/{pid}/members/{oid}", {"unlock": True}, O)
    st, r = call("POST", f"/api/projects/{pid}/login", {"name": "주인", "secret": "owner-pass-7"})
    check(st == 200, "owner 가 자기 잠금 풀기")
    # 초대 코드 — 이름이 겹쳐 실패하면 다시 쓸 수 있고, 성공하면 끝
    code = call("POST", f"/api/projects/{pid}/invite", headers=O)[1]["code"]
    st, r = call("POST", f"/api/projects/{pid}/accept", {"code": code, "name": "조사1", "password": "admin-pass-1"})
    check(st == 409, "초대 수락 — 이름 겹침")
    st, r = call("POST", f"/api/projects/{pid}/accept", {"code": code, "name": "부관A", "password": "admin-pass-1"})
    check(st == 201, "같은 코드로 다시 수락")
    st, r2 = call("POST", f"/api/projects/{pid}/accept", {"code": code, "name": "부관B", "password": "admin-pass-1"})
    check(st == 403, "쓴 초대 코드는 다시 못 씀")
    A = r["token"]
    # 양식 — ps. 세션은 종이 원본 지우기 못 함, 양식을 지우면 프로젝트에서도 빠짐
    st, f = call("POST", "/api/forms", {"definition": {"title": "보강 양식", "fields": [{"key": "a", "label": "a", "type": "text"}]}})
    fid, ak = f["id"], f["admin_key"]
    call("POST", f"/api/projects/{pid}/forms", {"form_id": fid, "admin_key": ak, "title": "보강 양식"}, O)
    st, r = call("DELETE", f"/api/forms/{fid}/sheets/abcdefgh12", headers={"x-admin-key": f"ps.{pid}.{A}"})
    check(st == 403, "ps. 세션은 종이 원본 지우기 못 함")
    st, r = call("DELETE", f"/api/forms/{fid}", headers={"x-admin-key": ak})
    st, fl = call("GET", f"/api/projects/{pid}/forms", headers=O)
    check(st == 200 and fl["forms"] == [], "양식을 지우면 프로젝트 목록에서도 빠짐")
    call("DELETE", f"/api/projects/{pid}", headers=O)


def manage_flow():
    """사업관리 — 소속·자격번호 채우기, 공지, 검수(보완 요청), 조사 기간 자동 닫기, 배정, 권한 넘기기, 활동 기록, 일괄 등록, 현황·실적표."""
    import io
    import tempfile
    import time
    from datetime import date, timedelta
    import openpyxl
    from core import fieldctx, forms, projects
    print("\n— 사업관리: 공지·검수·기간·배정·넘기기·활동 기록·일괄 등록·현황")
    with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
        reg1 = forms.FormRegistry(Path(d1) / "forms.json", Path(d1) / "forms")
        reg2 = forms.FormRegistry(Path(d2) / "forms.json", Path(d2) / "forms")
        st1, st2 = projects.ProjectStore(Path(d1) / "projects.json"), projects.ProjectStore(Path(d2) / "projects.json")
        pc = projects.ProjectClient(ORIGIN, "", user_agent="AutoData-helper/e2e")
        fc = forms.CloudClient(ORIGIN, "", user_agent="AutoData-helper/e2e")
        pid = projects.create(st1, pc, "사업관리 시험", "박관리", "owner-pass-9")["id"]
        O = st1.get(pid)["token"]
        H = {"x-session": O}
        boxes = [{"field": "조사자", "type": "text"}, {"field": "소속", "type": "text"}, {"field": "자격번호", "type": "text"},
                 {"field": "조사구역", "type": "text"}, {"field": "개체수", "type": "number"}]
        f = forms.publish(reg1, fc, "관리양식", boxes, None, title="관리 시험 양식")
        fid, wk = f["id"], f["write_key"]
        f = reg1.get(fid)                                  # 관리 키는 이 PC 의 목록에만
        check(set((f["definition"].get("locks") or {}).keys()) >= {"surveyor", "org", "license"}, "양식: 조사자·소속·자격번호 칸 잠금")
        projects.add_form(st1, pc, reg1, pid, fid)
        (reg1.folder(fid) / "zones.json").write_text(json.dumps([{"name": n, "code": "", "kind": "point", "pt": [127, 36], "buf": 50} for n in ("A1", "A2", "B1")]), encoding="utf-8")
        jc = projects.overview(st1, pc, reg1, pid)["join_url"].split("j=")[1]

        # 1. 가입할 때 소속 · 관리자가 정한 자격번호 → 기록 칸을 채움
        st, sv = call("POST", f"/api/projects/{pid}/join", {"code": jc, "name": "김하늘", "pin": "2468", "org": "하늘생태"})
        S, smid = sv["token"], sv["member"]["id"]
        check(st == 201 and sv["member"]["org"] == "하늘생태", "가입할 때 소속")
        st, r = call("POST", f"/api/projects/{pid}/members/{smid}", {"license": "자연-123"}, H)
        check(st == 200 and r["member"]["license"] == "자연-123", "관리자가 자격번호 적기")
        def send(eid, vals, tok, rep=None, created="2026-12-10T01:00:00.000Z"):
            meta = {"fs": {"sv": {}}}
            if rep:
                meta["replaces"] = rep
            return call("POST", f"/api/forms/{fid}/entries?k={wk}", {"id": eid, "client_id": "ph", "created": created, "values": vals, "meta": meta, "photos": {}},
                        {"x-member": f"{pid}.{tok}"})
        send("mgmtentry00001", {"조사자": "아무개", "소속": "가짜", "자격번호": "x", "조사구역": "A1", "개체수": 3}, S)
        e = fc.entries(fid, f["admin_key"])["entries"][0]["values"]
        check(e["조사자"] == "김하늘" and e["소속"] == "하늘생태" and e["자격번호"] == "자연-123", "회원 기록: 조사자·소속·자격번호를 회원 정보로")

        # 2. 공지 — 포털(me)·입력 페이지에, 양식을 빼면 사라짐
        st, r = call("POST", f"/api/projects/{pid}/settings", {"notice": "12일은 비 예보로 조사 쉼"}, H)
        check(st == 200 and r["project"]["notice"] == "12일은 비 예보로 조사 쉼", "공지 올리기")
        me = call("GET", f"/api/projects/{pid}/me", headers={"x-session": S})[1]
        check(me["project"]["notice"].startswith("12일은") and me["member"]["org"] == "하늘생태", "조사자 포털에 공지")
        st, page = call("GET", f"/f/{fid}?k={wk}")
        check(st == 200 and "12일은 비 예보로 조사 쉼" in page.decode("utf-8"), "입력 페이지에 공지")

        # 3. 검수 — 보완 요청 → 조사자 '내 기록'에 메모 → 고쳐 보냄 → 보완해 보냄 → 승인 → 다른 관리자 PC 에도
        forms.sync(reg1, fc, fid)
        r = fieldctx.request_fix(reg1, fid, "mgmtentry00001", "박관리", "개체수 다시 세어 주세요", fc)
        check(r["state"] == "fix" and not r["warn"], "보완 요청(웹에 알림)")
        mine = call("GET", f"/api/forms/{fid}/mine", headers={"x-member": f"{pid}.{S}"})[1]
        check(mine["reviews"] and mine["reviews"][0]["status"] == "fix" and mine["reviews"][0]["note"] == "개체수 다시 세어 주세요",
              "조사자 '내 기록'에 보완 요청 메모")
        st, _ = call("POST", f"/api/forms/{fid}/reviews", {"items": [{"root": "mgmtentry00001", "status": "ok"}]}, {"x-session": S})
        check(st == 403, "관리 키 없이는 검수 못 적음")
        send("mgmtentry00002", {"조사구역": "A1", "개체수": 5}, S, rep="mgmtentry00001")
        forms.sync(reg1, fc, fid)
        cur, _ = forms.current_records(reg1.load_entries(fid))
        ap = fieldctx.load_approvals(reg1, fid)
        check(fieldctx.review_of(cur[0], ap)["state"] == "resub", "고쳐 보내면 '보완해 보냄'(검토 차례)")
        a = fieldctx.approve(reg1, fid, "mgmtentry00002", "박관리", fc)
        check(a["valid"] and fieldctx.review_of(cur[0], fieldctx.load_approvals(reg1, fid))["state"] == "ok", "승인")
        code = pc.invite(pid, O)["code"]
        projects.login(st2, pc, reg2, pid, "최부관", "sub-pass-99", code)
        projects.import_form(st2, pc, reg2, pid, fid)
        forms.sync(reg2, fc, fid)
        cur2, _ = forms.current_records(reg2.load_entries(fid))
        rv2 = fieldctx.review_of(cur2[0], fieldctx.load_approvals(reg2, fid))
        check(rv2["state"] == "ok" and rv2["name"] == "박관리", "다른 관리자 PC 에도 검수 상태")

        # 4. 배정 — 조사자 '내 할 일'
        st, r = call("POST", f"/api/projects/{pid}/members/{smid}", {"assign": {"zones": "A1, A2", "from": "2026-12-01", "to": "2026-12-20", "note": "오전"}}, H)
        check(st == 200 and r["member"]["assign"]["zones"] == "A1, A2", "배정 적기")
        me = call("GET", f"/api/projects/{pid}/me", headers={"x-session": S})[1]
        check(me["member"]["assign"]["to"] == "2026-12-20", "조사자 포털에 배정")
        st, _ = call("POST", f"/api/projects/{pid}/members/{smid}", {"assign": {"from": "2026-13-01"}}, H)
        check(st == 400, "배정 날짜 형식 검사")
        st, _ = call("POST", f"/api/projects/{pid}/members/{smid}", {"assign": {"zones": "X"}}, {"x-session": S})
        check(st == 403, "조사자는 배정 못 바꿈")

        # 5. 일괄 등록 — CSV·엑셀 명단, 처음 PIN, 처음 로그인하면 바꾸라고
        csv_b = "이름,소속,자격번호\n이나래,나래연구소,L-1\n김하늘,중복,\n박1,a,\n박2,a,\n박3,a,\n박4,a,\n박5,a,\n".encode("cp949")
        roster = projects.parse_roster(csv_b, "명단.csv")
        check(len(roster) == 7 and roster[0] == {"name": "이나래", "org": "나래연구소", "license": "L-1"}, "명단 읽기(CSV·CP949)")
        wb = openpyxl.Workbook(); ws = wb.active; ws.append(["성명", "기관", "자격증번호"]); ws.append(["정엑셀", "엑셀소", "E-9"])
        bio = io.BytesIO(); wb.save(bio)
        check(projects.parse_roster(bio.getvalue(), "r.xlsx") == [{"name": "정엑셀", "org": "엑셀소", "license": "E-9"}], "명단 읽기(엑셀, 다른 머리글)")
        r = projects.bulk_register(st1, pc, pid, roster)
        check(len(r["created"]) == 6 and len(r["skipped"]) == 1 and all(len(x["pin"]) == 6 for x in r["created"]), "일괄 등록(5명씩 나눠, 겹친 이름 건너뜀)")
        nr = next(x for x in r["created"] if x["name"] == "이나래")
        st, lg = call("POST", f"/api/projects/{pid}/login", {"name": "이나래", "secret": nr["pin"]})
        check(st == 200 and lg["member"]["must_change"] and lg["member"]["org"] == "나래연구소", "처음 PIN 으로 로그인 — 바꾸라는 표시")
        call("POST", f"/api/projects/{pid}/secret", {"old": nr["pin"], "new": "1357"}, {"x-session": lg["token"]})
        me = call("GET", f"/api/projects/{pid}/me", headers={"x-session": lg["token"]})[1]
        check(not me["member"]["must_change"], "PIN 을 바꾸면 표시가 없어짐")
        send("mgmtentry00003", {"조사구역": "A2", "개체수": 1}, lg["token"], created="2026-12-11T01:00:00.000Z")
        st, _ = call("POST", f"/api/projects/{pid}/members/bulk", {"members": [{"name": "몰래"}]}, {"x-session": S})
        check(st == 403, "조사자는 일괄 등록 못 함")

        # 6. 진행 현황 · 실적표
        call("POST", f"/api/projects/{pid}/settings", {"goal": 4}, H)
        dsh = projects.dashboard(st1, pc, reg1, pid, do_sync=True)
        ppl = {x["name"]: x for x in dsh["people"]}
        check(dsh["totals"]["records"] == 2 and dsh["rate"] == 50.0 and ppl["김하늘"]["ok"] == 1 and ppl["이나래"]["records"] == 1,
              "진행 현황: 조사자별 기록·승인·목표 대비")
        check(dsh["uncovered"] == ["B1"] and ppl["김하늘"]["assign_left"] == ["A2"] and "박3" in ppl and ppl["박3"]["records"] == 0,
              "진행 현황: 기록 없는 구역·배정 중 남은 구역·기록 없는 조사자")
        data, name = projects.report_xlsx(st1, pc, reg1, pid)
        wb = openpyxl.load_workbook(io.BytesIO(data))
        check(wb.sheetnames == ["조사자별 실적", "날짜별", "조사구역별", "통합 기록"] and name.endswith(".xlsx")
              and wb["통합 기록"].max_row == 3 and wb["조사자별 실적"]["A2"].value == "김하늘", "실적표 엑셀(4장)")

        # 7. 만든 사람 넘기기
        a_mid = st2.get(pid)["member_id"]
        st, _ = call("POST", f"/api/projects/{pid}/transfer", {"member_id": smid}, H)
        check(st == 400, "조사자에게는 못 넘김")
        st, _ = call("POST", f"/api/projects/{pid}/transfer", {"member_id": a_mid}, {"x-session": st2.get(pid)["token"]})
        check(st == 403, "부관리자는 넘기기 못 함")
        r = projects.transfer(st1, pc, pid, a_mid)
        ms = {m["name"]: m["role"] for m in pc.members(pid, O)["members"]}
        check(ms["최부관"] == "owner" and ms["박관리"] == "admin" and st1.get(pid)["role"] == "admin", "만든 사람 넘기기(나는 부관리자로)")
        st, _ = call("POST", f"/api/projects/{pid}/invite", headers=H)
        check(st == 403, "넘긴 뒤에는 초대 못 함(만든 사람만)")

        # 8. 활동 기록
        au = call("GET", f"/api/projects/{pid}/audit", headers=H)[1]["items"]
        acts = [x["action"] for x in au]
        check({"가입", "설정", "회원 바꾸기", "조사자 일괄 등록", "만든 사람 넘기기", "양식 넣기", "PIN 바꿈", "부관리자 초대 수락"} <= set(acts)
              and au[0]["seq"] > au[-1]["seq"], "활동 기록(최근 순)")
        st, _ = call("GET", f"/api/projects/{pid}/audit", headers={"x-session": S})
        check(st == 403, "조사자는 활동 기록 못 봄")

        # 9. 조사 기간 — 시작>끝 거절, 끝난 날이 지나면 입력 자동 닫힘
        NO = {"x-session": st2.get(pid)["token"]}
        st, _ = call("POST", f"/api/projects/{pid}/settings", {"start": "2026-12-20", "end": "2026-12-01"}, NO)
        check(st == 400, "기간 시작이 끝보다 늦으면 거절")
        y = (date.today() - timedelta(days=2)).isoformat()
        st, r = call("POST", f"/api/projects/{pid}/settings", {"start": "2026-12-01", "end": y}, NO)
        check(st == 200 and r["project"]["end"] == y, "조사 기간 적기")
        closed = False
        for _ in range(20):
            time.sleep(0.5)
            if fc.entries(fid, f["admin_key"], since=10 ** 12)["closed"]:
                closed = True
                break
        check(closed, "끝난 날이 지나면 프로젝트 양식 입력이 닫힘(알람)")
        me = call("GET", f"/api/projects/{pid}/me", headers=NO)[1]
        check(me["project"]["ended"], "기간 끝 표시")
        st, _ = call("POST", f"/api/projects/{pid}/settings", {"end": "2027-02-31"}, NO)
        check(st == 400, "없는 날짜(2월 31일) 거절")
        st, r = call("POST", f"/api/projects/{pid}/settings", {"end": (date.today() + timedelta(days=30)).isoformat()}, NO)
        check(st == 200 and not r["project"]["ended"] and not fc.entries(fid, f["admin_key"], since=10 ** 12)["closed"],
              "기간을 늘리면 끝나서 닫았던 양식을 다시 엶")
        # 로그인 전에 보낸 원본을 로그인한 뒤 고친 기록 — 보완 요청이 '내 기록'에 보임
        call("POST", f"/api/forms/{fid}/entries?k={wk}", {"id": "mgmtanon000001", "client_id": "shared", "created": "2026-12-12T01:00:00.000Z",
             "values": {"개체수": 1}, "meta": {}, "photos": {}})
        call("POST", f"/api/forms/{fid}/entries?k={wk}", {"id": "mgmtanon000002", "client_id": "shared", "created": "2026-12-12T02:00:00.000Z",
             "values": {"개체수": 2}, "meta": {"replaces": "mgmtanon000001", "fs": {"sv": {}}}, "photos": {}}, {"x-member": f"{pid}.{S}"})
        forms.sync(reg1, fc, fid)
        fieldctx.request_fix(reg1, fid, "mgmtanon000002", "박관리", "구역을 적어 주세요", fc)
        mine = call("GET", f"/api/forms/{fid}/mine", headers={"x-member": f"{pid}.{S}"})[1]
        check(any(r["note"] == "구역을 적어 주세요" for r in mine["reviews"]), "로그인 전 원본을 고친 기록의 보완 요청도 '내 기록'에")
        # 검수 취소는 다른 관리자 PC 에도
        fieldctx.unapprove(reg1, fid, "mgmtanon000002", fc)
        forms.sync(reg2, fc, fid)
        cur2, _ = forms.current_records(reg2.load_entries(fid))
        e2 = next(c for c in cur2 if c["id"] == "mgmtanon000002")
        check(fieldctx.review_of(e2, fieldctx.load_approvals(reg2, fid))["state"] == "", "검수 취소가 다른 PC 에도")
        call("POST", f"/api/projects/{pid}/settings", {"notice": ""}, NO)
        st, page = call("GET", f"/f/{fid}?k={wk}")
        check("12일은 비 예보" not in page.decode("utf-8"), "공지 내리면 입력 페이지에서도 사라짐")
        pc.destroy(pid, st2.get(pid)["token"])
        forms.delete(reg1, fc, fid)
    print(f"\n모두 통과 — {ok_n}개")


if __name__ == "__main__":
    if sys.argv[2:3] == ["manage"]:
        manage_flow()
        raise SystemExit
    main()
    review_fixes()
    helper_flow()
    manage_flow()
