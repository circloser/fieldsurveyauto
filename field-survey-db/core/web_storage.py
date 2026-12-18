"""웹 저장공간 절약 — 이 PC 가 받아 보관을 확인한 사진은 웹(클라우드플레어)에서 지우고, 끝난 양식은 웹에서 비운다.

안전장치(지우기 전에 셋 다 맞아야 한다)
  1. 받아 둔 사진 파일의 SHA-256 을 지우기 직전에 다시 재서, 받을 때 잰 값과 같아야 한다(파일이 상했거나 없으면 안 지움).
     웹도 제 사진의 해시가 같을 때만 지운다(worker FormRoom.releasePhotos) — 다른 사진을 지울 수 없다.
  2. 받은 뒤 정한 날(기본 30일)이 지나야 한다 — 이동식 exe 폴더를 바꾸다 자료를 잃어도 그동안은 웹에 남아 있다.
  3. 그 사진을 받은 뒤에 만든 백업(zip, exe 폴더 밖 '문서\\AutoData 백업')이 있어야 한다. 백업은 정한 날(기본 7일)마다 저절로.
  지울 때가 되면 이 PC 의 기록이 웹에 지우라고 알리는 방식이라, 이 PC 가 자료를 잃으면(기록이 없으면) 아무것도 지우지 않는다.

웹에서 비우기(archive): 입력을 닫은 지 7일(늦게 오는 기록을 받는 기간)이 지난 양식만. 마지막으로 가져오고, 사진을 다
받았는지·파일이 멀쩡한지 확인하고, 백업을 만든 뒤 웹의 기록·사진·쪽 그림·원본 대조 그림을 모두 지운다(이 PC 에는 그대로).
비운 양식은 조사자 링크가 열리지 않고 다시 열 수 없다. 엑셀·PDF 내보내기는 이 PC 자료로 그대로 된다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import forms
from core.forms import FormsError, _form_lock, _utc, _utc_now

SETTINGS_FILE = "web_storage.json"
LATE_DAYS = 7                     # 닫은 뒤 늦게 오는 기록을 받는 기간(worker submit 과 같음)
CHECK_EVERY = 3600                # 지울 사진 찾기는 양식마다 한 시간에 한 번(자동 가져오기는 5초마다라)
RELEASE_MAX = 300                 # 한 번에 지울 사진 수(웹은 요청 하나에 100장까지)
KEEP_BACKUPS = 3                  # 남겨 둘 백업 zip 수(이 기능이 만든 것만 지운다)
DEFAULTS = {"photo_release": True, "days": 30, "auto_backup_days": 7, "backup_dir": ""}
_BACKUP_NAME = re.compile(r"^AutoData_백업_\d{8}_\d{6}\.zip$")
_STORED = {".jpg", ".jpeg", ".png", ".webp", ".pdf", ".zip"}


def default_backup_dir() -> Path:
    """백업 폴더 기본값 — exe 폴더 밖의 '문서\\AutoData 백업'(문서가 OneDrive 로 옮겨졌으면 그쪽)."""
    home = Path.home()
    for d in (home / "Documents", home / "OneDrive" / "Documents", home / "OneDrive" / "문서", home / "문서"):
        if d.is_dir():
            return d / "AutoData 백업"
    return home / "AutoData 백업"


def settings_path(registry: forms.FormRegistry) -> Path:
    return Path(registry.path).parent / SETTINGS_FILE


def load_settings(path: Path) -> dict:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    s = {**DEFAULTS, **{k: raw[k] for k in DEFAULTS if k in raw}}
    s["photo_release"] = bool(s["photo_release"])
    s["days"] = min(365, max(7, int(s["days"] or 30)))
    s["auto_backup_days"] = min(90, max(0, int(s["auto_backup_days"] or 0)))
    s["backup_dir"] = str(s["backup_dir"] or default_backup_dir())
    s["backups"] = [b for b in raw.get("backups") or [] if isinstance(b, dict) and b.get("path") and b.get("at")][-20:]
    return s


def save_settings(path: Path, s: dict) -> dict:
    keep = {k: s[k] for k in (*DEFAULTS, "backups") if k in s}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    forms._atomic_write(path, json.dumps(keep, ensure_ascii=False, indent=1))
    return load_settings(path)


def update_settings(path: Path, data_dir: Path, changes: dict) -> dict:
    s = load_settings(path)
    if "photo_release" in changes:
        s["photo_release"] = bool(changes["photo_release"])
    for k, lo, hi in (("days", 7, 365), ("auto_backup_days", 0, 90)):
        if k in changes:
            try:
                s[k] = min(hi, max(lo, int(changes[k])))
            except (TypeError, ValueError):
                raise FormsError(f"{'지우기까지 날 수' if k == 'days' else '자동 백업 간격'}는 숫자로 적으세요.", 400) from None
    if "backup_dir" in changes:
        d = Path(str(changes["backup_dir"] or "").strip() or default_backup_dir()).expanduser()
        _check_backup_dir(d, data_dir)
        s["backup_dir"] = str(d)
    return save_settings(path, s)


def _check_backup_dir(d: Path, data_dir: Path) -> None:
    if not d.is_absolute():
        raise FormsError("백업 폴더는 전체 경로로 적으세요(예: C:\\Users\\이름\\Documents\\AutoData 백업).", 400)
    exe_dir = Path(data_dir).resolve().parent
    try:
        d.resolve().relative_to(exe_dir)
        inside = True
    except ValueError:
        inside = False
    if inside:                                     # exe 폴더를 통째로 바꾸면 백업도 같이 사라진다
        raise FormsError("백업 폴더는 오토다타 폴더 밖이어야 합니다(새 버전으로 폴더를 바꿀 때 함께 지워지지 않게).", 400)


# ---------------------------------------------------------------- 백업
def _backup_files(data_dir: Path):
    """백업할 파일 — 양식 목록·기록·사진·템플릿(캐시·내보낸 파일·올린 원본 PDF 는 빼고)."""
    for p in sorted(data_dir.glob("*.json")):
        if p.is_file():
            yield p
    for sub in ("forms", "template_pdfs"):
        root = data_dir / sub
        if root.is_dir():
            for p in sorted(root.rglob("*")):
                if p.is_file() and not p.name.endswith(".tmp"):
                    yield p


def make_backup(data_dir: Path, settings_file: Path) -> dict:
    """data/ 의 디지털 입력 자료를 백업 폴더에 zip 으로 — 다 쓴 뒤 다시 열어 파일 수·크기·기록 파일을 확인한다.
    at = 백업을 시작한 시각(이때까지 받은 사진이 들어 있다). 이 기능이 만든 백업은 최근 KEEP_BACKUPS 개만 남긴다."""
    data_dir = Path(data_dir)
    s = load_settings(settings_file)
    dest = Path(s["backup_dir"])
    _check_backup_dir(dest, data_dir)
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise FormsError(f"백업 폴더를 만들 수 없습니다({dest}): {e}", 400) from None
    started = _utc_now()
    out = dest / f"AutoData_백업_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    n, newest = 1, max((Path(b["path"]).name for b in s.get("backups") or []), default="")
    while out.exists() or out.name <= newest:               # 같은 초에 여러 번 — 이름이 늘 가장 최근 백업 뒤에 오게(지운 옛 이름도 다시 쓰지 않음)
        out = dest / f"AutoData_백업_{(datetime.now() + timedelta(seconds=n)).strftime('%Y%m%d_%H%M%S')}.zip"
        n += 1
    part = out.with_name(out.name + ".part")
    want: dict[str, int] = {}
    try:
        with zipfile.ZipFile(part, "w") as z:
            for p in _backup_files(data_dir):
                arc = "data/" + p.relative_to(data_dir).as_posix()
                comp = zipfile.ZIP_STORED if p.suffix.lower() in _STORED else zipfile.ZIP_DEFLATED
                if p.suffix.lower() == ".json":          # 기록 파일은 가져오기가 바꿔 쓰는 중이 아닐 때(자물쇠) 통째로 읽는다
                    with forms._WRITE_LOCK:
                        data = p.read_bytes()
                    z.writestr(zipfile.ZipInfo.from_file(p, arc), data, compress_type=comp)
                    want[arc] = len(data)
                else:
                    z.write(p, arc, compress_type=comp)
                    want[arc] = p.stat().st_size
        with zipfile.ZipFile(part) as z:                 # 확인 — 빠진 파일·크기가 다른 파일이 없고, 기록 파일은 끝까지 읽힌다
            got = {i.filename: i.file_size for i in z.infolist()}
            if got != want:
                raise FormsError("백업 zip 을 확인하다 맞지 않는 파일을 찾았습니다 — 다시 해 보세요.", 500)
            for name in got:
                if name.endswith(".json"):
                    json.loads(z.read(name).decode("utf-8"))
        os.replace(part, out)
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        try:
            part.unlink()
        except OSError:
            pass
        raise FormsError(f"백업을 만들지 못했습니다: {e}", 500) from None
    except FormsError:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    info = {"path": str(out), "at": started, "size": out.stat().st_size, "files": len(want)}
    s["backups"] = (s.get("backups") or []) + [info]
    for old in s["backups"][:-KEEP_BACKUPS]:            # 오래된 백업 — 이 기능이 만든 이름의 파일만 지운다
        p = Path(old["path"])
        if _BACKUP_NAME.match(p.name) and p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    s["backups"] = s["backups"][-KEEP_BACKUPS:]
    save_settings(settings_file, s)
    return info


def latest_backup(s: dict) -> dict | None:
    """아직 그 자리에 그 크기로 있는 가장 최근 백업."""
    for b in reversed(s.get("backups") or []):
        p = Path(b["path"])
        try:
            if p.is_file() and p.stat().st_size == int(b.get("size") or -1):
                return b
        except OSError:
            continue
    return None


# ---------------------------------------------------------------- 사진 지우기
def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _scan(registry, form_id: str, entries: list[dict], s: dict, now: datetime, measure: bool = True) -> tuple[dict, list, bool]:
    """받아 둔 사진 하나하나 — 지울 때가 됐는지. 해시·받은 시각이 없는 예전 사진은 지금 재서 적는다(그날부터 센다).
    measure=False(화면 통계)면 재지 않고 '오늘 받은 것'으로 센다."""
    b = latest_backup(s)
    bt = _utc(b["at"]) if b else None
    st = {"local": 0, "released": 0, "waiting": 0, "need_backup": 0, "due": 0, "next_at": None, "broken": 0}
    due, changed = [], False
    for rec in entries:
        photos = rec.get("photos") if isinstance(rec.get("photos"), dict) else {}
        rel = rec.get("photo_released") if isinstance(rec.get("photo_released"), dict) else {}
        st["released"] += len(rel)
        for field, relpath in photos.items():
            if not relpath:
                continue
            p = registry.root / form_id / relpath
            if not p.is_file():
                st["broken"] += 1
                continue
            st["local"] += 1
            if field in rel:                               # 이미 웹에서 지움(파일은 이 PC 에)
                continue
            sha = (rec.get("photo_sha") or {}).get(field)
            saved = _utc((rec.get("photo_saved") or {}).get(field))
            if not sha or not saved:
                if not measure:
                    saved = now
                else:
                    rec.setdefault("photo_sha", {})[field] = sha = _sha(p)
                    rec.setdefault("photo_saved", {})[field] = _utc_now()
                    saved, changed = now, True
            at = saved + timedelta(days=s["days"])
            if at > now:
                st["waiting"] += 1
                st["next_at"] = min(st["next_at"] or at, at)
            elif not bt or bt < saved:
                st["need_backup"] += 1
            else:
                st["due"] += 1
                due.append((rec, field, p, sha))
    if st["next_at"]:
        st["next_at"] = st["next_at"].isoformat(timespec="seconds").replace("+00:00", "Z")
    return st, due, changed


def photo_stats(registry, form_id: str, settings_file: Path) -> dict:
    """화면용 — 이 PC 에 보관한 사진·웹에서 지운 사진·지울 때를 기다리는 사진·백업이 있어야 지울 수 있는 사진."""
    s = load_settings(settings_file)
    try:
        entries = registry.load_entries(form_id)
    except FormsError:
        return {}
    st, _, _ = _scan(registry, form_id, entries, s, _now(), measure=False)
    return st


def release_due(registry, client, form_id: str, settings_file: Path, data_dir: Path, *, force: bool = False,
                now: datetime | None = None) -> dict:
    """지울 때가 된 사진을 웹에서 지운다 → {on, released, kept, ...통계}. 자동 가져오기 뒤에 불러도 한 시간에 한 번만 본다."""
    s = load_settings(settings_file)
    form = registry.get(form_id)
    if not s["photo_release"] or not form or form.get("web_cleared"):
        return {"on": bool(s["photo_release"]), "released": 0}
    if form.get("project"):        # 프로젝트 양식 — 다른 관리자 PC 가 아직 못 받은 사진이 웹에서 사라지지 않게 자동으로 지우지 않는다
        return {"on": True, "released": 0, "skipped": "project"}
    now = now or _now()
    last = _utc(form.get("release_checked"))
    if not force and last and (now - last).total_seconds() < CHECK_EVERY:
        return {"on": True, "released": 0, "skipped": True}
    with _form_lock(form_id):
        entries = registry.load_entries(form_id)
        st, due, changed = _scan(registry, form_id, entries, s, now)
        if changed:
            registry.save_entries(form_id, entries)
    if st["need_backup"] and s["auto_backup_days"]:          # 백업이 정한 날보다 오래됐으면 저절로 하나(가져오기를 막지 않게 자물쇠 밖에서)
        b = latest_backup(s)
        if not b or (now - _utc(b["at"])).total_seconds() >= s["auto_backup_days"] * 86400:
            make_backup(data_dir, settings_file)
            s = load_settings(settings_file)
    with _form_lock(form_id):
        entries = registry.load_entries(form_id)
        st, due, changed = _scan(registry, form_id, entries, s, now)
        items, kept = [], 0
        for rec, field, p, sha in due[:RELEASE_MAX]:
            try:
                ok = _sha(p) == sha                        # 지우기 직전에 다시 — 파일이 상했으면 웹 것을 남긴다
            except OSError:
                ok = False
            if ok:
                items.append((rec, field, sha))
            else:
                kept += 1
        released, mismatch, web_bytes = 0, 0, form.get("web_bytes")
        try:
            for i in range(0, len(items), 100):
                chunk = items[i:i + 100]
                r = client.release_photos(form_id, form["admin_key"], [{"entry_id": rec["id"], "field": f, "sha256": h} for rec, f, h in chunk])
                by = {(x.get("entry_id"), x.get("field")): x for x in r.get("results") or []}
                for rec, f, _ in chunk:
                    x = by.get((rec["id"], f)) or {}
                    if x.get("status") == "released":
                        rec.setdefault("photo_released", {})[f] = str(x.get("at") or _utc_now())
                        released += 1
                        changed = True
                    elif x.get("status") == "mismatch":
                        mismatch += 1
                if isinstance(r.get("storage_bytes"), (int, float)):
                    web_bytes = int(r["storage_bytes"])
        finally:
            if changed:
                registry.save_entries(form_id, entries)
            registry.update(form_id, release_checked=now.isoformat(timespec="seconds").replace("+00:00", "Z"), web_bytes=web_bytes)
    st["due"] -= released
    st["released"] += released
    return {"on": True, **st, "released_now": released, "kept": kept, "mismatch": mismatch}


# ---------------------------------------------------------------- 웹에서 비우기
def clear_ready(form: dict, now: datetime | None = None) -> tuple[bool, str]:
    """웹에서 비울 수 있는가 — (가능, 안 되는 이유)."""
    if form.get("web_cleared"):
        return False, "이미 웹에서 비웠습니다."
    if forms.is_project_copy(form):
        return False, "프로젝트에서 받아 온 양식은 양식을 만든 PC 에서만 웹에서 비울 수 있습니다."
    if not form.get("closed"):
        return False, "먼저 입력을 닫으세요."
    at = _utc(form.get("closed_at"))
    if not at:
        return False, "닫은 시각을 모릅니다 — '지금 가져오기'를 한 번 누르세요."
    left = at + timedelta(days=LATE_DAYS) - (now or _now())
    if left.total_seconds() > 0:
        return False, f"닫은 뒤 {LATE_DAYS}일 동안은 늦게 오는 기록을 받습니다({max(1, left.days + (1 if left.seconds else 0))}일 남음)."
    return True, ""


def clear_web(registry, client, form_id: str, settings_file: Path, data_dir: Path) -> dict:
    """웹에서 비우기 — 마지막 가져오기 → 사진을 다 받았는지·파일이 멀쩡한지 → 백업 → 웹의 기록·사진·그림 지우기."""
    form = registry.get(form_id)
    if not form:
        raise FormsError("없는 양식입니다.", 404)
    ok, why = clear_ready(form)
    if not ok:
        raise FormsError(why, 409)
    forms.sync(registry, client, form_id)
    with _form_lock(form_id):
        entries = registry.load_entries(form_id)
        missing, bad = 0, 0
        for rec in entries:
            photos = rec.get("photos") if isinstance(rec.get("photos"), dict) else {}
            gone = rec.get("photo_gone") if isinstance(rec.get("photo_gone"), list) else []
            for field, relpath in photos.items():
                if not relpath:
                    missing += field not in gone
                    continue
                p = registry.root / form_id / relpath
                sha = (rec.get("photo_sha") or {}).get(field)
                try:
                    if not p.is_file() or (sha and _sha(p) != sha):
                        bad += 1
                except OSError:
                    bad += 1
        if missing:
            raise FormsError(f"아직 받지 못한 사진이 {missing}장 있습니다 — '지금 가져오기'로 다 받은 뒤 비우세요.", 409)
        if bad:
            raise FormsError(f"이 PC 의 사진 파일 {bad}장이 없거나 받을 때와 다릅니다 — 웹에서 비우지 않았습니다.", 409)
        backup = make_backup(data_dir, settings_file)
        r = client.archive(form_id, form["admin_key"])
        at = str(r.get("archived") or _utc_now())
        registry.update(form_id, web_cleared=at, closed=True, web_bytes=r.get("storage_bytes"))
    return {"ok": True, "web_cleared": at, "backup": backup}


def web_bytes_total(registry) -> int:
    return sum(int(f.get("web_bytes") or 0) for f in registry.list() if not f.get("web_cleared"))


def summary(registry, settings_file: Path) -> dict:
    """화면용 — 설정·최근 백업·양식별(웹 용량, 사진 통계, 비우기 가능 여부)."""
    s = load_settings(settings_file)
    out = []
    for f in registry.list():
        ok, why = clear_ready(f)
        out.append({"id": f["id"], "title": f.get("title"), "web_bytes": f.get("web_bytes"), "web_cleared": f.get("web_cleared"),
                    "photos": photo_stats(registry, f["id"], settings_file), "can_clear": ok, "clear_why": why})
    return {"settings": {k: s[k] for k in DEFAULTS}, "backup": latest_backup(s), "backups": s.get("backups") or [],
            "web_bytes": web_bytes_total(registry), "forms": out, "time": time.time()}
