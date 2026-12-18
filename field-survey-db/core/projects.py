"""조사 프로젝트 — 관리자(만든 사람)·부관리자·조사자 계정과 프로젝트에 넣은 양식(worker/index.js 의 ProjectRoom).

흐름
  · 관리자: 도우미에서 프로젝트를 만든다(이름·비밀번호) → 만든 사람(owner). 양식을 프로젝트에 넣으면 조사자 포털에 나타난다.
  · 조사자: 가입 링크(/p/<프로젝트>?j=<가입 코드>)에서 이름+PIN 으로 가입 → 어느 휴대전화에서든 로그인해 기록하고 '내 기록'을 고친다.
  · 부관리자: 만든 사람이 초대 코드를 주면 자기 PC 의 도우미에서 '프로젝트 참여'로 수락한다. 그 PC 는 관리 키 없이
    프로젝트 세션('ps.<프로젝트>.<세션>')으로 기록을 가져오고, 만든 사람이 부관리자를 빼면 바로 못 가져간다.
    양식을 받아 올 때 템플릿(template.json)·조사표 PDF 도 함께 받아 엑셀·PDF 를 그 PC 에서 만든다.

이 PC 에 두는 것: data/projects.json — [{id, title, origin, role, member_id, name, token, portal, joined}]
  token 은 이 PC 의 로그인(세션) — forms.json 의 관리 키처럼 이 PC 안에만 둔다. 화면에는 주지 않는다.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from datetime import datetime
from pathlib import Path

from core import forms
from core.forms import CloudClient, FormsError, _atomic_write, _read_text

_PID = re.compile(r"^[a-z0-9]{6,32}$")
FILES = ("template.json", "template.pdf")      # 다른 관리자 PC 가 엑셀·PDF 를 만들 때 필요한 파일


def valid_pid(pid: str) -> bool:
    return bool(pid) and _PID.match(pid) is not None


def parse_project_url(text: str) -> tuple[str, str, str]:
    """'https://서버/p/<프로젝트>?j=…' 또는 그냥 주소 → (서버 주소, 프로젝트 id, 가입 코드)."""
    u = urllib.parse.urlparse(str(text or "").strip())
    m = re.match(r"^/p/([a-z0-9]{6,32})/?$", u.path or "")
    if u.scheme not in ("http", "https") or not u.netloc or not m:
        raise FormsError("프로젝트 주소가 맞지 않습니다 — 'https://…/p/…' 형식의 주소를 붙여 넣으세요.")
    code = (urllib.parse.parse_qs(u.query).get("j") or [""])[0]
    return f"{u.scheme}://{u.netloc}", m.group(1), code


class ProjectClient(CloudClient):
    """오토다타 웹의 프로젝트 API. 세션이 필요한 요청은 x-session 머리글로."""

    def _s(self, token: str) -> dict:
        return {"x-session": token}

    def create(self, title: str, name: str, password: str) -> dict:   # type: ignore[override]
        h = {"x-publish-key": self.publish_key} if self.publish_key else {}
        return self._json("POST", "/api/projects", {"title": title, "name": name, "password": password}, h)

    def login(self, pid: str, name: str, secret: str) -> dict:
        return self._json("POST", f"/api/projects/{pid}/login", {"name": name, "secret": secret})

    def accept(self, pid: str, code: str, name: str, password: str) -> dict:
        return self._json("POST", f"/api/projects/{pid}/accept", {"code": code, "name": name, "password": password})

    def logout(self, pid: str, token: str) -> dict:
        return self._json("POST", f"/api/projects/{pid}/logout", headers=self._s(token))

    def me(self, pid: str, token: str) -> dict:
        return self._json("GET", f"/api/projects/{pid}/me", headers=self._s(token))

    def members(self, pid: str, token: str) -> dict:
        return self._json("GET", f"/api/projects/{pid}/members", headers=self._s(token))

    def set_member(self, pid: str, token: str, member_id: str, changes: dict) -> dict:
        return self._json("POST", f"/api/projects/{pid}/members/{member_id}", changes, self._s(token))

    def invite(self, pid: str, token: str) -> dict:
        return self._json("POST", f"/api/projects/{pid}/invite", headers=self._s(token))

    def settings(self, pid: str, token: str, changes: dict) -> dict:
        return self._json("POST", f"/api/projects/{pid}/settings", changes, self._s(token))

    def change_secret(self, pid: str, token: str, old: str, new: str) -> dict:
        return self._json("POST", f"/api/projects/{pid}/secret", {"old": old, "new": new}, self._s(token))

    def forms(self, pid: str, token: str) -> dict:
        return self._json("GET", f"/api/projects/{pid}/forms", headers=self._s(token))

    def add_form(self, pid: str, token: str, form_id: str, admin_key: str, title: str) -> dict:
        return self._json("POST", f"/api/projects/{pid}/forms", {"form_id": form_id, "admin_key": admin_key, "title": title}, self._s(token))

    def remove_form(self, pid: str, token: str, form_id: str) -> dict:
        return self._json("DELETE", f"/api/projects/{pid}/forms/{form_id}", headers=self._s(token))

    def put_file(self, pid: str, token: str, form_id: str, name: str, data: bytes, mime: str) -> dict:
        _, _, payload = self._request("PUT", f"/api/projects/{pid}/forms/{form_id}/files/{name}", headers=self._s(token),
                                      raw=data, raw_type=mime)
        return json.loads(payload.decode("utf-8") or "{}")

    def get_file(self, pid: str, token: str, form_id: str, name: str) -> bytes:
        _, _, payload = self._request("GET", f"/api/projects/{pid}/forms/{form_id}/files/{name}", headers=self._s(token))
        return payload

    def destroy(self, pid: str, token: str) -> dict:
        return self._json("DELETE", f"/api/projects/{pid}", headers=self._s(token))

    def transfer(self, pid: str, token: str, member_id: str) -> dict:
        return self._json("POST", f"/api/projects/{pid}/transfer", {"member_id": member_id}, self._s(token))

    def audit(self, pid: str, token: str, before: int = 0) -> dict:
        q = f"?before={int(before)}" if before else ""
        return self._json("GET", f"/api/projects/{pid}/audit{q}", headers=self._s(token))

    def bulk(self, pid: str, token: str, members: list[dict]) -> dict:
        return self._json("POST", f"/api/projects/{pid}/members/bulk", {"members": members}, self._s(token))


class ProjectStore:
    """data/projects.json — 이 PC 가 로그인한 프로젝트들."""

    def __init__(self, path):
        self.path = Path(path)

    def list(self) -> list[dict]:
        with forms._WRITE_LOCK:
            try:
                raw = json.loads(_read_text(self.path))
            except FileNotFoundError:
                return []
            except (ValueError, FormsError):
                return []
            return [p for p in raw.get("projects", []) if isinstance(p, dict) and valid_pid(str(p.get("id", "")))]

    def get(self, pid: str) -> dict | None:
        return next((p for p in self.list() if p["id"] == pid), None)

    def put(self, p: dict) -> None:
        with forms._WRITE_LOCK:
            items = [x for x in self.list() if x["id"] != p["id"]]
            items.insert(0, p)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(self.path, json.dumps({"projects": items}, ensure_ascii=False, indent=1))

    def remove(self, pid: str) -> None:
        with forms._WRITE_LOCK:
            items = [x for x in self.list() if x["id"] != pid]
            _atomic_write(self.path, json.dumps({"projects": items}, ensure_ascii=False, indent=1))


def public(p: dict) -> dict:
    """화면에 주는 정보 — 세션 토큰은 빼고."""
    return {k: v for k, v in p.items() if k != "token"}


def _record(origin: str, pid: str, r: dict, title: str = "") -> dict:
    m = r.get("member") or {}
    return {"id": pid, "title": title or (r.get("project") or {}).get("title") or "", "origin": origin.rstrip("/"),
            "role": m.get("role", ""), "member_id": m.get("id", ""), "name": m.get("name", ""), "token": r["token"],
            "portal": f"{origin.rstrip('/')}/p/{pid}", "joined": datetime.now().isoformat(timespec="seconds")}


def create(store: ProjectStore, client: ProjectClient, title: str, name: str, password: str) -> dict:
    r = client.create(title, name, password)
    if not valid_pid(str(r.get("id") or "")) or not r.get("token"):
        raise FormsError("오토다타 웹의 응답이 올바르지 않습니다(서버가 아직 프로젝트를 모르는 예전 판일 수 있습니다 — 서버를 새로 배포하세요).")
    p = _record(client.origin, r["id"], r, title)
    store.put(p)
    return public(p)


def login(store: ProjectStore, client: ProjectClient, registry: forms.FormRegistry, pid: str, name: str, secret: str,
          code: str = "") -> dict:
    """다른 PC 의 관리자: 프로젝트에 로그인(code 가 있으면 부관리자 초대 수락). 조사자 계정은 도우미에 로그인하지 않는다."""
    r = client.accept(pid, code, name, secret) if code else client.login(pid, name, secret)
    if (r.get("member") or {}).get("role") not in ("owner", "admin"):
        try:
            client.logout(pid, r.get("token", ""))
        except FormsError:
            pass
        raise FormsError("조사자 계정입니다 — 도우미에는 관리자·부관리자만 로그인합니다. 조사자는 휴대전화의 프로젝트 주소로 로그인하세요.")
    p = _record(client.origin, pid, r)
    store.put(p)
    for f in registry.list():                   # 다시 로그인하면 이 PC 가 받아 온 프로젝트 양식의 'ps.' 값도 새 세션으로
        if f.get("project") == pid and forms.is_project_copy(f):
            registry.update(f["id"], admin_key=f"ps.{pid}.{p['token']}")
    return public(p)


def need(store: ProjectStore, pid: str) -> dict:
    p = store.get(pid) if valid_pid(pid) else None
    if not p:
        raise FormsError("이 PC 가 로그인한 프로젝트가 아닙니다.", 404)
    return p


def overview(store: ProjectStore, client: ProjectClient, registry: forms.FormRegistry, pid: str) -> dict:
    """프로젝트 화면 — 내 정보·회원·양식(이 PC 에 있는지·받아 올 수 있는지)."""
    p = need(store, pid)
    try:
        me = client.me(pid, p["token"])
    except FormsError as e:
        if e.code == 401:
            raise FormsError("이 PC 의 프로젝트 로그인이 끊겼습니다 — 다시 로그인하세요.", 401) from None
        raise
    if me["member"]["role"] != p.get("role") or me["project"].get("title") != p.get("title"):
        p.update(role=me["member"]["role"], title=me["project"].get("title") or p.get("title"))
        store.put(p)
    mem, remote = [], []
    if me["member"]["role"] in ("owner", "admin"):          # 회원·양식 목록은 함께 묻는다(화면이 빨리 뜨게)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as ex:
            fm, ff = ex.submit(client.members, pid, p["token"]), ex.submit(client.forms, pid, p["token"])
            mem, remote = fm.result().get("members", []), ff.result().get("forms", [])
    local = {f["id"]: f for f in registry.list()}
    out_forms = []
    for f in remote:
        lf = local.get(f["id"])
        out_forms.append({"id": f["id"], "title": f["title"], "added": f.get("added"), "files": [x["name"] for x in f.get("files", [])],
                          "here": bool(lf), "copy": bool(lf and forms.is_project_copy(lf)),
                          "url": f"{p['origin']}/f/{f['id']}?k={f['write_key']}"})
    addable = [{"id": f["id"], "title": f.get("title") or f["id"]} for f in local.values()
               if not f.get("project") and not forms.is_project_copy(f) and str(f.get("origin") or "").rstrip("/") == p["origin"]
               and not f.get("web_cleared")]
    return {"project": public(p), "me": me["member"], "settings": me["project"], "join_url": me.get("join_url", ""),
            "portal": me.get("portal", p["portal"]), "members": mem, "forms": out_forms, "addable": addable}


def add_form(store: ProjectStore, client: ProjectClient, registry: forms.FormRegistry, pid: str, form_id: str) -> dict:
    """이 PC 에서 만든 양식을 프로젝트에 넣고, 다른 관리자 PC 가 쓸 템플릿·조사표 PDF 를 맡긴다."""
    p = need(store, pid)
    f = registry.get(form_id) if forms.valid_id(form_id) else None
    if not f:
        raise FormsError("없는 양식입니다.", 404)
    if forms.is_project_copy(f):
        raise FormsError("다른 PC 에서 받아 온 양식입니다 — 양식을 만든 PC 에서 넣으세요.")
    if str(f.get("origin") or "").rstrip("/") != p["origin"]:
        raise FormsError("양식과 프로젝트가 다른 서버에 있습니다 — 같은 서버의 양식만 넣을 수 있습니다.")
    client.add_form(pid, p["token"], form_id, f["admin_key"], f.get("title") or "")
    sent = []
    for name in FILES:
        path = registry.root / form_id / name
        if path.exists():
            client.put_file(pid, p["token"], form_id, name, path.read_bytes(),
                            "application/pdf" if name.endswith(".pdf") else "application/json")
            sent.append(name)
    registry.update(form_id, project=pid, project_title=p.get("title", ""))
    return {"ok": True, "files": sent}


def remove_form(store: ProjectStore, client: ProjectClient, registry: forms.FormRegistry, pid: str, form_id: str) -> dict:
    p = need(store, pid)
    client.remove_form(pid, p["token"], form_id)
    f = registry.get(form_id)
    if f and not forms.is_project_copy(f):
        registry.update(form_id, project="", project_title="")
    return {"ok": True}


def import_form(store: ProjectStore, client: ProjectClient, registry: forms.FormRegistry, pid: str, form_id: str) -> dict:
    """다른 PC 에서 만든 프로젝트 양식을 이 PC 로 — 관리 키 대신 프로젝트 세션으로 가져오고, 템플릿·PDF 도 받는다."""
    p = need(store, pid)
    if not forms.valid_id(form_id):
        raise FormsError("양식 id 가 맞지 않습니다.")
    if registry.get(form_id):
        raise FormsError("이미 이 PC 에 있는 양식입니다.")
    remote = {f["id"]: f for f in client.forms(pid, p["token"]).get("forms", [])}
    rf = remote.get(form_id)
    if not rf:
        raise FormsError("이 프로젝트의 양식이 아닙니다.", 404)
    key = f"ps.{pid}.{p['token']}"
    fc = CloudClient(p["origin"], "", timeout=client.timeout, user_agent=client.user_agent)
    head = fc.entries(form_id, key, since=10 ** 12)          # 기록 없이 양식 정의·닫힘만
    definition = head.get("definition") or {}
    files = {}
    for name in FILES:
        if any(x["name"] == name for x in rf.get("files", [])):
            files[name] = client.get_file(pid, p["token"], form_id, name)
    form = {"id": form_id, "title": definition.get("title") or rf["title"], "template": (json.loads(files["template.json"]).get("name")
            if "template.json" in files else rf["title"]), "gps": bool(definition.get("gps")), "origin": p["origin"],
            "share_url": f"{p['origin']}/f/{form_id}?k={rf['write_key']}", "write_key": rf["write_key"], "admin_key": key,
            "created": head.get("created") or definition.get("created") or "", "closed": bool(head.get("closed")),
            "closed_at": head.get("closed_at") or "", "count": 0, "last_seq": 0, "synced": "", "definition": definition,
            "has_pdf": "template.pdf" in files, "view_pages": len((definition.get("view") or {}).get("pages") or []),
            "project": pid, "project_title": p.get("title", ""), "imported": datetime.now().isoformat(timespec="seconds")}
    folder = registry.folder(form_id)
    for name, data in files.items():
        _atomic_write(folder / name, data)
    registry.save_entries(form_id, [])
    registry.add(form)
    return forms.public_dto(form)


def logout(store: ProjectStore, client: ProjectClient, pid: str) -> dict:
    p = need(store, pid)
    try:
        client.logout(pid, p["token"])
    except FormsError:
        pass                                    # 서버에 닿지 않아도 이 PC 에서는 지운다
    store.remove(pid)
    return {"ok": True}


# ---------------------------------------------------------------- 조사자 일괄 등록(명단 엑셀·CSV)

_COLS = {"name": ("이름", "성명", "조사자", "조사원", "name"), "org": ("소속", "기관", "소속기관", "org"),
         "license": ("자격번호", "자격", "자격증", "자격증번호", "license")}


def parse_roster(data: bytes, filename: str) -> list[dict]:
    """명단 파일 → [{name, org, license}]. 머리글에서 이름·소속·자격번호 열을 찾고, 머리글이 없으면 첫 열을 이름으로."""
    import csv
    import io
    rows: list[list[str]] = []
    if filename.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as e:  # noqa: BLE001 (손상된 파일 등)
            raise FormsError(f"엑셀 파일을 읽지 못했습니다: {e}") from None
        for r in wb.worksheets[0].iter_rows(values_only=True):
            rows.append(["" if v is None else str(v).strip() for v in r])
            if len(rows) > 2000:
                break
    else:
        text = None
        for enc in ("utf-8-sig", "cp949"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise FormsError("명단 파일의 글자 인코딩을 알 수 없습니다(UTF-8·CP949).")
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text))][:2001]
    rows = [r for r in rows if any(r)]
    if not rows:
        raise FormsError("명단이 비어 있습니다.")
    head = [re.sub(r"\s", "", c).lower() for c in rows[0]]
    col = {}
    for k, names in _COLS.items():
        for i, h in enumerate(head):
            if any(h == n.lower() or h.startswith(n.lower()) for n in names) and i not in col.values():
                col[k] = i
                break
    body = rows[1:] if "name" in col else rows
    col.setdefault("name", 0)
    out, seen = [], set()
    for r in body:
        g = lambda k: (r[col[k]] if k in col and col[k] < len(r) else "").strip()   # noqa: E731
        name = " ".join(g("name").split())[:30]
        if not name or name.replace(" ", "") in seen:
            continue
        seen.add(name.replace(" ", ""))
        out.append({"name": name, "org": g("org")[:60], "license": g("license")[:40]})
    if not out:
        raise FormsError("명단에서 이름을 찾지 못했습니다 — 첫 줄에 '이름' 머리글을 두세요.")
    if len(out) > 300:
        raise FormsError("한 번에 300명까지 등록할 수 있습니다.")
    return out


def bulk_register(store: ProjectStore, client: ProjectClient, pid: str, roster: list[dict]) -> dict:
    """조사자 계정을 미리 만든다 — 처음 PIN(6자리)은 이 응답에만 있다(나눠 준 뒤 조사자가 바꾼다)."""
    p = need(store, pid)
    created, skipped = [], []
    for i in range(0, len(roster), 5):
        r = client.bulk(pid, p["token"], roster[i:i + 5])
        created += r.get("created", [])
        skipped += r.get("skipped", [])
    return {"created": created, "skipped": skipped, "portal": p["portal"]}


def transfer(store: ProjectStore, client: ProjectClient, pid: str, member_id: str) -> dict:
    p = need(store, pid)
    r = client.transfer(pid, p["token"], member_id)
    p.update(role="admin")
    store.put(p)
    return r


# ---------------------------------------------------------------- 진행 현황 · 실적표(이 PC 에 받아 둔 기록으로)

def _who(e: dict) -> tuple[str, str]:
    m = e.get("meta") or {}
    mem = m.get("member") if isinstance(m.get("member"), dict) else None
    if mem and mem.get("id"):
        return "m:" + str(mem["id"]), str(mem.get("n") or m.get("sender") or "")
    name = str(m.get("sender") or "").strip()
    return "s:" + name, name or "(이름 없음)"


def _zone_key(definition: dict) -> str:
    for f in definition.get("fields", []):
        if f.get("ctx") == "zone":
            return f["key"]
    return ""


def _collect(store: ProjectStore, client: ProjectClient, registry: forms.FormRegistry, pid: str, do_sync: bool) -> dict:
    from core.context import find_zone
    from core.fieldctx import load_approvals, review_of
    ov = overview(store, client, registry, pid)
    members = {m["id"]: m for m in ov["members"]}
    flist, missing, sync_err = [], [], []
    for f in ov["forms"]:
        if not f["here"]:
            missing.append(f["title"])
            continue
        if do_sync:
            try:
                forms.sync(registry, forms.client_for(registry.get(f["id"]), client), f["id"])
            except FormsError as e:
                sync_err.append(f"{f['title']}: {e}")
        flist.append(registry.get(f["id"]))
    people: dict[str, dict] = {}
    days: dict[str, int] = {}
    zones: dict[str, dict] = {}
    rows = []
    totals = {"records": 0, "photos": 0, "ok": 0, "fix": 0, "resub": 0, "stale": 0, "wait": 0}
    for form in flist:
        fid = form["id"]
        definition = form.get("definition") or {}
        cur, _ = forms.current_records(registry.load_entries(fid))
        ap = load_approvals(registry, fid)
        zk = _zone_key(definition)
        zlist = []
        try:
            zlist = json.loads(_read_text(registry.folder(fid) / "zones.json"))
        except (OSError, ValueError, FormsError):
            pass
        for z in zlist:
            zones.setdefault(z["name"], {"name": z["name"], "code": z.get("code", ""), "n": 0, "forms": set()})["forms"].add(form.get("title") or fid)
        for e in cur:
            key, name = _who(e)
            day = forms.local_time(e.get("created", ""))[:10]
            nph = sum(1 for v in (e.get("photos") or {}).values() if v)
            rv = review_of(e, ap)["state"]
            pr = people.setdefault(key, {"key": key, "name": name, "records": 0, "photos": 0, "days": set(), "first": "", "last": "",
                                         "ok": 0, "fix": 0, "resub": 0, "stale": 0, "wait": 0, "zones": set()})
            pr["records"] += 1
            pr["photos"] += nph
            pr["days"].add(day)
            t = forms.local_time(e.get("created", ""))
            pr["first"] = min(pr["first"] or t, t)
            pr["last"] = max(pr["last"], t)
            st = rv or "wait"
            pr[st] += 1
            totals[st] += 1
            totals["records"] += 1
            totals["photos"] += nph
            days[day] = days.get(day, 0) + 1
            zv = str((e.get("values") or {}).get(zk) or "").strip() if zk else ""
            if zv:
                z = find_zone(zv, zlist) if zlist else None
                zn = z["name"] if z else zv
                zones.setdefault(zn, {"name": zn, "code": (z or {}).get("code", ""), "n": 0, "forms": set()})["n"] += 1
                pr["zones"].add(zn)
            rows.append((form, e, name, key, day, nph, rv, zv))
    # 회원 정보 붙이기 · 기록이 없는 조사자도 보이게
    for mid, m in members.items():
        if m["role"] != "surveyor" and "m:" + mid not in people:
            continue
        pr = people.setdefault("m:" + mid, {"key": "m:" + mid, "name": m["name"], "records": 0, "photos": 0, "days": set(), "first": "",
                                            "last": "", "ok": 0, "fix": 0, "resub": 0, "stale": 0, "wait": 0, "zones": set()})
        pr.update(member=m)
    return {"ov": ov, "people": people, "days": days, "zones": zones, "rows": rows, "totals": totals,
            "missing": missing, "sync_err": sync_err, "forms": flist}


def dashboard(store: ProjectStore, client: ProjectClient, registry: forms.FormRegistry, pid: str, do_sync: bool = False) -> dict:
    """진행 현황 — 조사자별·날짜별·조사구역별 기록 수, 검수 상태, 목표 대비, 아직 기록이 없는 구역. 이 PC 에 받아 둔 기록으로 센다."""
    c = _collect(store, client, registry, pid, do_sync)
    st = c["ov"]["settings"]
    people = []
    for pr in c["people"].values():
        m = pr.get("member") or {}
        a = m.get("assign") or {}
        az = [z.strip() for z in re.split(r"[,、·/]", a.get("zones") or "") if z.strip()]
        people.append({"name": pr["name"], "org": m.get("org", ""), "role": m.get("role_ko", "회원 아님" if pr["key"].startswith("s:") else ""),
                       "status": m.get("status", ""), "records": pr["records"], "photos": pr["photos"], "days": len(pr["days"]),
                       "first": pr["first"], "last": pr["last"], "last_login": m.get("last_login") or "",
                       "ok": pr["ok"], "fix": pr["fix"], "resub": pr["resub"], "stale": pr["stale"], "wait": pr["wait"],
                       "assign": a, "assign_left": [z for z in az if z not in pr["zones"]]})
    people.sort(key=lambda x: (-x["records"], x["name"]))
    zones = [{"name": z["name"], "code": z["code"], "n": z["n"]} for z in c["zones"].values()]
    zones.sort(key=lambda z: (z["n"] > 0, z["name"]))
    goal = int(st.get("goal") or 0)
    tot = c["totals"]
    return {"totals": tot, "goal": goal, "rate": round(tot["records"] * 100 / goal, 1) if goal else None,
            "start": st.get("start", ""), "end": st.get("end", ""), "ended": st.get("ended", False),
            "people": people, "days": [{"day": d, "n": n} for d, n in sorted(c["days"].items())],
            "zones": zones, "uncovered": [z["name"] for z in zones if z["n"] == 0],
            "forms_here": len(c["forms"]), "missing": c["missing"], "sync_err": c["sync_err"]}


def report_xlsx(store: ProjectStore, client: ProjectClient, registry: forms.FormRegistry, pid: str) -> tuple[bytes, str]:
    """실적표(엑셀) — 조사자별 실적 · 날짜별 · 조사구역별 · 프로젝트 양식을 모은 통합 기록."""
    import io
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from core.fieldctx import REVIEW_KO, load_approvals, review_of
    c = _collect(store, client, registry, pid, False)
    wb = openpyxl.Workbook()
    bold, fill = Font(bold=True), PatternFill("solid", fgColor="E8F1E1")

    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    def safe(v):
        """휴대전화가 보낸 글자 — 수식으로 읽히지 않게(=·+·-·@ 로 시작하면 앞에 '), 엑셀이 못 쓰는 제어 문자는 뺀다."""
        if not isinstance(v, str):
            return v
        v = ILLEGAL_CHARACTERS_RE.sub("", v)
        return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v

    def sheet(ws, head, rows, widths=None):
        ws.append([safe(h) for h in head])
        for cell in ws[1]:
            cell.font, cell.fill = bold, fill
        for r in rows:
            ws.append([safe(v) for v in r])
        ws.freeze_panes = "A2"
        for i, h in enumerate(head):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i + 1)].width = (widths or {}).get(i, max(10, min(40, len(str(h)) * 2 + 4)))

    ws = wb.active
    ws.title = "조사자별 실적"
    ppl = sorted(c["people"].values(), key=lambda x: (-x["records"], x["name"]))
    sheet(ws, ["이름", "소속", "자격번호", "역할", "조사 일수", "기록 수", "사진 수", "승인", "보완 요청", "보완해 보냄", "검토 전",
               "첫 기록", "마지막 기록", "조사 구역"],
          [[p["name"], (p.get("member") or {}).get("org", ""), (p.get("member") or {}).get("license", ""),
            (p.get("member") or {}).get("role_ko", "회원 아님" if p["key"].startswith("s:") else ""), len(p["days"]), p["records"], p["photos"],
            p["ok"], p["fix"], p["resub"], p["wait"] + p["stale"], p["first"], p["last"], ", ".join(sorted(p["zones"]))] for p in ppl],
          {0: 14, 1: 20, 2: 16, 3: 14, 11: 17, 12: 17, 13: 30})
    tot = c["totals"]
    ws.append([])
    ws.append(["합계", "", "", "", len(c["days"]), tot["records"], tot["photos"], tot["ok"], tot["fix"], tot["resub"], tot["wait"] + tot["stale"]])
    ws.cell(ws.max_row, 1).font = bold
    sheet(wb.create_sheet("날짜별"), ["날짜", "기록 수"], [[k, v] for k, v in sorted(c["days"].items())], {0: 14})
    zs = sorted(c["zones"].values(), key=lambda z: (z["n"] == 0, z["name"]))
    sheet(wb.create_sheet("조사구역별"), ["구역", "코드", "기록 수", "상태"],
          [[z["name"], z["code"], z["n"], "기록 없음" if z["n"] == 0 else ""] for z in zs], {0: 24})
    # 통합 기록 — 양식마다 칸 이름(라벨)을 모아 한 표로
    labels: list[str] = []
    for form in c["forms"]:
        for f in (form.get("definition") or {}).get("fields", []):
            if f.get("type") in ("title", "image", "table"):
                continue
            lab = f.get("label") or f["key"]
            if lab not in labels:
                labels.append(lab)
    out = []
    aps = {form["id"]: load_approvals(registry, form["id"]) for form in c["forms"]}
    for form, e, name, _key, day, nph, rv, _zv in c["rows"]:
        vals = e.get("values") or {}
        lab_map = {(f.get("label") or f["key"]): f["key"] for f in (form.get("definition") or {}).get("fields", [])}
        r = review_of(e, aps[form["id"]])
        row = [form.get("title") or form["id"], e.get("seq"), forms.local_time(e.get("created", "")), name, nph, REVIEW_KO.get(rv, ""),
               r.get("note", "") if rv == "fix" else ""]
        for lab in labels:
            v = vals.get(lab_map.get(lab, "\0"))
            row.append("" if v is None else (v if isinstance(v, (int, float)) and not isinstance(v, bool) else ("✓" if v is True else str(v))))
        out.append(row)
    out.sort(key=lambda r: (r[2], r[0]))
    sheet(wb.create_sheet("통합 기록"), ["양식", "번호", "기록 시각", "보낸 사람", "사진 수", "검수", "보완 메모"] + labels, out,
          {0: 22, 2: 17, 3: 12, 6: 24})
    for ws in wb.worksheets:
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top")
    bio = io.BytesIO()
    wb.save(bio)
    title = re.sub(r'[\\/:*?"<>|]', "_", c["ov"]["project"].get("title") or pid)
    return bio.getvalue(), f"{title}_실적표_{datetime.now():%Y%m%d}.xlsx"
