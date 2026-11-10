"""종이 원본 대조(PC 쪽) — 작성된 종이 조사표를 올려 옮겨 적기 링크로 넘기고, 옮겨 적은 기록의 전사 품질을 낸다.

  upload        올린 스캔 PDF·사진 → core.cross_check 로 원본 벌마다 정합·칸 신호 → 오토다타 웹(POST sheets)
                · 이 PC 에도 남긴다: data/forms/<양식>/sheets/<sid>.json(이름·정합·칸 신호), <sid>_p<쪽>.jpg(펴 놓은 원본)
  list_sheets   웹의 원본 목록(옮겨 적어 보냈는지) + 이 PC 의 정합 결과
  quality_report 현재 기록의 대조 기록(meta.xv)으로 칸별·보낸 사람별 전사 오류율과 주의 칸 후보
  set_caution   주의 칸을 웹(입력 화면이 그 칸에 '주의' 표시)과 이 PC 의 템플릿 스냅숏(box["caution"])에 적는다
옮겨 적기 링크 = 공유 링크 + '&t=<전사 키>' — 원본(손글씨)을 볼 수 있으므로 옮겨 적는 사람에게만 준다.
"""
from __future__ import annotations

import base64
import json
import re
from datetime import datetime
from pathlib import Path

from core.forms import CloudClient, FormRegistry, FormsError, _atomic_write, _read_text, current_records

_SID = re.compile(r"^[a-z0-9]{8,32}$")


def sheet_dir(registry: FormRegistry, form_id: str) -> Path:
    d = registry.folder(form_id) / "sheets"
    d.mkdir(exist_ok=True)
    return d


def transcribe_url(form: dict) -> str:
    t = str(form.get("transcribe_key") or "")
    return f"{form['share_url']}&t={t}" if t and form.get("share_url") else ""


def _context(registry: FormRegistry, form_id: str):
    form = registry.get(form_id)
    if not form:
        raise FormsError("없는 양식입니다.", 404)
    snap = registry.load_snapshot(form_id)
    definition = form.get("definition") or snap.get("definition") or {}
    pdf = registry.template_pdf(form_id)
    if not definition.get("view") or not pdf:
        raise FormsError("이 양식은 조사표 그림(양식 PDF)이 없어 종이 원본을 대조할 수 없습니다 — "
                         "양식 PDF 가 저장된 템플릿으로 양식을 다시 만드세요.")
    return form, snap.get("boxes") or [], definition, pdf


def upload(registry: FormRegistry, client: CloudClient, form_id: str, files: list[tuple[str, bytes]], *,
           progress=None, use_ocr: bool | None = None) -> dict:
    """원본 파일들 → 원본 벌마다 정합·칸 신호 → 웹에 올림. {'sheets': [...], 'transcribe_url', 'ocr'}"""
    from core import cross_check as xc
    form, boxes, definition, pdf = _context(registry, form_id)
    if use_ocr is None:
        try:
            from core import ocr
            use_ocr = ocr.available()
        except Exception:  # noqa: BLE001
            use_ocr = False
    try:
        ref = xc.build_reference(str(pdf), boxes, definition, use_ocr=use_ocr)
    except ValueError as e:
        raise FormsError(str(e)) from None
    try:
        made = xc.process(files, ref, definition["view"], definition.get("fields") or [], use_ocr=use_ocr, progress=progress)
    except Exception as e:  # noqa: BLE001
        raise FormsError(f"원본을 읽지 못했습니다: {e}") from None
    if not made:
        raise FormsError("올린 파일에서 이 양식과 맞는 쪽을 찾지 못했습니다 — 같은 양식에 작성한 조사표인지 확인하세요.")
    learned = learn_corrections(registry, form_id)          # 앞서 옮겨 적은 기록의 확인 결과로 판독 후보를 바로잡는다
    n_fixed = sum(apply_corrections(sh.signals, learned) for sh in made)
    n_sp = _fix_species(registry, form, definition, made) if use_ocr else 0   # 종명 칸 — 종 사전·출현 기록으로 판독 후보
    out_dir = sheet_dir(registry, form_id)
    done, tkey = [], form.get("transcribe_key") or ""
    for sh in made:
        body = {"name": sh.name, "signals": sh.signals,
                "pages": [{"page": p.page, "img": "data:image/jpeg;base64," + base64.b64encode(p.jpeg).decode("ascii")}
                          for p in sh.pages]}
        r = client.add_sheet(form_id, form["admin_key"], body)
        sid = str(r.get("sid") or "")
        if not _SID.match(sid):
            raise FormsError("오토다타 웹의 응답이 올바르지 않습니다(웹이 아직 새 버전이 아닐 수 있습니다).")
        tkey = str(r.get("tkey") or tkey)
        for p in sh.pages:
            (out_dir / f"{sid}_p{p.page}.jpg").write_bytes(p.jpeg)
        info = {"sid": sid, "seq": r.get("seq"), "created": datetime.now().isoformat(timespec="seconds"),
                **sh.summary(), "signals": sh.signals}
        _atomic_write(out_dir / f"{sid}.json", json.dumps(info, ensure_ascii=False))
        done.append({k: v for k, v in info.items() if k != "signals"})
    form = registry.update(form_id, transcribe_key=tkey) or form
    return {"sheets": done, "transcribe_url": transcribe_url(form), "ocr": bool(use_ocr), "learned": n_fixed, "species_fixed": n_sp}


def _fix_species(registry: FormRegistry, form: dict, definition: dict, made: list) -> int:
    """국가생물종목록을 쓰는 양식이면 종명 칸의 판독을 종 사전 후보(같은 조사 분류군, 출현 기록으로 순위)로 바로잡는다."""
    if not form.get("sp_groups"):
        return 0
    from core import fieldctx, species
    root = species.dir_of(registry)
    nsl = species.load_nsl(root)
    if not nsl:
        return 0
    aliases = species.load_aliases(root)
    idx = species.Index(nsl, aliases, form["sp_groups"])
    occ = fieldctx.species_occurrence(registry, nsl, aliases)
    fields = definition.get("fields") or []
    return sum(species.fix_species_signals(sh.signals, fields, idx, occ) for sh in made)


# ---------------------------------------------------------------- 판독 교정 되먹임(옮겨 적기 확인 결과 → 다음 원본의 판독 후보)

def learn_corrections(registry: FormRegistry, form_id: str) -> dict:
    """옮겨 적기 대조에서 사람이 판독과 다르게 '확정'한 값 → 칸별 판독 교정표 {항목(표는 '항목#열'): {정리한 판독 글: 바른 값}}.
    확정 = '그대로'(쓴 값이 맞다고 누름) 또는 표시된 뒤 판독과 다른 값으로 고침. 약한 경고를 그냥 넘긴 것은 사람이 판독을
    보고 판단한 것이 아니라서 배우지 않고, '원본대로'(채택)는 판독이 맞은 것이라 배우지 않는다.
    같은 판독 글 → 같은 바른 값이 두 번 이상 확정돼야 쓴다(한 번의 잘못 친 값이 퍼지지 않게).
    data/forms/<양식>/sheets/ocr_learn.json 에도 남긴다."""
    from core import cross_check as xc
    try:
        cur, _ = current_records(registry.load_entries(form_id))
    except FormsError:
        return {}
    table: dict = {}
    for e in cur:
        xv = (e.get("meta") or {}).get("xv")
        if not isinstance(xv, dict):
            continue
        for ck, it in (xv.get("items") or {}).items():
            if not isinstance(it, dict) or str(ck).startswith("ctx:") or it.get("a"):
                continue
            o, f = str(it.get("o") or "").strip(), str(it.get("f") or "").strip()
            if not o or not f or xc.norm_text(o) == xc.norm_text(f) or it.get("v") not in ("mismatch", "weak", "missing"):
                continue
            if not (it.get("k") or _num(it.get("e")) > 0):
                continue
            slot = table.setdefault(_learn_key(ck), {}).setdefault(xc.norm_text(o), {})
            slot[f] = slot.get(f, 0) + 1
    out: dict = {}
    for k, v in table.items():
        for o, c in v.items():
            best, n = max(c.items(), key=lambda x: x[1])
            if n >= 2 and n > sum(c.values()) - n:                 # 두 번 이상, 그리고 다른 값보다 많이
                out.setdefault(k, {})[o] = best
    try:
        _atomic_write(sheet_dir(registry, form_id) / "ocr_learn.json", json.dumps(out, ensure_ascii=False, indent=1))
    except FormsError:
        pass
    return out


def _num(x) -> float:
    """기록의 대조 기록 값(휴대전화가 보낸 것)을 수로 — 형식이 틀리면 0."""
    try:
        return float(x) if not isinstance(x, bool) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _learn_key(ck) -> str:
    """칸 키 → 교정표 키: 일반 칸은 항목, 표 칸은 '항목#열'(열마다 따로 — 개체수 열의 교정이 종명 열에 쓰이지 않게)."""
    k, _, rc = str(ck).partition("#")
    col = rc.split(",")[-1] if rc else ""
    return f"{k}#{col}" if col.isdigit() else k


def apply_corrections(signals: dict, learned: dict) -> int:
    """원본 신호의 판독 후보에 교정표를 적용(원래 판독은 ocr_raw 에 남김) — 바로잡은 칸 수.
    신뢰도는 0.8 아래로 둔다: 배운 값이 틀려도 '확인 권장'으로만 보이고 보내기를 막지 않게."""
    from core import cross_check as xc
    n = 0

    def fix(key, sig):
        nonlocal n
        o = sig.get("ocr") if isinstance(sig, dict) else None
        to = (learned.get(key) or {}).get(xc.norm_text(o)) if o else None
        if to and to != o:
            sig["ocr_raw"], sig["ocr"], sig["conf"], sig["learned"] = o, to, min(_num(sig.get("conf")), 0.79), True
            n += 1

    for key, sig in ((signals or {}).get("cells") or {}).items():
        if isinstance(sig, dict) and isinstance(sig.get("cells"), list):
            for row in sig["cells"]:
                for ci, c in enumerate(row or []):
                    fix(f"{key}#{ci}", c)
        else:
            fix(key, sig)
    return n


def _local(registry: FormRegistry, form_id: str) -> dict:
    out = {}
    for p in sorted(sheet_dir(registry, form_id).glob("*.json")):
        if not _SID.match(p.stem):                     # ocr_learn.json 같은 다른 파일
            continue
        try:
            d = json.loads(_read_text(p))
        except (OSError, ValueError, FormsError):
            continue
        d.pop("signals", None)
        out[d.get("sid")] = d
    return out


def list_sheets(registry: FormRegistry, client: CloudClient, form_id: str) -> dict:
    """웹의 원본 목록(옮겨 적어 보낸 기록) + 이 PC 의 정합 결과. 웹에 못 닿으면 이 PC 것만(offline=True)."""
    form = registry.get(form_id)
    if not form:
        raise FormsError("없는 양식입니다.", 404)
    local = _local(registry, form_id)
    try:
        r = client.sheets(form_id, form["admin_key"])
        remote, offline = r.get("sheets") or [], False
        if r.get("tkey") and r["tkey"] != form.get("transcribe_key"):
            form = registry.update(form_id, transcribe_key=r["tkey"]) or form
    except FormsError:
        remote, offline = [], True
    def row(d: dict, s: dict | None) -> dict:
        """웹 목록(옮겨 적음·쪽 번호) + 이 PC 의 정합 결과(align: 쪽마다 방법·점수)·확인할 점."""
        out = {"sid": d.get("sid"), "seq": d.get("seq"), "name": d.get("name"), "warnings": d.get("warnings") or [],
               "align": d.get("pages") or [], "pages": [p.get("page") for p in d.get("pages") or [] if isinstance(p, dict)]}
        if s:
            out.update({k: s.get(k) for k in ("sid", "seq", "name", "record", "done", "pages", "created")})
        return out

    rows = []
    seen = set()
    for s in remote:
        sid = s.get("sid")
        seen.add(sid)
        rows.append(row(local.get(sid, {}), s))
    for sid, d in local.items():
        if sid not in seen and offline:
            rows.append(row(d, None))
    rows.sort(key=lambda d: d.get("seq") or 0)
    return {"sheets": rows, "transcribe_url": transcribe_url(form), "offline": offline}


def delete_sheet(registry: FormRegistry, client: CloudClient, form_id: str, sid: str) -> None:
    form = registry.get(form_id)
    if not form or not _SID.match(sid or ""):
        raise FormsError("없는 원본입니다.", 404)
    client.delete_sheet(form_id, form["admin_key"], sid)
    d = sheet_dir(registry, form_id)
    for p in d.glob(f"{sid}*"):
        try:
            p.unlink()
        except OSError:
            pass


def sheet_page(registry: FormRegistry, form_id: str, sid: str, page: int) -> Path | None:
    if not _SID.match(sid or ""):
        return None
    p = sheet_dir(registry, form_id) / f"{sid}_p{int(page)}.jpg"
    return p if p.exists() else None


def quality_report(registry: FormRegistry, form_id: str) -> dict:
    from core import cross_check as xc
    form = registry.get(form_id)
    if not form:
        raise FormsError("없는 양식입니다.", 404)
    definition = form.get("definition") or registry.load_snapshot(form_id).get("definition") or {}
    current, _ = current_records(registry.load_entries(form_id))
    q = xc.quality([f for f in definition.get("fields", []) if f.get("type") != "title"], current)
    q["caution"] = list(form.get("caution") or [])
    from core.fieldctx import continuity
    q["continuity"] = continuity(definition, current)            # 같은 조사자 기록 사이 — 그 시간에 갈 수 없는 거리
    q["learned"] = sum(len(v) for v in learn_corrections(registry, form_id).values())
    return q


def set_caution(registry: FormRegistry, client: CloudClient, form_id: str, keys: list[str]) -> dict:
    form = registry.get(form_id)
    if not form:
        raise FormsError("없는 양식입니다.", 404)
    fields = {f.get("key") for f in (form.get("definition") or {}).get("fields", [])}
    keys = [str(k) for k in keys if str(k) in fields][:300]
    client.set_caution(form_id, form["admin_key"], keys)
    snap_path = registry.snapshot_path(form_id)
    snap = registry.load_snapshot(form_id)
    if snap.get("boxes"):
        for b in snap["boxes"]:
            k = str(b.get("field") or "").strip()
            if k in keys:
                b["caution"] = True
            else:
                b.pop("caution", None)
        _atomic_write(snap_path, json.dumps(snap, ensure_ascii=False, indent=1))
    registry.update(form_id, caution=keys)
    return {"caution": keys}
