"""FastAPI 앱 진입점 — 업로드/처리/검수/다운로드 라우트.

화면은 core.pipeline.run() 파사드만 호출한다(엔진과 화면 분리).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import Body, FastAPI, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from app import config
from core.analysis import analyze_records, merge_outlier_flags
from core.accumulate import AccumulateStore
from core.bundle import _norm_title, extract_bundle, group_rows
from core.excel.writer import write_excel
from core.extraction.form_detector import FORM_LABELS_KO
from core.extraction.schema.vision_schemas import vision_schema
from core.parsers.hwpx_parser import parse_hwpx
from core.pipeline import ExtractionResult, run
from core.review.store import CorrectionStore
from core.pdf_pipeline import (
    apply_pixel_template,
    field_order as pdf_field_order,
    match_bundles,
    match_pages,
    suggest_cells_maximal,
    suggest_pixel_boxes,
    to_pdf,
)
from core.pdf_reader import read_pdf, render_page_png
from core.template.apply import apply_template, field_order
from core.template.designer import grid_dto, suggest_boxes
from core.template.store import TemplateStore
from core.template.writer import write_bundle_excel, write_template_excel

config.ensure_dirs()

from core import ocr_runtime  # noqa: E402
from core import forms  # noqa: E402
from core import web_storage  # noqa: E402

ocr_runtime.activate()   # 경량 도우미: 받아 둔 글자 인식 기능을 붙인다(안 받았거나 엔진 동봉판이면 그대로)

app = FastAPI(title=config.APP_TITLE, version=config.APP_VERSION)

# ---------- 웹 시작 페이지(클라우드플레어 Workers) ↔ 이 PC의 오토다타 ----------
# 웹 시작 페이지는 허용된 주소에서 상태(버전·점검)만 읽고, 파일 처리는 이 PC의 작업 화면에서 한다.
# 다른 웹사이트가 이 PC의 오토다타에 파일을 올리거나 설정을 바꾸는 요청(POST 등)은 막는다.
from starlette.requests import Request  # noqa: E402
from starlette.responses import Response  # noqa: E402

from core import web_access  # noqa: E402

_WEB_EXACT, _WEB_SUFFIX = web_access.load_origins(config.BASE_DIR)


@app.middleware("http")
async def web_entry_guard(request: Request, call_next):
    origin = request.headers.get("origin")
    path = request.url.path
    from_web = web_access.is_web_origin(origin, _WEB_EXACT, _WEB_SUFFIX)
    if request.method == "OPTIONS" and origin:
        if from_web and path in web_access.READ_PATHS:
            return Response(status_code=204, headers=web_access.preflight_headers(origin))
        return Response(status_code=403)
    if origin and request.method not in ("GET", "HEAD") and not web_access.is_local_origin(origin):
        return JSONResponse({"error": "이 컴퓨터의 오토다타 작업 화면에서만 할 수 있는 작업입니다."}, status_code=403)
    response = await call_next(request)
    if from_web and path in web_access.READ_PATHS:
        for k, v in web_access.cors_headers(origin).items():
            response.headers[k] = v
    return response


@app.get("/api/local/hello")
def local_hello(request: Request) -> JSONResponse:
    """웹 시작 페이지가 이 PC의 오토다타를 찾을 때 — 프로그램 이름·버전·작업 화면 주소만(파일 경로 같은 PC 정보는 없음)."""
    return JSONResponse({"app": "autodata", "version": config.APP_VERSION.split(" ")[0],
                         "port": request.url.port, "ui": "/"})


@app.middleware("http")
async def _no_cache_static(request, call_next):
    """화면 파일(html/css/js)은 캐시 금지 — 업데이트가 즉시 반영되게.

    브라우저가 옛 css/js를 캐시로 계속 쓰면 '업데이트가 안 된' 것처럼 보인다.
    화면 주소(/entry · /pdf-designer …)가 주는 html 도 — 옛 html 에 새 js 가 붙으면 새 단추를 못 찾아 화면이 멈춘다.
    로컬 단일 사용자 앱이라 캐시를 꺼도 성능 손해가 없다.
    """
    response = await call_next(request)
    p = request.url.path
    html = (response.headers.get("content-type") or "").startswith("text/html")
    if html or p == "/" or p.startswith("/static") or p.endswith((".html", ".css", ".js")):
        response.headers["Cache-Control"] = "no-store"
    return response

_STORE = CorrectionStore(config.DATA_DIR / "corrections.json")
_TEMPLATES = TemplateStore(config.DATA_DIR / "templates.json")
# 데이터 입력 관리 — 디지털 입력 양식 목록·기록(관리 키는 이 파일에만)
_FORMS = forms.FormRegistry(config.DATA_DIR / "forms.json", config.DATA_DIR / "forms")
# 마지막 처리 결과(다운로드/검수용). 로컬 단일 사용자 기준의 단순 보관.
_LAST: dict[str, object] = {"excel_path": None, "result": None}
_DESIGNER: dict[str, object] = {"excel_path": None}
_PDF_DOCS: dict[str, object] = {}   # doc_id -> {pdf_path, doc(PdfDoc)}
_PDF_APPLY: dict[str, object] = {"excel_path": None}
_REPORT_DOCS: dict[str, str] = {}   # report_id -> 원본 양식 xlsx 경로
# AI 번들 자동추출 결과(다운로드·검수용)
_VISION: dict[str, object] = {"excel_path": None, "rows": []}
# 회차 누적 DB(세션을 넘어 양식별로 축적) — 디스크에 영속
_ACCUM = AccumulateStore(config.OUTPUT_DIR / "누적DB.json")


def _regenerate_excel() -> str:
    result: ExtractionResult = _LAST["result"]  # type: ignore[assignment]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    excel_path = config.OUTPUT_DIR / f"조사데이터_DB_{stamp}.xlsx"
    write_excel(result, str(excel_path))
    _LAST["excel_path"] = str(excel_path)
    return str(excel_path)


def _record_dto(rec) -> dict:
    return {
        "key": rec.record_key,
        "파일명": rec.source_file,
        "서식": FORM_LABELS_KO.get(rec.form_type, rec.form_type),
        "form_type": rec.form_type,
        "보명칭": rec.structure_name,
        "보코드": rec.structure_code,
        "완성도": rec.field_completeness,
        "values": rec.values,
        "flags": rec.flags,
        "종수": len(rec.table_rows),
    }


@app.get("/health")
def health() -> JSONResponse:
    return JSONResponse({"status": "ok", "version": config.APP_VERSION})


@app.get("/")
def index() -> FileResponse:
    # 랜딩(시작) 화면 — AI 자동추출 / 템플릿 디자이너 / 환경설정 선택
    return FileResponse(config.STATIC_DIR / "landing.html")


@app.post("/api/process")
async def process(files: list[UploadFile]) -> JSONResponse:
    """업로드된 파일들을 저장 → 추출 → 교정 반영 → 엑셀 생성 → 통계 반환."""
    if not files:
        return JSONResponse({"error": "파일이 없습니다."}, status_code=400)

    # 요청별 폴더에 원본 파일명 그대로 저장(교정 키 안정성 위해 uuid 접두어 제거)
    req_dir = config.UPLOAD_DIR / uuid.uuid4().hex[:8]
    req_dir.mkdir(parents=True, exist_ok=True)
    saved_paths: list[str] = []
    for uf in files:
        dest = req_dir / (uf.filename or "unnamed")
        with dest.open("wb") as f:
            shutil.copyfileobj(uf.file, f)
        saved_paths.append(str(dest))

    result = run(saved_paths)
    _STORE.apply_to(result.records)  # 이전 교정 재적용
    _LAST["result"] = result
    _regenerate_excel()

    return JSONResponse({
        "files": [
            {"name": f.name, "ok": f.ok, "records": f.record_count, "error": f.error}
            for f in result.files
        ],
        "stats": {
            "files_ok": result.ok_files,
            "files_failed": result.failed_files,
            "records": result.total_records,
            "flagged": result.flagged_count,
        },
        "records": [_record_dto(r) for r in result.records],
    })


@app.get("/api/records")
def records() -> JSONResponse:
    result: ExtractionResult | None = _LAST.get("result")  # type: ignore[assignment]
    if not result:
        return JSONResponse({"records": []})
    return JSONResponse({"records": [_record_dto(r) for r in result.records]})


@app.post("/api/correct")
def correct(payload: dict = Body(...)) -> JSONResponse:
    """검수 수정 저장 → 레코드/엑셀 갱신."""
    key = payload.get("key")
    field = payload.get("field")
    value = payload.get("value", "")
    if not key or not field:
        return JSONResponse({"error": "key/field가 필요합니다."}, status_code=400)

    _STORE.set(key, field, value)
    result: ExtractionResult | None = _LAST.get("result")  # type: ignore[assignment]
    if result:
        _STORE.apply_to(result.records)
        _regenerate_excel()
        updated = next((r for r in result.records if r.record_key == key), None)
        return JSONResponse({"ok": True, "record": _record_dto(updated) if updated else None,
                             "flagged": result.flagged_count})
    return JSONResponse({"ok": True})


# ─────────────── 템플릿 디자이너 ───────────────

@app.get("/designer")
def designer_page() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "designer.html")


@app.post("/api/designer/load")
async def designer_load(file: UploadFile) -> JSONResponse:
    """샘플 양식 하나를 파싱해 격자 + 자동제안 박스를 반환."""
    req_dir = config.UPLOAD_DIR / ("tpl_" + uuid.uuid4().hex[:8])
    req_dir.mkdir(parents=True, exist_ok=True)
    dest = req_dir / (file.filename or "sample.hwpx")
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    if dest.suffix.lower() != ".hwpx":
        return JSONResponse({"error": "지금은 hwpx 양식만 지원합니다(PDF는 다음 단계)."},
                            status_code=400)
    doc = parse_hwpx(str(dest))
    if not doc.ok:
        return JSONResponse({"error": doc.error}, status_code=400)
    return JSONResponse({
        "filename": file.filename,
        "tables": grid_dto(doc),
        "boxes": suggest_boxes(doc),
    })


def _tpl_pdf_path(name: str):
    """템플릿 이름 → 함께 저장된 양식 PDF 경로(파일명 안전화)."""
    safe = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "template"
    return config.TEMPLATE_PDF_DIR / f"{safe}.pdf"


@app.post("/api/designer/save")
def designer_save(payload: dict = Body(...)) -> JSONResponse:
    name = (payload.get("name") or "").strip()
    boxes = payload.get("boxes") or []
    if not name:
        return JSONResponse({"error": "템플릿 이름이 필요합니다."}, status_code=400)
    # 같은 양식(박스 자리가 같음)을 다른 이름으로 이미 저장해 둔 게 있으면 알려 준다 —
    # 일괄 처리는 방금 저장한 것을 우선 쓰지만, 예전 것이 남아 있으면 헷갈리기 쉽다
    duplicates = [n for n in _TEMPLATES.list_names()
                  if n != name and (_TEMPLATES.get(n) or {}).get("boxes")
                  and _same_boxes(boxes, _TEMPLATES.get(n)["boxes"])]
    _TEMPLATES.save(name, boxes)
    # 지금 열려 있는 양식 PDF를 템플릿과 함께 보관 → 나중에 불러올 때 그대로 보여줌
    pdf_saved = False
    doc_id = (payload.get("doc_id") or "").strip()
    entry = _PDF_DOCS.get(doc_id)
    if entry:
        try:
            shutil.copyfile(entry["pdf_path"], _tpl_pdf_path(name))
            pdf_saved = True
        except OSError:
            pass  # PDF 보관 실패해도 박스 저장은 유효
    return JSONResponse({"ok": True, "pdf_saved": pdf_saved, "duplicates": duplicates,
                         "templates": _TEMPLATES.list_names()})


@app.get("/api/designer/templates")
def designer_templates() -> JSONResponse:
    return JSONResponse({"templates": _TEMPLATES.list_names()})


@app.get("/api/designer/template")
def designer_template_get(name: str) -> JSONResponse:
    tpl = _TEMPLATES.get(name)
    if not tpl:
        return JSONResponse({"error": "템플릿을 찾을 수 없습니다."}, status_code=404)
    out = dict(tpl)
    # 함께 저장된 양식 PDF가 있으면 문서로 등록해 캔버스에 바로 보여준다
    pdf = _tpl_pdf_path(name)
    if pdf.exists():
        try:
            doc = read_pdf(str(pdf))
            doc_id = uuid.uuid4().hex[:10]
            _PDF_DOCS[doc_id] = {"pdf_path": str(pdf), "doc": doc}
            out["doc_id"] = doc_id
            out["pages"] = [{"page_no": p.page_no, "width": p.width, "height": p.height,
                             "needs_ocr": p.needs_ocr, "ocr": getattr(p, "ocr", False)}
                            for p in doc.pages]
        except Exception:  # noqa: BLE001
            pass  # PDF가 손상돼도 박스는 그대로 사용 가능(템플릿 모드)
    return JSONResponse(out)


@app.post("/api/designer/template/delete")
def designer_template_delete(payload: dict = Body(...)) -> JSONResponse:
    name = (payload.get("name") or "").strip()
    _TEMPLATES.delete(name)
    pdf = _tpl_pdf_path(name)
    if pdf.exists():
        try:
            pdf.unlink()
        except OSError:
            pass
    return JSONResponse({"ok": True, "templates": _TEMPLATES.list_names()})


@app.post("/api/designer/apply")
async def designer_apply(
    files: list[UploadFile],
    boxes: str = Form(""),
    template: str = Form(""),
) -> JSONResponse:
    """박스(또는 저장된 템플릿)를 여러 파일에 적용해 엑셀 생성."""
    import json as _json

    box_list: list[dict]
    if template:
        tpl = _TEMPLATES.get(template)
        if not tpl:
            return JSONResponse({"error": "템플릿을 찾을 수 없습니다."}, status_code=404)
        box_list = tpl["boxes"]
    else:
        try:
            box_list = _json.loads(boxes) if boxes else []
        except _json.JSONDecodeError:
            return JSONResponse({"error": "박스 형식이 올바르지 않습니다."}, status_code=400)
    if not box_list:
        return JSONResponse({"error": "추출할 박스가 없습니다."}, status_code=400)

    fields = field_order(box_list)
    req_dir = config.UPLOAD_DIR / ("apply_" + uuid.uuid4().hex[:8])
    req_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    failed: list[dict] = []
    for uf in files:
        dest = req_dir / (uf.filename or "unnamed")
        with dest.open("wb") as f:
            shutil.copyfileobj(uf.file, f)
        if dest.suffix.lower() != ".hwpx":
            failed.append({"name": uf.filename, "error": "hwpx 아님"})
            continue
        doc = parse_hwpx(str(dest))
        if not doc.ok:
            failed.append({"name": uf.filename, "error": doc.error})
            continue
        row = apply_template(doc, box_list)
        row["_파일명"] = uf.filename
        rows.append(row)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    excel_path = config.OUTPUT_DIR / f"템플릿추출_{stamp}.xlsx"
    write_template_excel(rows, fields, str(excel_path))
    _DESIGNER["excel_path"] = str(excel_path)

    return JSONResponse({
        "rows": rows,
        "fields": fields,
        "ok_count": len(rows),
        "failed": failed,
    })


@app.get("/api/designer/download")
def designer_download() -> FileResponse:
    path = _DESIGNER.get("excel_path")
    if not path:
        return JSONResponse({"error": "먼저 적용을 실행하세요."}, status_code=404)  # type: ignore[return-value]
    fname = str(path).replace("\\", "/").split("/")[-1]
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=fname,
    )


# ─────────────── PDF 통합 디자이너 (픽셀 박스) ───────────────

@app.get("/pdf-designer")
def pdf_designer_page() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "pdf_designer.html")


@app.get("/extract")
def extract_page() -> FileResponse:
    """데이터 추출 관리 — 저장된 템플릿으로 조사표 파일 일괄 처리(템플릿 디자이너에서 분리)."""
    return FileResponse(config.STATIC_DIR / "extract.html")


@app.get("/manual")
def manual_page() -> FileResponse:
    """사용 설명서(그림 포함 한 파일) — tools/build_manual.py 가 docs/manual.md 에서 만들어 web/manual.html 에 둔다.
    포터블에서는 빌드 스펙이 static/manual.html 로 넣고, 소스 실행에서는 web/ 의 파일을 읽는다."""
    for p in (config.STATIC_DIR / "manual.html", config.BUNDLE_DIR / "web" / "manual.html"):
        if p.exists():
            return FileResponse(str(p), media_type="text/html")
    return JSONResponse({"error": "설명서 파일이 없습니다 — python tools/build_manual.py 로 만드세요."}, status_code=404)


@app.get("/entry")
def entry_page() -> FileResponse:
    """데이터 입력 관리 — 템플릿을 현장 입력용 디지털 양식으로 공유하고 기록을 모은다."""
    return FileResponse(config.STATIC_DIR / "entry.html")


# ─────────────── 데이터 입력 관리 — 디지털 입력 양식(오토다타 웹의 Durable Object 와 통신) ───────────────
# 모두 이 PC 의 작업 화면에서만 부른다(web_entry_guard 가 다른 출처의 POST 를 막음). 관리 키는 응답에 넣지 않는다.

def _helper_ua() -> str:
    return f"AutoData-helper/{config.APP_VERSION.split(' ')[0]}"


def _forms_client(form_id: str | None = None) -> forms.CloudClient:
    """지금 연결된 입력 양식 서버의 클라이언트. form_id 를 주면 그 양식을 만든 서버로(서버를 바꾼 뒤의 예전 양식)."""
    st = forms.settings(config.BASE_DIR)
    client = forms.CloudClient(st["origin"], st["publish_key"], user_agent=_helper_ua())
    return forms.client_for(_FORMS.get(form_id) if form_id and forms.valid_id(form_id) else None, client)


def _forms_err(e: forms.FormsError) -> JSONResponse:
    return JSONResponse({"error": str(e)}, status_code=502 if e.code is None else (404 if e.code == 404 else 400))


def _form_or_404(form_id: str):
    if not forms.valid_id(form_id):
        return None
    return _FORMS.get(form_id)


@app.get("/api/forms")
def forms_list() -> JSONResponse:
    st = forms.settings(config.BASE_DIR)
    return JSONResponse({"forms": [forms.public_dto(f) for f in _FORMS.list()], "origin": st["origin"],
                         "publish_key_set": bool(st["publish_key"]), "server_source": st["source"],
                         "server_message": "" if st["origin"] else forms.NOT_CONNECTED})


@app.get("/api/forms/server")
def forms_server_get() -> JSONResponse:
    """입력 양식 서버 설정(키는 돌려주지 않는다 — 설정 여부만)."""
    st = forms.settings(config.BASE_DIR)
    return JSONResponse({"origin": st["origin"], "publish_key_set": bool(st["publish_key"]), "source": st["source"],
                         "file": forms.SERVER_FILE})


@app.post("/api/forms/server")
def forms_server_save(payload: dict = Body(...)) -> JSONResponse:
    """서버 주소·만들기 키 저장(키는 DPAPI 암호화, 빈 값이면 기존 키 유지). 저장 전에 연결을 확인한다(check=false 면 건너뜀)."""
    origin = str(payload.get("origin") or "")
    key = str(payload.get("publish_key") or "")
    try:
        norm = forms.normalize_origin(origin)
        if norm and payload.get("check", True):
            cur = forms.load_server(config.BASE_DIR)
            k = key.strip() or (cur["publish_key"] if cur["origin"] == norm else "")
            chk = forms.check_server(norm, k, user_agent=_helper_ua())
            if not chk["ok"]:
                return JSONResponse({"ok": False, "error": chk["message"], "check": chk}, status_code=400)
        forms.save_server(config.BASE_DIR, norm, key, clear_key=bool(payload.get("clear_key")))
    except forms.FormsError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    st = forms.settings(config.BASE_DIR)
    return JSONResponse({"ok": True, "origin": st["origin"], "publish_key_set": bool(st["publish_key"]), "source": st["source"]})


@app.post("/api/forms/server/test")
def forms_server_test(payload: dict = Body(default={})) -> JSONResponse:
    """연결 확인 — 주소를 주면 그 주소로(키는 준 것 또는 저장된 것), 안 주면 지금 설정으로. 양식은 만들지 않는다."""
    st = forms.settings(config.BASE_DIR)
    origin = str((payload or {}).get("origin") or st["origin"])
    key = str((payload or {}).get("publish_key") or "")
    try:
        norm = forms.normalize_origin(origin)
        if not key and norm == st["origin"].rstrip("/"):
            key = st["publish_key"]
        return JSONResponse(forms.check_server(norm, key, user_agent=_helper_ua()))
    except forms.FormsError as e:
        return JSONResponse({"ok": False, "server": False, "key": False, "message": str(e)})


@app.post("/api/forms/publish")
def forms_publish(payload: dict = Body(...)) -> JSONResponse:
    """템플릿 → 디지털 양식 만들기(웹에 등록) → 공유 링크."""
    name = (payload.get("template") or "").strip()
    tpl = _TEMPLATES.get(name) if name else None
    if not tpl:
        return JSONResponse({"error": "템플릿을 찾을 수 없습니다."}, status_code=404)
    pdf = _tpl_pdf_path(name)
    try:
        form = forms.publish(_FORMS, _forms_client(), name, tpl.get("boxes") or [],
                             pdf if pdf.exists() else None,
                             title=(payload.get("title") or "").strip(), gps=bool(payload.get("gps")), weather=bool(payload.get("weather")))
    except forms.FormsError as e:
        return _forms_err(e)
    return JSONResponse({"ok": True, "form": form})


def _unique_tpl_name(base: str) -> str:
    base = " ".join(str(base or "").split())[:50] or "디지털 입력 양식"
    names = set(_TEMPLATES.list_names())
    if base not in names:
        return base
    i = 2
    while f"{base} ({i})" in names:
        i += 1
    return f"{base} ({i})"


_AUTO_SAVED: dict[str, str] = {}     # doc_id → 그 조사표로 저장한 템플릿 이름(공개 실패 후 다시 눌러도 템플릿을 늘리지 않게)


@app.post("/api/forms/auto/analyze")
def forms_auto_analyze(file: UploadFile) -> JSONResponse:
    """조사표(hwpx·pdf) 한 건 → 박스 자동 생성 → 입력 양식으로 고도화(필수·고르기 목록·날짜·사진…) → 검토 화면용 결과.

    아직 아무것도 저장하지 않는다(문서만 기억). 검토 뒤 /api/forms/auto/publish 가 템플릿 저장 + 양식 만들기.
    한글 변환·글자 인식이 오래 걸리므로 async 가 아닌 함수(작업 스레드에서 돌아 다른 요청을 막지 않음)."""
    from core import form_auto
    name = Path(file.filename or "조사표.pdf").name
    if Path(name).suffix.lower() not in (".pdf", ".hwpx", ".hwp"):
        return JSONResponse({"error": "조사표는 PDF 또는 한글(hwpx) 파일이어야 합니다."}, status_code=400)
    req_dir = config.UPLOAD_DIR / ("auto_" + uuid.uuid4().hex[:8])
    req_dir.mkdir(parents=True, exist_ok=True)
    src = req_dir / name
    with src.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    try:
        pdf_path = to_pdf(str(src), str(config.PDF_CACHE_DIR))
        doc = read_pdf(pdf_path)
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if src.suffix.lower() in (".hwpx", ".hwp"):
            msg = (f"hwpx를 PDF로 변환하지 못했습니다. 한글(HWP)이 설치되어 있어야 합니다. "
                   f"(원인: {e}) — PDF 파일을 직접 올리면 한글 없이도 됩니다.")
        return JSONResponse({"error": msg}, status_code=400)
    if doc.pages and _unread_scan_pages(doc) == len(doc.pages):
        return JSONResponse({"error": "스캔 문서인데 글자를 읽지 못했습니다 — 글자 인식(OCR) 기능을 받은 뒤 다시 올리거나, "
                                      "빈 양식 PDF(한글에서 PDF로 저장)를 올리세요.",
                             "ocr_missing": True, "ocr_setup": ocr_runtime.status()}, status_code=400)
    if _survey_info(doc, pdf_path):
        return JSONResponse({"error": "설문지(문항·척도표) 형식은 아직 디지털 입력 양식으로 자동 변환하지 않습니다. "
                                      "칸이 있는 조사표를 올리거나 템플릿 디자이너에서 박스를 직접 지정하세요."},
                            status_code=422)
    try:
        r = form_auto.auto_form(_suggest_all(doc, pdf_path), doc, pdf_path)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"양식을 분석하지 못했습니다: {e}"}, status_code=500)
    if not any((b.get("mode") != "title") and not (b.get("form") or {}).get("skip") for b in r["boxes"]):
        return JSONResponse({"error": "입력 칸을 찾지 못했습니다 — 표 테두리가 있는 조사표에서 동작합니다. "
                                      "템플릿 디자이너에서 박스를 직접 그려 저장한 뒤 템플릿으로 만드세요."}, status_code=422)
    doc_id = uuid.uuid4().hex[:10]
    _PDF_DOCS[doc_id] = {"pdf_path": pdf_path, "doc": doc}
    title = r["title"] or Path(file.filename or "").stem
    return JSONResponse({
        "doc_id": doc_id, "filename": file.filename, "title": title,
        "name": _unique_tpl_name(f"{title} · 디지털 입력"),
        "pages": [{"page_no": p.page_no, "width": p.width, "height": p.height} for p in doc.pages],
        "boxes": r["boxes"], "choices": r["choices"], "dropped": r["dropped"],
        # 작성된 조사표·스캔 조사표면 검토 화면이 '칸 이름을 확인하세요' 안내를 띄운다
        "filled_sample": r.get("filled_sample"), "scanned": bool(r.get("scanned")),
    })


@app.post("/api/forms/auto/publish")
def forms_auto_publish(payload: dict = Body(...)) -> JSONResponse:
    """검토한 박스 → 템플릿 저장(양식 PDF 함께) → 디지털 양식 만들기 → 공유 링크. 같은 이름 템플릿은 덮지 않는다."""
    doc_id = str(payload.get("doc_id") or "")
    entry = _PDF_DOCS.get(doc_id)
    if not entry:
        return JSONResponse({"error": "올린 조사표를 찾을 수 없습니다(도우미를 다시 켰다면 조사표를 다시 올려 주세요)."},
                            status_code=404)
    boxes = [b for b in (payload.get("boxes") or []) if isinstance(b, dict) and str(b.get("field") or "").strip()]
    try:
        for b in boxes:
            for k in ("x0", "y0", "x1", "y1"):
                b[k] = float(b[k])
            b["page"] = int(b.get("page", 0) or 0)
            if not isinstance(b.get("form"), dict):
                b["form"] = {}
    except (KeyError, TypeError, ValueError):
        return JSONResponse({"error": "박스 좌표가 올바르지 않습니다."}, status_code=400)
    if not boxes:
        return JSONResponse({"error": "입력 항목이 없습니다."}, status_code=400)
    # 같은 조사표로 이미 저장했으면(공개 실패 후 다시 누름) 그 템플릿을 덮는다 — 아니면 기존 템플릿을 덮지 않는 새 이름
    name = _AUTO_SAVED.get(doc_id) if _TEMPLATES.get(_AUTO_SAVED.get(doc_id, "")) else None
    name = name or _unique_tpl_name(payload.get("name") or "디지털 입력 양식")
    _TEMPLATES.save(name, boxes, origin="auto")
    _AUTO_SAVED[doc_id] = name
    pdf = _tpl_pdf_path(name)
    try:
        if Path(entry["pdf_path"]).resolve() != pdf.resolve():    # 디지털 입력용 템플릿을 다시 검토한 경우는 이미 그 자리에 있다
            shutil.copyfile(entry["pdf_path"], pdf)
    except OSError:
        pdf = None
    try:
        form = forms.publish(_FORMS, _forms_client(), name, boxes, pdf if pdf and pdf.exists() else None,
                             title=(payload.get("title") or "").strip(), gps=bool(payload.get("gps")), weather=bool(payload.get("weather")))
    except forms.FormsError as e:
        return JSONResponse({"error": f"{e} — 템플릿 '{name}' 은 저장해 두었으니 연결되면 아래 '저장된 템플릿으로 만들기'에서 "
                                      f"다시 만들 수 있습니다.", "template": name},
                            status_code=_forms_err(e).status_code)
    return JSONResponse({"ok": True, "form": form, "template": name})


@app.post("/api/forms/auto/from_template")
def forms_auto_from_template(payload: dict = Body(...)) -> JSONResponse:
    """저장된 템플릿 → 검토 화면(목록에서 고르기·칸 묶기·필수 등을 정한 뒤 양식 만들기). analyze 와 같은 꼴로 돌려준다.

    템플릿은 일괄 판독에도 쓰므로 고친 결과는 새 템플릿('… · 디지털 입력')으로 저장한다 — 조사표를 올려 만든
    디지털 입력용 템플릿(origin=auto)만 같은 이름에 덮는다."""
    name = str(payload.get("template") or "").strip()
    tpl = _TEMPLATES.get(name) if name else None
    if not tpl:
        return JSONResponse({"error": "템플릿을 찾을 수 없습니다."}, status_code=404)
    pdf = _tpl_pdf_path(name)
    if not pdf.exists():
        return JSONResponse({"error": "이 템플릿에는 양식 PDF 가 없어 검토 화면을 열 수 없습니다 — '양식 만들기'로 바로 만들거나, "
                                      "템플릿 디자이너에서 양식 PDF 를 연 채로 다시 저장하세요."}, status_code=400)
    try:
        doc = read_pdf(str(pdf), ocr_scanned=False)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"양식 PDF 를 열지 못했습니다: {e}"}, status_code=400)
    boxes = forms.dedup_boxes(copy.deepcopy(tpl.get("boxes") or []))
    for i, b in enumerate(boxes):
        b.setdefault("order", i + 1)
        if not isinstance(b.get("form"), dict):
            b["form"] = {}
    if not any(b.get("mode") != "title" for b in boxes):
        return JSONResponse({"error": "템플릿에 입력할 박스가 없습니다."}, status_code=422)
    doc_id = uuid.uuid4().hex[:10]
    _PDF_DOCS[doc_id] = {"pdf_path": str(pdf), "doc": doc}
    auto = tpl.get("origin") == "auto"
    if auto:
        _AUTO_SAVED[doc_id] = name                   # 디지털 입력용 템플릿은 같은 이름에 덮는다
    title = re.sub(r"\s*·\s*디지털 입력(\s*\(\d+\))?$", "", name) or name
    return JSONResponse({
        "doc_id": doc_id, "filename": name, "title": title,
        "name": name if auto else _unique_tpl_name(f"{title} · 디지털 입력"),
        "pages": [{"page_no": p.page_no, "width": p.width, "height": p.height} for p in doc.pages],
        "boxes": boxes, "dropped": [], "from_template": name,
    })


def _option_sets_path() -> Path:
    return Path(_FORMS.path).parent / "option_sets.json"


@app.get("/api/forms/option_sets")
def forms_option_sets() -> JSONResponse:
    """검토 화면의 '목록 불러오기'에 쓰는, 이 PC 에 저장한 선택지 목록 [{name, options}]."""
    try:
        sets = json.loads(_option_sets_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sets = []
    return JSONResponse({"sets": [s for s in sets if isinstance(s, dict) and s.get("name") and isinstance(s.get("options"), list)]})


@app.post("/api/forms/option_sets")
def forms_option_sets_save(payload: dict = Body(...)) -> JSONResponse:
    """선택지 목록 저장(같은 이름은 바꿔 쓴다) · options 를 비워 보내면 지운다."""
    name = " ".join(str(payload.get("name") or "").split())[:40]
    if not name:
        return JSONResponse({"error": "목록 이름을 적으세요."}, status_code=400)
    opts = payload.get("options") if isinstance(payload.get("options"), list) else []
    opts = list(dict.fromkeys(str(o).strip()[:40] for o in opts if str(o).strip()))[:60]
    try:
        sets = json.loads(_option_sets_path().read_text(encoding="utf-8"))
        sets = [s for s in sets if isinstance(s, dict)]
    except (OSError, ValueError):
        sets = []
    sets = [s for s in sets if s.get("name") != name]
    if opts:
        sets.append({"name": name, "options": opts})
    p = _option_sets_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(sets[-100:], ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return JSONResponse({"ok": True, "sets": sets[-100:]})


#: 웹 저장공간 절약(core/web_storage) — 설정·백업·사진 지우기·웹에서 비우기
_RELEASING: set[str] = set()
_RELEASING_LOCK = threading.Lock()


def _ws_file() -> Path:
    return web_storage.settings_path(_FORMS)


def _data_dir() -> Path:
    return Path(_FORMS.path).parent


def _release_bg(form_id: str) -> None:
    """가져오기 뒤 — 지울 때가 된 사진을 웹에서 지운다(한 시간에 한 번 · 화면 응답을 막지 않게 따로)."""
    try:
        r = web_storage.release_due(_FORMS, _forms_client(form_id), form_id, _ws_file(), _data_dir())
        if r.get("released_now") or (_FORMS.get(form_id) or {}).get("release_error"):
            _FORMS.update(form_id, release_error="")
    except Exception as e:  # noqa: BLE001 — 실패해도 가져오기는 끝났다. 다음 확인 때 다시
        _FORMS.update(form_id, release_error=str(e)[:200])
    finally:
        with _RELEASING_LOCK:
            _RELEASING.discard(form_id)


def _maybe_release(form_id: str) -> None:
    form = _FORMS.get(form_id) or {}
    last = forms._utc(form.get("release_checked"))
    if last and (datetime.now(last.tzinfo) - last).total_seconds() < web_storage.CHECK_EVERY:
        return
    with _RELEASING_LOCK:
        if form_id in _RELEASING:
            return
        _RELEASING.add(form_id)
    threading.Thread(target=_release_bg, args=(form_id,), daemon=True).start()


@app.get("/api/forms/web_storage")
def forms_web_storage() -> JSONResponse:
    return JSONResponse(web_storage.summary(_FORMS, _ws_file()))


@app.post("/api/forms/web_storage")
def forms_web_storage_save(payload: dict = Body(...)) -> JSONResponse:
    """설정 — photo_release(사진 지우기 켜기)·days(받은 뒤 며칠)·auto_backup_days(자동 백업 간격, 0=끔)·backup_dir."""
    try:
        web_storage.update_settings(_ws_file(), _data_dir(), {k: payload[k] for k in web_storage.DEFAULTS if k in payload})
    except forms.FormsError as e:
        return _forms_err(e)
    for f in _FORMS.list():                       # 설정이 바뀌면 다음 가져오기 때 바로 다시 본다
        if f.get("release_checked"):
            _FORMS.update(f["id"], release_checked="")
    return JSONResponse(web_storage.summary(_FORMS, _ws_file()))


@app.post("/api/forms/backup")
def forms_backup() -> JSONResponse:
    try:
        b = web_storage.make_backup(_data_dir(), _ws_file())
    except forms.FormsError as e:
        return _forms_err(e)
    return JSONResponse({"ok": True, "made": b, **web_storage.summary(_FORMS, _ws_file())})


@app.post("/api/forms/backup/open")
def forms_backup_open() -> JSONResponse:
    """백업 폴더 열기(이 PC 의 파일 탐색기)."""
    d = Path(web_storage.load_settings(_ws_file())["backup_dir"])
    if not d.is_dir():
        return JSONResponse({"error": "백업 폴더가 아직 없습니다 — 먼저 백업을 만드세요."}, status_code=404)
    try:
        os.startfile(str(d))                      # noqa: S606 — 윈도우 전용(이 PC 의 도우미)
    except (AttributeError, OSError) as e:
        return JSONResponse({"error": f"폴더를 열지 못했습니다: {e}", "path": str(d)}, status_code=400)
    return JSONResponse({"ok": True, "path": str(d)})


@app.post("/api/forms/{form_id}/release_now")
def forms_release_now(form_id: str) -> JSONResponse:
    """지울 때가 된 사진을 지금 확인·지우기(기다리지 않고)."""
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    try:
        r = web_storage.release_due(_FORMS, _forms_client(form_id), form_id, _ws_file(), _data_dir(), force=True)
    except forms.FormsError as e:
        return _forms_err(e)
    return JSONResponse({"ok": True, **r, "form": forms.public_dto(_FORMS.get(form_id) or {})})


@app.post("/api/forms/{form_id}/web_clear")
def forms_web_clear(form_id: str) -> JSONResponse:
    """웹에서 비우기 — 닫은 지 7일 지난 양식의 웹 기록·사진·그림을 지운다(이 PC 자료는 그대로, 먼저 백업)."""
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    try:
        r = web_storage.clear_web(_FORMS, _forms_client(form_id), form_id, _ws_file(), _data_dir())
    except forms.FormsError as e:
        return _forms_err(e)
    return JSONResponse({**r, "form": forms.public_dto(_FORMS.get(form_id) or {})})


@app.post("/api/forms/{form_id}/sync")
def forms_sync(form_id: str) -> JSONResponse:
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    try:
        r = forms.sync(_FORMS, _forms_client(form_id), form_id)
    except forms.FormsError as e:
        return _forms_err(e)
    _maybe_release(form_id)
    return JSONResponse({"ok": True, **r, "form": forms.public_dto(_FORMS.get(form_id) or {})})


def _entries_rev(form_id: str, form: dict) -> str:
    """기록 화면의 판(版) — 받은 기록·승인·닫힘이 바뀌면 달라진다. 기록 파일을 읽지 않고 파일 시각만 본다."""
    parts = []
    for name in ("entries.json", "approvals.json"):
        try:
            st = (_FORMS.root / form_id / name).stat()
            parts.append(f"{st.st_mtime_ns:x}-{st.st_size:x}")
        except OSError:
            parts.append("0")
    parts.append(f"{int(bool(form.get('closed')))}{form.get('closed_at') or ''}{form.get('web_cleared') or ''}")
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


@app.get("/api/forms/{form_id}/entries")
def forms_entries(form_id: str, limit: int = 0, offset: int = 0, day_from: str = "", day_to: str = "",
                  rev: str = "") -> JSONResponse:
    """이 PC에 받아 둔 '현재 기록'(고쳐진·삭제된 기록은 빼고, 사진은 주소로) + 건수 요약(summary).

    화면이 느려지지 않게 나눠 받는다: limit·offset = 최근 기록부터 몇 건씩, day_from·day_to = 기록 날짜(YYYY-MM-DD, 이 PC 시간대).
    rev = 화면이 가진 판 — 그 뒤로 바뀐 것이 없으면 {unchanged: true} 만 돌려준다(기록 파일을 읽지 않음).
    total = 현재 기록 전체 수, matched = 날짜 조건에 맞는 수, days = 날짜별 건수(최근 날짜부터). 인자가 없으면 전부."""
    form = _form_or_404(form_id)
    if not form:
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    now_rev = _entries_rev(form_id, form)
    if rev and rev == now_rev:
        return JSONResponse({"unchanged": True, "rev": now_rev})
    try:
        current, summary = forms.current_records(_FORMS.load_entries(form_id))
    except forms.FormsError as e:
        return _forms_err(e)
    from core import fieldctx
    ap = fieldctx.load_approvals(_FORMS, form_id)
    current.sort(key=lambda z: z.get("seq", 0), reverse=True)            # 최근 기록부터
    days: dict[str, int] = {}
    picked = []
    for e in current:
        e["created_local"] = forms.local_time(e.get("created", ""))
        day = e["created_local"][:10]
        days[day] = days.get(day, 0) + 1
        if (day_from and day < day_from) or (day_to and day > day_to):
            continue
        picked.append(e)
    matched = len(picked)
    if limit > 0:
        picked = picked[max(0, offset):max(0, offset) + min(limit, 2000)]
    else:
        picked.reverse()                                                  # 나누지 않으면 예전처럼 받은 차례대로
    out = []
    for e in picked:
        e["approval"] = fieldctx.approval_of(e, ap)   # 확인자 승인(승인 뒤 고쳐졌으면 valid=False)
        e["review"] = fieldctx.review_of(e, ap)       # 검수 상태(보완 요청·보완해 보냄 포함)
        src = e.pop("photo_src", {})        # 고쳐 보낸 기록이 다시 안 보낸 사진은 앞선 기록의 것 — 그 기록 id 로 주소를 만든다
        photos = {k: f"/api/forms/{form_id}/photo/{src.get(k, e['id'])}/{k}" for k, v in (e.get("photos") or {}).items() if v}
        out.append({**e, "photos": photos})
    return JSONResponse({"form": forms.public_dto(form), "entries": out, "summary": summary, "rev": now_rev,
                         "total": len(current), "matched": matched,
                         "days": [{"day": d, "n": n} for d, n in sorted(days.items(), reverse=True)]})


_PHOTO_IDX: dict[str, tuple[str, dict]] = {}
_THUMB_PX = 240


def _photo_index(form_id: str) -> dict:
    """기록 id → {칸: 사진 경로}. 기록 파일이 바뀔 때만 다시 읽는다 — 사진 수백 장을 부를 때 장마다 기록 전체를 읽지 않게."""
    p = _FORMS.root / form_id / "entries.json"
    try:
        st = p.stat()
        key = f"{p}|{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        key = f"{p}|none"
    hit = _PHOTO_IDX.get(form_id)
    if hit and hit[0] == key:
        return hit[1]
    idx = {str(e.get("id")): dict(e.get("photos") or {}) for e in _FORMS.load_entries(form_id)
           if isinstance(e.get("photos"), dict)}
    _PHOTO_IDX[form_id] = (key, idx)
    return idx


def _photo_thumb(form_id: str, src: Path) -> Path | None:
    """표에 쓰는 작은 사진(긴 변 240px JPEG). data/thumb_cache/<양식>/ 에 한 번 만들어 두고 원본이 바뀌면 다시 만든다.
    백업·웹 저장공간 계산에 섞이지 않게 양식 폴더 밖에 둔다. 만들 수 없으면 None(원본을 준다)."""
    try:
        st = src.stat()
    except OSError:
        return None
    d = _FORMS.root.parent / "thumb_cache" / form_id
    out = d / f"{src.stem}.{st.st_mtime_ns:x}.jpg"
    if out.exists():
        return out
    try:
        from PIL import Image, ImageOps
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob(f"{src.stem}.*.jpg"):              # 원본이 바뀌기 전의 작은 사진
            old.unlink(missing_ok=True)
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)                 # 휴대전화 사진의 회전 정보 반영
            im.thumbnail((_THUMB_PX, _THUMB_PX))
            tmp = d / f"{uuid.uuid4().hex}.tmp"
            im.convert("RGB").save(tmp, "JPEG", quality=72, optimize=True)
            os.replace(tmp, out)
        return out
    except Exception:  # noqa: BLE001 — 그림이 아니거나 깨진 파일: 원본을 그대로 준다
        return None


@app.get("/api/forms/{form_id}/photo/{entry_id}/{field}")
def forms_photo(form_id: str, entry_id: str, field: str, thumb: int = 0):
    form = _form_or_404(form_id)
    if not form:
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    try:
        rel = _photo_index(form_id).get(entry_id, {}).get(field)
    except forms.FormsError as e:
        return _forms_err(e)
    path = (_FORMS.root / form_id / rel) if rel else None
    if path and thumb:
        t = _photo_thumb(form_id, path)
        if t:
            return FileResponse(str(t), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
    if not path or not path.exists():
        return JSONResponse({"error": "사진이 없습니다."}, status_code=404)
    return FileResponse(str(path), headers={"Cache-Control": "private, max-age=3600"})


# ─────────────── 조사 프로젝트 — 관리자·부관리자·조사자 계정(core/projects.py, worker 의 ProjectRoom) ───────────────

def _projects():
    from core import projects
    return projects, projects.ProjectStore(_FORMS.path.parent / "projects.json")


def _project_client(p: dict | None = None):
    """프로젝트 서버 클라이언트 — 로그인한 프로젝트면 그 서버로, 아니면 지금 연결된 입력 양식 서버로(만들기 키 포함)."""
    from core import projects
    st = forms.settings(config.BASE_DIR)
    if p:
        return projects.ProjectClient(p["origin"], "", user_agent=_helper_ua())
    return projects.ProjectClient(st["origin"], st["publish_key"], user_agent=_helper_ua())


def _proj_call(fn):
    try:
        return JSONResponse(fn())
    except forms.FormsError as e:
        code = e.code if e.code in (400, 401, 403, 404, 409, 429) else None
        return JSONResponse({"error": str(e), "relogin": e.code == 401}, status_code=code or 502)


@app.get("/api/projects")
def projects_list() -> JSONResponse:
    pj, store = _projects()
    return JSONResponse({"projects": [pj.public(p) for p in store.list()], "origin": forms.settings(config.BASE_DIR)["origin"]})


@app.post("/api/projects")
def projects_create(payload: dict = Body(...)) -> JSONResponse:
    pj, store = _projects()
    return _proj_call(lambda: pj.create(store, _project_client(), str(payload.get("title") or ""), str(payload.get("name") or ""),
                                        str(payload.get("password") or "")))


@app.post("/api/projects/login")
def projects_login(payload: dict = Body(...)) -> JSONResponse:
    """다른 PC 의 관리자 — 프로젝트 주소 + 이름·비밀번호(초대 코드가 있으면 부관리자로 수락)."""
    pj, store = _projects()

    def go():
        origin, pid, _ = pj.parse_project_url(str(payload.get("url") or ""))
        client = pj.ProjectClient(origin, "", user_agent=_helper_ua())
        return pj.login(store, client, _FORMS, pid, str(payload.get("name") or ""), str(payload.get("secret") or ""),
                        str(payload.get("code") or "").strip())
    return _proj_call(go)


@app.get("/api/projects/{pid}")
def projects_get(pid: str) -> JSONResponse:
    pj, store = _projects()
    return _proj_call(lambda: pj.overview(store, _project_client(pj.need(store, pid)), _FORMS, pid))


@app.post("/api/projects/{pid}/members/bulk")
def projects_bulk(pid: str, payload: dict = Body(...)) -> JSONResponse:
    pj, store = _projects()
    rows = payload.get("members")
    if not isinstance(rows, list) or not rows or len(rows) > 300:
        return JSONResponse({"error": "등록할 명단이 없거나 너무 깁니다(300명까지)."}, status_code=400)
    clean = [{"name": str((r or {}).get("name") or "")[:30], "org": str((r or {}).get("org") or "")[:60],
              "license": str((r or {}).get("license") or "")[:40]} for r in rows if isinstance(r, dict)]
    return _proj_call(lambda: pj.bulk_register(store, _project_client(pj.need(store, pid)), pid, clean))


@app.post("/api/projects/{pid}/members/{mid}")
def projects_member(pid: str, mid: str, payload: dict = Body(...)) -> JSONResponse:
    pj, store = _projects()
    ch = {k: payload[k] for k in ("status", "role", "secret", "unlock", "assign", "org", "license") if k in payload}

    def go():
        p = pj.need(store, pid)
        return _project_client(p).set_member(pid, p["token"], mid, ch)
    return _proj_call(go)


@app.post("/api/projects/{pid}/invite")
def projects_invite(pid: str) -> JSONResponse:
    pj, store = _projects()

    def go():
        p = pj.need(store, pid)
        r = _project_client(p).invite(pid, p["token"])
        return {**r, "url": p["portal"]}
    return _proj_call(go)


@app.post("/api/projects/{pid}/settings")
def projects_settings(pid: str, payload: dict = Body(...)) -> JSONResponse:
    pj, store = _projects()
    ch = {k: payload[k] for k in ("join_open", "members_only", "rotate_join", "title", "notice", "start", "end", "goal") if k in payload}

    def go():
        p = pj.need(store, pid)
        return _project_client(p).settings(pid, p["token"], ch)
    return _proj_call(go)


@app.post("/api/projects/{pid}/secret")
def projects_secret(pid: str, payload: dict = Body(...)) -> JSONResponse:
    pj, store = _projects()

    def go():
        p = pj.need(store, pid)
        return _project_client(p).change_secret(pid, p["token"], str(payload.get("old") or ""), str(payload.get("new") or ""))
    return _proj_call(go)


@app.post("/api/projects/{pid}/forms")
def projects_add_form(pid: str, payload: dict = Body(...)) -> JSONResponse:
    pj, store = _projects()
    return _proj_call(lambda: pj.add_form(store, _project_client(pj.need(store, pid)), _FORMS, pid, str(payload.get("form_id") or "")))


@app.delete("/api/projects/{pid}/forms/{form_id}")
def projects_remove_form(pid: str, form_id: str) -> JSONResponse:
    pj, store = _projects()
    return _proj_call(lambda: pj.remove_form(store, _project_client(pj.need(store, pid)), _FORMS, pid, form_id))


@app.post("/api/projects/{pid}/import/{form_id}")
def projects_import(pid: str, form_id: str) -> JSONResponse:
    pj, store = _projects()
    return _proj_call(lambda: {"form": pj.import_form(store, _project_client(pj.need(store, pid)), _FORMS, pid, form_id)})


@app.post("/api/projects/{pid}/transfer")
def projects_transfer(pid: str, payload: dict = Body(...)) -> JSONResponse:
    """만든 사람 넘기기 — 활동 중인 부관리자에게. 이 PC 의 나는 부관리자가 된다."""
    pj, store = _projects()
    return _proj_call(lambda: pj.transfer(store, _project_client(pj.need(store, pid)), pid, str(payload.get("member_id") or "")))


@app.get("/api/projects/{pid}/audit")
def projects_audit(pid: str, before: int = 0) -> JSONResponse:
    pj, store = _projects()

    def go():
        p = pj.need(store, pid)
        return _project_client(p).audit(pid, p["token"], before)
    return _proj_call(go)


@app.post("/api/projects/{pid}/roster")
async def projects_roster(pid: str, file: UploadFile) -> JSONResponse:
    """조사자 명단(엑셀·CSV: 이름·소속·자격번호) 미리 보기 — 등록은 /members/bulk."""
    pj, _ = _projects()
    data = await file.read()
    if len(data) > 5 * 1024 * 1024:
        return JSONResponse({"error": "명단 파일이 너무 큽니다(5MB 까지)."}, status_code=413)
    return _proj_call(lambda: {"members": pj.parse_roster(data, Path(file.filename or "roster.csv").name)})


@app.get("/api/projects/{pid}/dashboard")
def projects_dashboard(pid: str, sync: int = 0) -> JSONResponse:
    """진행 현황 — sync=1 이면 이 PC 에 있는 프로젝트 양식의 새 기록을 먼저 가져온다."""
    pj, store = _projects()
    return _proj_call(lambda: pj.dashboard(store, _project_client(pj.need(store, pid)), _FORMS, pid, bool(sync)))


@app.get("/api/projects/{pid}/report.xlsx")
def projects_report(pid: str):
    """실적표 엑셀 — 조사자별·날짜별·구역별 · 통합 기록."""
    import urllib.parse as _up
    pj, store = _projects()
    try:
        data, name = pj.report_xlsx(store, _project_client(pj.need(store, pid)), _FORMS, pid)
    except forms.FormsError as e:
        return JSONResponse({"error": str(e)}, status_code=e.code if e.code in (400, 401, 403, 404) else 502)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{_up.quote(name)}", "Cache-Control": "no-store"})


@app.get("/api/projects/{pid}/qr.svg")
def projects_qr(pid: str):
    """조사자 가입 링크 QR."""
    pj, store = _projects()
    try:
        p = pj.need(store, pid)
        me = _project_client(p).me(pid, p["token"])
    except forms.FormsError as e:
        return JSONResponse({"error": str(e)}, status_code=404 if e.code == 404 else 502)
    jc = me.get("join_url") or ""
    if not jc:
        return JSONResponse({"error": "가입 링크가 없습니다."}, status_code=404)
    return Response(forms.qr_svg(jc), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@app.post("/api/projects/{pid}/logout")
def projects_logout(pid: str) -> JSONResponse:
    pj, store = _projects()
    return _proj_call(lambda: pj.logout(store, _project_client(pj.need(store, pid)), pid))


@app.delete("/api/projects/{pid}")
def projects_destroy(pid: str) -> JSONResponse:
    """프로젝트 지우기(만든 사람) — 양식·기록은 그대로, 프로젝트·계정만 지운다."""
    pj, store = _projects()

    def go():
        p = pj.need(store, pid)
        _project_client(p).destroy(pid, p["token"])
        store.remove(pid)
        for f in _FORMS.list():
            if f.get("project") == pid and not forms.is_project_copy(f):
                _FORMS.update(f["id"], project="", project_title="")
        return {"ok": True}
    return _proj_call(go)


@app.get("/api/forms/{form_id}/qr.svg")
def forms_qr(form_id: str):
    form = _form_or_404(form_id)
    if not form:
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    return Response(forms.qr_svg(form["share_url"]), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-store"})


@app.post("/api/forms/{form_id}/close")
def forms_close(form_id: str) -> JSONResponse:
    return _forms_set_closed(form_id, True)


@app.post("/api/forms/{form_id}/open")
def forms_open(form_id: str) -> JSONResponse:
    return _forms_set_closed(form_id, False)


def _forms_set_closed(form_id: str, closed: bool) -> JSONResponse:
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    try:
        form = forms.set_closed(_FORMS, _forms_client(form_id), form_id, closed)
    except forms.FormsError as e:
        return _forms_err(e)
    return JSONResponse({"ok": True, "form": form})


@app.post("/api/forms/{form_id}/delete")
def forms_delete(form_id: str) -> JSONResponse:
    """웹의 양식·기록과 이 PC의 보관 폴더를 지운다(내보낸 엑셀·PDF 는 output 에 남음)."""
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    try:
        forms.delete(_FORMS, _forms_client(form_id), form_id)
    except forms.FormsError as e:
        return _forms_err(e)
    return JSONResponse({"ok": True, "forms": [forms.public_dto(f) for f in _FORMS.list()]})


@app.get("/api/forms/{form_id}/excel")
def forms_excel(form_id: str):
    form = _form_or_404(form_id)
    if not form:
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = config.OUTPUT_DIR / f"디지털입력_{forms.safe_name(form.get('title'))}_{stamp}.xlsx"
    try:
        forms.export_excel(_FORMS, form_id, out)
    except forms.FormsError as e:
        return _forms_err(e)
    return FileResponse(str(out), filename=out.name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.get("/api/forms/{form_id}/pdf")
def forms_pdf(form_id: str, entry: str = "", proof: int = 0):
    form = _form_or_404(form_id)
    if not form:
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = config.OUTPUT_DIR / f"현장조사표{'_증빙' if proof else ''}_{forms.safe_name(form.get('title'))}_{stamp}.pdf"
    try:
        forms.export_pdf(_FORMS, form_id, out, entry_id=entry or None, proof=bool(proof))
    except forms.FormsError as e:
        return _forms_err(e)
    return FileResponse(str(out), filename=out.name, media_type="application/pdf")


# ---------------------------------------------------------------- 종이 원본 대조(옮겨 적기) — core/sheets.py
# 원본 처리(정합·칸 판독)는 쪽마다 수 초가 걸려 작업 스레드에서 돌리고, 화면은 진행을 묻는다.
_SHEET_JOBS: dict[str, dict] = {}
_SHEET_EXT = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp")


@app.post("/api/forms/{form_id}/sheets")
async def forms_sheets_upload(form_id: str, files: list[UploadFile]) -> JSONResponse:
    """작성된 종이 조사표(스캔 PDF·사진 여러 개) → 원본 벌마다 정합·칸 신호 → 웹(옮겨 적기 링크). 작업 id 를 돌려준다."""
    import threading

    from core import sheets
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    data: list[tuple[str, bytes]] = []
    total = 0
    for f in files or []:
        name = Path(f.filename or "원본").name
        if Path(name).suffix.lower() not in _SHEET_EXT:
            return JSONResponse({"error": f"{name}: 스캔 PDF 나 사진(JPG·PNG) 파일이어야 합니다."}, status_code=400)
        b = await f.read()
        total += len(b)
        if total > 400 * 1024 * 1024:
            return JSONResponse({"error": "한 번에 올리는 원본이 너무 큽니다(400MB 까지) — 나누어 올리세요."}, status_code=413)
        data.append((name, b))
    if not data:
        return JSONResponse({"error": "원본 파일을 고르세요."}, status_code=400)
    job = uuid.uuid4().hex[:10]
    st = _SHEET_JOBS[job] = {"form": form_id, "state": "run", "done": 0, "total": 0, "msg": "원본을 여는 중…"}

    def work():
        def prog(i, n, m):
            st.update(done=i, total=n, msg=m)
        try:
            st.update(state="ok", result=sheets.upload(_FORMS, _forms_client(form_id), form_id, data, progress=prog))
        except forms.FormsError as e:
            st.update(state="err", error=str(e))
        except Exception as e:  # noqa: BLE001
            st.update(state="err", error=f"원본을 처리하지 못했습니다: {e}")

    threading.Thread(target=work, daemon=True, name="sheets-" + job).start()
    return JSONResponse({"job": job})


@app.get("/api/forms/{form_id}/sheets/job/{job}")
def forms_sheets_job(form_id: str, job: str) -> JSONResponse:
    st = _SHEET_JOBS.get(job)
    if not st or st.get("form") != form_id:
        return JSONResponse({"error": "없는 작업입니다."}, status_code=404)
    return JSONResponse({k: v for k, v in st.items() if k != "form"})


@app.get("/api/forms/{form_id}/sheets")
def forms_sheets_list(form_id: str) -> JSONResponse:
    from core import sheets
    try:
        return JSONResponse(sheets.list_sheets(_FORMS, _forms_client(form_id), form_id))
    except forms.FormsError as e:
        return _forms_err(e)


@app.delete("/api/forms/{form_id}/sheets/{sid}")
def forms_sheets_delete(form_id: str, sid: str) -> JSONResponse:
    from core import sheets
    try:
        sheets.delete_sheet(_FORMS, _forms_client(form_id), form_id, sid)
    except forms.FormsError as e:
        return _forms_err(e)
    return JSONResponse({"ok": True})


@app.get("/api/forms/{form_id}/sheets/{sid}/page/{page}")
def forms_sheets_page(form_id: str, sid: str, page: int):
    from core import sheets
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    p = sheets.sheet_page(_FORMS, form_id, sid, page)
    if not p:
        return JSONResponse({"error": "원본 그림이 없습니다."}, status_code=404)
    return FileResponse(str(p), media_type="image/jpeg")


@app.get("/api/forms/{form_id}/quality")
def forms_quality(form_id: str) -> JSONResponse:
    """옮겨 적은 기록의 전사 품질 — 칸별·보낸 사람별 오류율, 주의 칸 후보."""
    from core import sheets
    try:
        return JSONResponse(sheets.quality_report(_FORMS, form_id))
    except forms.FormsError as e:
        return _forms_err(e)


@app.post("/api/forms/{form_id}/caution")
def forms_caution(form_id: str, payload: dict = Body(...)) -> JSONResponse:
    from core import sheets
    keys = payload.get("keys") if isinstance(payload.get("keys"), list) else []
    try:
        return JSONResponse({"ok": True, **sheets.set_caution(_FORMS, _forms_client(form_id), form_id, keys)})
    except forms.FormsError as e:
        return _forms_err(e)


# ---------------------------------------------------------------- 현장 맥락 — core/fieldctx.py (조사구역·종 목록·조사자 링크·승인)

@app.post("/api/forms/{form_id}/zones")
async def forms_zones(form_id: str, file: UploadFile) -> JSONResponse:
    from core import fieldctx
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    data = await file.read()
    if len(data) > 20 * 1024 * 1024:
        return JSONResponse({"error": "조사구역 파일이 너무 큽니다(20MB 까지)."}, status_code=413)
    try:
        return JSONResponse({"ok": True, **fieldctx.upload_zones(_FORMS, _forms_client(form_id), form_id, data, Path(file.filename or "zones.geojson").name)})
    except forms.FormsError as e:
        return _forms_err(e)


@app.post("/api/forms/{form_id}/species")
async def forms_species(form_id: str, file: UploadFile) -> JSONResponse:
    from core import fieldctx
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    data = await file.read()
    if len(data) > 40 * 1024 * 1024:
        return JSONResponse({"error": "종 목록 파일이 너무 큽니다(40MB 까지)."}, status_code=413)
    try:
        r = await run_in_threadpool(fieldctx.upload_species, _FORMS, _forms_client(form_id), form_id, data, Path(file.filename or "species.csv").name)   # 큰 목록(국가생물종목록 22MB)은 따로
        return JSONResponse({"ok": True, **r, "form": forms.public_dto(_FORMS.get(form_id) or {})})
    except forms.FormsError as e:
        return _forms_err(e)


@app.post("/api/forms/{form_id}/species/nsl")
def forms_species_nsl(form_id: str, payload: dict = Body(...)) -> JSONResponse:
    """이 PC 에 저장한 국가생물종목록에서 조사 분류군(관리분류군)을 골라 이 양식의 종 사전으로."""
    from core import fieldctx
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    groups = payload.get("groups") if isinstance(payload.get("groups"), list) else []
    try:
        r = fieldctx.use_nsl(_FORMS, _forms_client(form_id), form_id, [str(g) for g in groups][:30])
        return JSONResponse({"ok": True, **r, "form": forms.public_dto(_FORMS.get(form_id) or {})})
    except forms.FormsError as e:
        return _forms_err(e)


@app.get("/api/species")
def species_info() -> JSONResponse:
    from core import fieldctx
    return JSONResponse(fieldctx.species_status(_FORMS))


@app.post("/api/species/occurrence")
async def species_occurrence_upload(file: UploadFile) -> JSONResponse:
    """출현 기록 더하기(CSV·엑셀: 종명 · 날짜 · 조사구역 또는 위도·경도) — 같은 곳·같은 철에 나온 종으로 추천 순위·드문 종 확인."""
    from core import fieldctx
    data = await file.read()
    if len(data) > 40 * 1024 * 1024:
        return JSONResponse({"error": "파일이 너무 큽니다(40MB 까지)."}, status_code=413)
    try:
        return JSONResponse({"ok": True, **(await run_in_threadpool(fieldctx.add_occurrence, _FORMS, _forms_client(), data, Path(file.filename or "occ.csv").name))})
    except forms.FormsError as e:
        return _forms_err(e)


@app.post("/api/species/occurrence/clear")
def species_occurrence_clear() -> JSONResponse:
    """올린 출현 기록 지우기(받아 둔 기록에서 센 것은 남음) — 다시 보낸다."""
    from core import fieldctx
    return JSONResponse({"ok": True, **fieldctx.clear_occurrence(_FORMS, _forms_client())})


@app.post("/api/species/aliases")
async def species_aliases(file: UploadFile) -> JSONResponse:
    """이명 더하기 — 이전 판 국가생물종목록 또는 기관 이명표(이명 → 정명)."""
    from core import fieldctx
    data = await file.read()
    if len(data) > 40 * 1024 * 1024:
        return JSONResponse({"error": "파일이 너무 큽니다(40MB 까지)."}, status_code=413)
    try:
        return JSONResponse({"ok": True, **(await run_in_threadpool(fieldctx.add_aliases, _FORMS, _forms_client(), data, Path(file.filename or "aliases.csv").name))})
    except forms.FormsError as e:
        return _forms_err(e)


# GBIF 이명 가져오기는 분류군이 크면 몇 분 걸려 작업 스레드에서 — 한 번에 하나, 화면은 진행을 묻는다(다시 열어도 이어서).
_GBIF_JOB: dict = {"state": "idle"}
_GBIF_LOCK = threading.Lock()


@app.post("/api/species/gbif")
def species_gbif_start(payload: dict = Body(default={})) -> JSONResponse:
    """GBIF 에서 이명 가져오기 시작 — {"groups": [관리분류군]}(없으면 양식들이 쓰는 분류군)."""
    from core import fieldctx
    groups = payload.get("groups") or []
    if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
        return JSONResponse({"error": "groups 는 관리분류군 이름의 목록이어야 합니다."}, status_code=400)
    with _GBIF_LOCK:
        if _GBIF_JOB.get("state") == "run":
            return JSONResponse({"error": "이미 GBIF 에서 이명을 가져오는 중입니다."}, status_code=409)
        _GBIF_JOB.clear()
        _GBIF_JOB.update(state="run", done=0, total=0, groups=groups)

    def work():
        def prog(i, n):
            _GBIF_JOB.update(done=i, total=n)
        try:
            _GBIF_JOB.update(state="ok", result=fieldctx.gbif_import(_FORMS, _forms_client(), groups, progress=prog))
        except forms.FormsError as e:
            _GBIF_JOB.update(state="err", error=str(e))
        except Exception as e:  # noqa: BLE001
            _GBIF_JOB.update(state="err", error=f"GBIF 이명을 가져오지 못했습니다: {e}")

    threading.Thread(target=work, daemon=True, name="gbif").start()
    return JSONResponse({"ok": True})


@app.get("/api/species/gbif")
def species_gbif_status() -> JSONResponse:
    return JSONResponse(dict(_GBIF_JOB))


@app.post("/api/forms/{form_id}/surveyors")
def forms_surveyor_issue(form_id: str, payload: dict = Body(...)) -> JSONResponse:
    from core import fieldctx
    try:
        item = fieldctx.issue_surveyor(_FORMS, form_id, payload.get("name"), payload.get("org") or "",
                                       payload.get("license") or "", int(payload.get("days") or 90))
    except (ValueError, TypeError):
        return JSONResponse({"error": "유효 기간(일)은 숫자여야 합니다."}, status_code=400)
    except forms.FormsError as e:
        return _forms_err(e)
    return JSONResponse({"ok": True, "surveyor": item, "form": forms.public_dto(_FORMS.get(form_id) or {})})


@app.post("/api/forms/{form_id}/surveyors/{sid}/revoke")
def forms_surveyor_revoke(form_id: str, sid: str) -> JSONResponse:
    from core import fieldctx
    try:
        fieldctx.revoke_surveyor(_FORMS, _forms_client(form_id), form_id, sid)
    except forms.FormsError as e:
        return _forms_err(e)
    return JSONResponse({"ok": True, "form": forms.public_dto(_FORMS.get(form_id) or {})})


@app.get("/api/forms/{form_id}/surveyors/{sid}/qr.svg")
def forms_surveyor_qr(form_id: str, sid: str):
    form = _form_or_404(form_id)
    s = next((x for x in (form or {}).get("surveyors") or [] if x.get("sid") == sid), None)
    if not s:
        return JSONResponse({"error": "없는 조사자 링크입니다."}, status_code=404)
    return Response(forms.qr_svg(s["url"]), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@app.post("/api/forms/{form_id}/approve")
def forms_approve(form_id: str, payload: dict = Body(...)) -> JSONResponse:
    """확인자 승인 — 승인 뒤 값이 바뀌면 무효. unapprove: true 면 승인 취소."""
    from core import fieldctx
    if not _form_or_404(form_id):
        return JSONResponse({"error": "없는 양식입니다."}, status_code=404)
    try:
        client = _forms_client(form_id)
        eid = str(payload.get("entry") or "")
        if payload.get("unapprove"):
            return JSONResponse({"ok": True, "approval": None, "warn": fieldctx.unapprove(_FORMS, form_id, eid, client)})
        if payload.get("fix"):            # 보완 요청 — 조사자 포털 '내 기록'에 메모가 보인다
            r = fieldctx.request_fix(_FORMS, form_id, eid, payload.get("name"), payload.get("note"), client)
            return JSONResponse({"ok": True, "review": r, "warn": r.get("warn", "")})
        a = fieldctx.approve(_FORMS, form_id, eid, payload.get("name"), client)
        return JSONResponse({"ok": True, "approval": a, "warn": a.get("warn", "")})
    except forms.FormsError as e:
        return _forms_err(e)


def _unread_scan_pages(doc) -> int:
    """글자를 읽지 못한 스캔 쪽 수 — 글자 레이어가 없는데 OCR도 안 된 쪽(경량 도우미에서 글자 인식 기능을 아직 안 받음)."""
    return sum(1 for p in doc.pages if p.needs_ocr and not getattr(p, "ocr", False))


def _ocr_gap_payload(gap: list[dict]) -> dict:
    """스캔 쪽을 못 읽은 파일이 있으면 응답에 붙이는 안내 — 화면이 '받기' 버튼과 함께 이유를 보여 준다.
    (없으면 빈 값을 채워 조용히 빈 행만 내려가는 일이 없게.)"""
    if not gap:
        return {}
    return {"ocr_missing": True, "ocr_gap": gap, "ocr_setup": ocr_runtime.status()}


@app.post("/api/pdf/load")
async def pdf_load(file: UploadFile) -> JSONResponse:
    """입력(hwpx/pdf) → PDF 변환/읽기 → 페이지 메타 + 자동제안 박스."""
    req_dir = config.UPLOAD_DIR / ("pdf_" + uuid.uuid4().hex[:8])
    req_dir.mkdir(parents=True, exist_ok=True)
    src = req_dir / (file.filename or "sample.hwpx")
    with src.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    try:
        pdf_path = to_pdf(str(src), str(config.PDF_CACHE_DIR))
        doc = read_pdf(pdf_path)
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if src.suffix.lower() in (".hwpx", ".hwp"):
            msg = (f"hwpx를 PDF로 변환하지 못했습니다. 한글(HWP)이 설치되어 있어야 합니다. "
                   f"(원인: {e}) — PDF 파일을 직접 올리면 한글 없이도 됩니다.")
        return JSONResponse({"error": msg}, status_code=400)

    doc_id = uuid.uuid4().hex[:10]
    _PDF_DOCS[doc_id] = {"pdf_path": pdf_path, "doc": doc}
    # 설문지(문항 번호 목록·척도표)면 칸 박스가 무의미 → 박스 없이 '설문지로 인식' 안내만
    survey = _survey_info(doc, pdf_path)
    # 표 테두리 기반 자동 제안(기본). 스캔본 등 칸이 없으면 단어 방식으로 폴백.
    boxes = [] if survey else _suggest_all(doc, pdf_path)
    # 스캔 쪽인데 글자를 못 읽었으면(경량 도우미에서 글자 인식 기능을 아직 안 받음) 화면이 받기 안내를 띄운다
    unread = _unread_scan_pages(doc)
    return JSONResponse({
        "doc_id": doc_id,
        "filename": file.filename,
        "pages": [{"page_no": p.page_no, "width": p.width, "height": p.height,
                   "needs_ocr": p.needs_ocr, "ocr": getattr(p, "ocr", False)} for p in doc.pages],
        "boxes": boxes,
        "survey": survey,
        "ocr_missing": bool(unread),
        "ocr_setup": ocr_runtime.status() if unread else None,
    })


def _survey_info(doc, pdf_path: str) -> dict | None:
    """문서의 쪽 과반이 설문지(문항 목록 또는 척도표)로 인식되면
    {pages, questions, likert, items: [{page, key, text, choices, x0..y1}]} — items 는 화면 표시용."""
    from core.likert import _COL_CACHE, parse_likert
    from core.survey import is_survey_page, survey_items
    pages: list[int] = []
    items: list[dict] = []
    questions = 0
    likert = 0
    for p in doc.pages:
        try:
            grid = parse_likert(p, fallback=_COL_CACHE.get(pdf_path))
            if grid is not None:
                likert += 1
                questions += len(grid.rows)
                pages.append(p.page_no)
                for r in grid.rows:
                    w = r.word
                    cols = r.cols or grid.columns
                    items.append({"page": p.page_no, "key": f"{r.qid}_{r.text[:18]}", "qid": r.qid,
                                  "text": r.text, "choices": 0 if r.free else len(cols),
                                  "x0": w.x0, "y0": w.y0, "x1": max(cols) + 10, "y1": w.y1})
            elif is_survey_page(p, pdf_path=pdf_path):
                its = survey_items(p)
                questions += len(its)
                items.extend(its)
                pages.append(p.page_no)
        except Exception:  # noqa: BLE001
            continue
    if not pages or len(pages) * 2 < len(doc.pages):
        return None
    return {"pages": pages, "questions": questions, "likert": likert > 0, "items": items}


def _suggest_all(doc, pdf_path: str) -> list[dict]:
    from core.pdf_pipeline import detect_title
    boxes: list[dict] = []
    for page in doc.pages:
        # 페이지 상단 큰 글씨 = 제목(위계 다름) → '제목' 모드 박스로 제안
        t = detect_title(pdf_path, page.page_no)
        if t:
            boxes.append({
                "field": "제목", "page": page.page_no, "mode": "title",
                "x0": t["x0"], "y0": t["y0"], "x1": t["x1"], "y1": t["y1"],
                "use_anchor": False, "suggested": True, "anchor": None,
            })
        # 목록형 표(머리글 + 데이터 여러 줄)는 '표(여러 행)' 박스 하나로 — 줄마다 엑셀 한 행
        from core.table_rows import suggest_table_boxes
        try:
            tboxes = suggest_table_boxes(pdf_path, page)
        except Exception:  # noqa: BLE001
            tboxes = []
        boxes.extend(tboxes)

        covers = [t.pop("_cover", None) or [t["x0"], t["y0"], t["x1"], t["y1"]] for t in tboxes]   # 큰 표 안 목록은 번호 열까지

        def in_table(b: dict) -> bool:
            cx, cy = (b["x0"] + b["x1"]) / 2, (b["y0"] + b["y1"]) / 2
            return any(r[0] - 2 <= cx <= r[2] + 2 and r[1] - 2 <= cy <= r[3] + 2 for r in covers)
        # 표 칸 전체에 박스 생성(최대) → 사용자가 삭제.
        # page 를 함께 넘겨 스캔본(선이 그림인 문서)도 이미지 격자로 칸을 잡는다.
        cell_boxes = suggest_cells_maximal(pdf_path, page.page_no, page)
        boxes.extend(b for b in (cell_boxes if cell_boxes else suggest_pixel_boxes(page))
                     if not in_table(b))
    # 문서 위치(페이지→위→왼쪽) 순서로 번호 부여
    boxes.sort(key=lambda b: (b["page"], b["y0"], b["x0"]))
    for i, b in enumerate(boxes):
        b["order"] = i + 1
    return boxes


@app.post("/api/pdf/neighbor_labels")
def pdf_neighbor_labels(payload: dict = Body(...)) -> JSONResponse:
    """박스(값 칸)의 왼쪽·위쪽 라벨 칸 텍스트 — '항목명 전환' 후보."""
    entry = _PDF_DOCS.get(payload.get("doc_id") or "")
    if not entry:
        return JSONResponse({"error": "문서를 찾을 수 없습니다."}, status_code=404)
    from core.pdf_pipeline import neighbor_labels
    try:
        out = neighbor_labels(entry["pdf_path"], int(payload.get("page", 0)),
                              {k: payload[k] for k in ("x0", "y0", "x1", "y1")})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"칸을 읽지 못했습니다: {e}"}, status_code=400)
    return JSONResponse(out)


@app.get("/api/pdf/suggest/{doc_id}")
def pdf_suggest(doc_id: str) -> JSONResponse:
    """자동 제안(표 테두리 기반) 다시 계산."""
    entry = _PDF_DOCS.get(doc_id)
    if not entry:
        return JSONResponse({"error": "문서를 찾을 수 없습니다."}, status_code=404)
    return JSONResponse({"boxes": _suggest_all(entry["doc"], entry["pdf_path"])})


def hwp_installed() -> bool:
    """한글(HWP) 설치 여부 — COM ProgID 레지스트리로 빠르게 확인(한글 실행 안 함)."""
    from core.syscheck import hwp_installed as _hwp
    return _hwp()


@app.get("/system")
def system_page() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "system.html")


@app.get("/api/system/check")
def system_check(quick: bool = False) -> JSONResponse:
    """배포용 시스템 점검 — OS·CPU·RAM·디스크·GPU·한글·브라우저·포트·쓰기·엔진·AI.
    quick=1 이면 오래 걸리는 OCR 엔진 로드는 생략."""
    from core.syscheck import run_checks
    return JSONResponse(run_checks(quick=quick))


@app.get("/api/system/report")
def system_report(quick: bool = True) -> PlainTextResponse:
    """점검 결과를 복사·전달용 텍스트로."""
    from core.syscheck import report_text, run_checks
    return PlainTextResponse(report_text(run_checks(quick=quick)))


@app.get("/api/env_status")
def env_status() -> JSONResponse:
    """실행 환경 자동 점검 — 다른 PC에서 처음 켤 때 무엇이 되고 안 되는지 안내용."""
    try:
        from core import ocr as _ocr
        ocr_ok = _ocr.available()
    except Exception:  # noqa: BLE001
        ocr_ok = False
    from core.llm_understand import available as _ai
    ai_ok, _ = _ai()
    return JSONResponse({
        "hwp": hwp_installed(),   # hwpx 변환 가능 여부(없어도 PDF는 가능)
        "ocr": ocr_ok,            # 스캔 PDF 글자 인식(선택)
        "ai": ai_ok,              # AI 자동 이해(선택)
        "hwp_download": "https://www.hancom.com/cs_center/csDownload.do",
    })


@app.get("/api/pdf/ai_status")
def pdf_ai_status() -> JSONResponse:
    """AI 자동 이해 사용 가능 여부(패키지+API키)."""
    from core.llm_understand import available
    ok, msg = available()
    return JSONResponse({"available": ok, "message": msg})


@app.post("/api/pdf/ai_understand/{doc_id}")
def pdf_ai_understand(doc_id: str) -> JSONResponse:
    """Claude API로 양식을 이해해 추출 항목을 자동 제안·명명(선택 기능)."""
    entry = _PDF_DOCS.get(doc_id)
    if not entry:
        return JSONResponse({"error": "문서를 찾을 수 없습니다."}, status_code=404)
    from core.llm_understand import available, understand_form
    ok, msg = available()
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)
    try:
        boxes = understand_form(entry["pdf_path"], entry["doc"].pages)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"AI 이해 중 오류: {e}"}, status_code=502)
    if not boxes:
        return JSONResponse(
            {"error": "AI가 추출 항목을 찾지 못했습니다. (표 테두리가 있는 양식에서 동작합니다.)"},
            status_code=422,
        )
    return JSONResponse({"boxes": boxes})


# ─────────────── AI 번들 자동 추출 (템플릿 불필요) ───────────────

@app.get("/ai")
def ai_page() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "ai.html")


# ─────────────── AI 환경설정 (제공자·키, 암호화 저장) ───────────────

@app.get("/settings")
def settings_page() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "settings.html")


@app.get("/api/settings")
def settings_get() -> JSONResponse:
    from core import settings_store
    from core.vision_extract import available
    st = settings_store.status(config.SETTINGS_PATH)
    ok, msg = available()
    st.update({"active_available": ok, "active_message": msg})
    return JSONResponse(st)


@app.post("/api/settings/test")
def settings_test() -> JSONResponse:
    """현재 저장된 설정으로 선택 제공자에 실제 1회 호출 → 연결 성공/실패 확인."""
    from core.vision_extract import analyze_text, available
    ok, msg = available()
    if not ok:
        return JSONResponse({"ok": False, "error": msg}, status_code=400)
    try:
        reply = analyze_text("연결 확인용입니다. 'OK' 라고만 짧게 답하세요.", max_tokens=20)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": _friendly_vision_error(e)})
    return JSONResponse({"ok": True, "provider": config.AI_PROVIDER,
                         "model": config.VISION_MODEL, "reply": (reply or "").strip()[:80]})


@app.post("/api/settings")
def settings_save(payload: dict = Body(...)) -> JSONResponse:
    """제공자·키 저장(키는 DPAPI 암호화). 빈 값은 기존 키 유지. 저장 후 즉시 반영."""
    from core import settings_store
    provider = (payload.get("provider") or "claude").strip()
    incoming = payload.get("keys") or {}
    clear = payload.get("clear") or {}
    cur = settings_store.load(config.SETTINGS_PATH)
    keys = dict(cur["keys"])
    for k in settings_store.PROVIDERS:
        if clear.get(k):
            keys[k] = ""
        else:
            v = (incoming.get(k) or "").strip()
            if v:                       # 빈 값이면 기존 키 유지(실수로 지워지지 않게)
                keys[k] = v
    encrypted = settings_store.save(config.SETTINGS_PATH, provider, keys, cur.get("models"))
    config.reload_ai_settings()         # 재시작 없이 반영
    from core.vision_extract import available
    ok, msg = available()
    return JSONResponse({
        "ok": True, "encrypted": encrypted,
        "status": settings_store.status(config.SETTINGS_PATH),
        "active_available": ok, "active_message": msg,
    })


@app.get("/api/vision/status")
def vision_status() -> JSONResponse:
    from core.vision_extract import available
    ok, msg = available()
    return JSONResponse({"available": ok, "message": msg})


def _vision_groups(rows: list[dict]) -> list[dict]:
    """서식(양식)별 시트 묶음 — 미상 서식은 '양식제목'으로 세분류. core.bundle.group_rows 사용."""
    return group_rows(rows)


def _vision_regenerate_excel() -> str:
    rows: list[dict] = _VISION["rows"]  # type: ignore[assignment]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    excel_path = config.OUTPUT_DIR / f"AI추출_{stamp}.xlsx"
    write_bundle_excel(_vision_groups(rows), str(excel_path))
    _VISION["excel_path"] = str(excel_path)
    return str(excel_path)


def _friendly_vision_error(e: Exception) -> str:
    """Vision 호출 예외를 사용자 안내 문구로. 특히 이미지 403은 계정 한도 안내."""
    msg = str(e)
    low = msg.lower()
    if "403" in msg or "forbidden" in low or "request not allowed" in low:
        return ("이미지(Vision) 요청이 거부됐습니다(403). 텍스트는 되는데 이미지만 막히면 보통 "
                "Anthropic 계정의 '이미지 사용 한도' 초과입니다. 콘솔에서 사용량/지출 한도를 "
                "확인하거나 잠시 후 다시 시도하세요. (원문: " + msg + ")")
    if "429" in msg or "rate" in low:
        return "요청이 많아 잠시 제한됐습니다(429). 잠시 후 다시 시도하세요. (원문: " + msg + ")"
    return msg


@app.post("/api/vision/extract")
async def vision_extract_files(files: list[UploadFile]) -> JSONResponse:
    """업로드 파일들을 페이지별 서식 자동판별 → Vision 추출 → 서식별 엑셀 + 검수용 결과."""
    from core.vision_extract import available
    ok, msg = available()
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)
    if not files:
        return JSONResponse({"error": "파일이 없습니다."}, status_code=400)

    req_dir = config.UPLOAD_DIR / ("ai_" + uuid.uuid4().hex[:8])
    req_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    failed: list[dict] = []
    rid = 0
    for uf in files:
        dest = req_dir / (uf.filename or "unnamed")
        with dest.open("wb") as f:
            shutil.copyfileobj(uf.file, f)
        try:
            pdf_path = to_pdf(str(dest), str(config.PDF_CACHE_DIR))
            page_rows = extract_bundle(pdf_path)
        except Exception as e:  # noqa: BLE001
            failed.append({"name": uf.filename, "error": _friendly_vision_error(e)})
            continue
        for pr in page_rows:
            label_file = f"{uf.filename} p{pr['page'] + 1}"
            rows.append({
                "_id": rid, "_파일명": label_file,
                "page": pr["page"], "form": pr["form"], "label": pr["label"],
                "form_title": pr.get("form_title", ""),
                "confidence": pr["confidence"], "route_source": pr.get("route_source", ""),
                "values": pr.get("values", {}), "flags": pr.get("flags", {}),
            })
            rid += 1

    # 이상치(오추출 의심) 교차검사 — 같은 '양식'(미상은 양식제목까지) 레코드끼리 비교해 튀는 값에 경고
    def _okey(r: dict) -> tuple:
        return (r["form"], _norm_title(r.get("form_title")))
    for key in {_okey(r) for r in rows}:
        grp = [r for r in rows if _okey(r) == key and r["values"]]
        if len(grp) >= 2:
            merge_outlier_flags([r["values"] for r in grp], [r["flags"] for r in grp])

    _VISION["rows"] = rows
    _vision_regenerate_excel()
    extracted = [r for r in rows if r["values"]]
    return JSONResponse({
        "rows": rows,
        "stats": {
            "files_ok": len({r["_파일명"].rsplit(" p", 1)[0] for r in rows}),
            "files_failed": len(failed),
            "pages": len(rows),
            "extracted": len(extracted),
            "flagged": sum(1 for r in extracted if r["flags"]),
        },
        "failed": failed,
    })


@app.post("/api/vision/correct")
def vision_correct(payload: dict = Body(...)) -> JSONResponse:
    """검수 수정 — 저장된 AI 추출 결과의 한 값을 고치고 엑셀 재생성."""
    rid = payload.get("id")
    field = payload.get("field")
    value = payload.get("value", "")
    rows: list[dict] = _VISION["rows"]  # type: ignore[assignment]
    row = next((r for r in rows if r["_id"] == rid), None)
    if row is None or not field:
        return JSONResponse({"error": "대상을 찾을 수 없습니다."}, status_code=400)
    row["values"][field] = value
    row["flags"].pop(field, None)  # 사람이 확인 → 플래그 해제
    if not value.strip():
        row["flags"][field] = "빈값"
    _vision_regenerate_excel()
    return JSONResponse({"ok": True, "row": row})


@app.post("/api/vision/analyze")
def vision_analyze() -> JSONResponse:
    """추출된 데이터 전체를 AI가 종합·추세 분석(텍스트) → 마크다운 반환."""
    from core.vision_extract import available
    ok, msg = available()
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)
    rows: list[dict] = _VISION.get("rows") or []  # type: ignore[assignment]
    groups = _vision_groups(rows)
    if not groups:
        return JSONResponse({"error": "먼저 AI 추출을 실행하세요."}, status_code=400)
    try:
        text = analyze_records(groups)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": _friendly_vision_error(e)}, status_code=502)
    return JSONResponse({"analysis": text})


@app.get("/api/vision/download")
def vision_download() -> FileResponse:
    path = _VISION.get("excel_path")
    if not path:
        return JSONResponse({"error": "먼저 AI 추출을 실행하세요."}, status_code=404)  # type: ignore[return-value]
    fname = str(path).replace("\\", "/").split("/")[-1]
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=fname,
    )


def _accum_status() -> dict:
    return {"total": _ACCUM.count(), "by_form": _ACCUM.label_counts()}


@app.post("/api/vision/accumulate")
def vision_accumulate() -> JSONResponse:
    """이번 회차 추출 결과(값 있는 행)를 누적 DB에 추가(양식별). 같은 파일·페이지는 갱신."""
    rows: list[dict] = _VISION.get("rows") or []  # type: ignore[assignment]
    entries = [{
        "_파일명": r.get("_파일명", ""),
        "form": r.get("form"),
        "form_title": r.get("form_title", ""),
        "label": r.get("label", ""),
        "values": r.get("values", {}),
    } for r in rows if r.get("values")]
    if not entries:
        return JSONResponse({"error": "누적할 추출 결과가 없습니다. 먼저 AI 추출을 실행하세요."},
                            status_code=400)
    added = _ACCUM.add(entries)
    return JSONResponse({"ok": True, "added": added, "updated": len(entries) - added,
                         **_accum_status()})


@app.get("/api/vision/accumulated/status")
def vision_accumulated_status() -> JSONResponse:
    return JSONResponse(_accum_status())


@app.post("/api/vision/accumulated/reset")
def vision_accumulated_reset() -> JSONResponse:
    _ACCUM.reset()
    return JSONResponse({"ok": True, **_accum_status()})


@app.get("/api/vision/accumulated/download")
def vision_accumulated_download() -> FileResponse:
    """누적 DB 전체를 양식별 시트로 묶은 엑셀로 내려받는다."""
    stored = _ACCUM.all()
    if not stored:
        return JSONResponse({"error": "누적된 데이터가 없습니다."}, status_code=404)  # type: ignore[return-value]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = config.OUTPUT_DIR / f"누적DB_{stamp}.xlsx"
    write_bundle_excel(group_rows(stored), str(out))
    return FileResponse(
        out,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=out.name,
    )


def _editable_pdf(entry: dict, doc_id: str) -> str:
    """문서 PDF를 편집 작업본으로 전환(원본 업로드·템플릿 PDF를 건드리지 않게)."""
    work = config.PDF_CACHE_DIR / f"edit_{doc_id}.pdf"
    if entry["pdf_path"] != str(work):
        shutil.copyfile(entry["pdf_path"], work)
        entry["pdf_path"] = str(work)
    return str(work)


def _pages_dto(doc) -> list[dict]:
    return [{"page_no": p.page_no, "width": p.width, "height": p.height,
             "needs_ocr": p.needs_ocr, "ocr": getattr(p, "ocr", False)} for p in doc.pages]


@app.post("/api/pdf/pages/delete")
def pdf_pages_delete(payload: dict = Body(...)) -> JSONResponse:
    """양식에서 페이지 삭제 — 필요 없는 장을 빼고 템플릿을 구성."""
    entry = _PDF_DOCS.get(payload.get("doc_id") or "")
    page_no = int(payload.get("page_no", -1))
    if not entry:
        return JSONResponse({"error": "문서를 찾을 수 없습니다."}, status_code=404)
    import fitz
    path = _editable_pdf(entry, payload["doc_id"])
    src = fitz.open(path)
    if len(src) <= 1:
        src.close()
        return JSONResponse({"error": "마지막 페이지는 삭제할 수 없습니다."}, status_code=400)
    if not (0 <= page_no < len(src)):
        src.close()
        return JSONResponse({"error": "잘못된 페이지 번호입니다."}, status_code=400)
    src.delete_page(page_no)
    tmp = path + ".tmp"
    src.save(tmp)
    src.close()
    shutil.move(tmp, path)
    # 이미 읽어 둔 쪽에서 해당 쪽만 빼고 번호를 다시 매긴다.
    # (문서를 다시 읽으면 스캔본은 OCR을 처음부터 돌려 22쪽이면 수십 초~수 분 걸린다)
    doc = entry["doc"]
    doc.pages = [p for p in doc.pages if p.page_no != page_no]
    for i, p in enumerate(doc.pages):
        p.page_no = i
    return JSONResponse({"pages": _pages_dto(doc)})


@app.post("/api/pdf/pages/add")
async def pdf_pages_add(file: UploadFile, doc_id: str = Form("")) -> JSONResponse:
    """양식 뒤에 페이지 추가 — 다른 파일(hwpx/pdf)의 페이지를 이어붙이고 자동 박스 제안."""
    entry = _PDF_DOCS.get(doc_id)
    if not entry:
        return JSONResponse({"error": "문서를 찾을 수 없습니다."}, status_code=404)
    req_dir = config.UPLOAD_DIR / ("pdfadd_" + uuid.uuid4().hex[:8])
    req_dir.mkdir(parents=True, exist_ok=True)
    dest = req_dir / (file.filename or "extra.pdf")
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    try:
        extra_pdf = to_pdf(str(dest), str(config.PDF_CACHE_DIR))
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"추가 파일 변환 실패: {e}"}, status_code=400)
    import fitz
    path = _editable_pdf(entry, doc_id)
    base = fitz.open(path)
    first_new = len(base)
    extra = fitz.open(extra_pdf)
    base.insert_pdf(extra)
    extra.close()
    tmp = path + ".tmp"
    base.save(tmp)
    base.close()
    shutil.move(tmp, path)
    # 붙인 파일만 읽어 뒤에 잇는다 — 이미 읽은 앞쪽은 다시 OCR 하지 않는다(스캔본이면 매우 느림)
    doc = entry["doc"]
    added = read_pdf(extra_pdf)
    for i, p in enumerate(added.pages):
        p.page_no = first_new + i
        doc.pages.append(p)
    # 새로 붙은 페이지에 자동 박스 제안(표 칸 기반, 없으면 단어 방식)
    new_boxes: list[dict] = []
    for p in doc.pages[first_new:]:
        cb = suggest_cells_maximal(path, p.page_no, p)
        new_boxes.extend(cb if cb else suggest_pixel_boxes(p))
    return JSONResponse({"pages": _pages_dto(doc),
                         "first_new_page": first_new, "new_boxes": new_boxes})


@app.get("/api/pdf/page/{doc_id}/{page_no}")
def pdf_page_image(doc_id: str, page_no: int):
    entry = _PDF_DOCS.get(doc_id)
    if not entry:
        return JSONResponse({"error": "문서를 찾을 수 없습니다."}, status_code=404)
    png = render_page_png(entry["pdf_path"], page_no, dpi=170)
    from fastapi.responses import Response
    return Response(content=png, media_type="image/png")


def _dedup_box_fields(boxes: list[dict]) -> tuple[list[dict], list[str]]:
    """박스 필드명을 유일화(엑셀 열 충돌 방지)하고 열 순서를 반환. 원본은 건드리지 않는다."""
    boxes = copy.deepcopy(boxes)
    seen: dict[str, int] = {}
    for b in sorted(boxes, key=lambda z: z.get("order", 0)):
        f = (b.get("field") or "항목").strip()
        if f in seen:
            seen[f] += 1
            b["field"] = f"{f} ({seen[f]})"
        else:
            seen[f] = 1
    return boxes, pdf_field_order(boxes)


def _best_template(pages: list, templates: list[dict]) -> tuple[dict | None, float]:
    """입력 페이지에 가장 잘 맞는 템플릿을 라벨 일치율로 고른다 → (템플릿, 일치율 0~1)."""
    best, best_score = None, 0.0
    for t in templates:
        tpages = {int(b["page"]) for b in t["boxes"]}
        if not tpages:
            continue
        matched = match_pages(t["boxes"], pages)
        score = len(matched) / len(tpages)
        if score > best_score:
            best, best_score = t, score
    return best, best_score


def _title_sim(a: str, b: str) -> float:
    """제목 유사도 0~1 — 공백 무시. 한쪽이 다른 쪽을 포함하면 0.9(예: '하천 조사표 1'
    vs '하천 조사표'), 그 외에는 문자열 유사율."""
    import difflib
    from core.normalize import normalize_key
    ka, kb = normalize_key(a), normalize_key(b)
    if not ka or not kb:
        return 0.0
    if ka == kb:
        return 1.0
    if ka in kb or kb in ka:
        return 0.9
    return difflib.SequenceMatcher(None, ka, kb).ratio()


def _title_match(page_title: str, tpl_title: str) -> float:
    """페이지 제목 ↔ 템플릿 제목 '확인' — 같은 양식인지 검사한 유사도.

    꼬리 번호가 서로 다르면(예: '…조사표 1' vs '…조사표 2') 다른 양식으로
    보고 -1(탈락)을 준다. 글자만 비슷한 형제 양식('…현장사진' vs
    '…현장조사표')이 섞이지 않도록, 포함 관계가 아니면 점수가 낮게 나온다."""
    import re
    from core.normalize import normalize_key
    ka, kb = normalize_key(page_title), normalize_key(tpl_title)
    if not ka or not kb:
        return 0.0
    ta = re.search(r"(\d+)$", ka)
    tb = re.search(r"(\d+)$", kb)
    if ta and tb and ta.group(1) != tb.group(1):
        return -1.0
    return _title_sim(page_title, tpl_title)


def _pdf_title_text(pdf_path, max_pages: int = 3) -> str:
    """PDF 앞쪽 페이지에서 처음 발견되는 큰 글씨 제목(양식의 제목 텍스트)."""
    from core.pdf_pipeline import detect_title
    for pno in range(max_pages):
        try:
            t = detect_title(str(pdf_path), pno)
        except Exception:  # noqa: BLE001  (페이지 범위 밖 등)
            return ""
        if t and t.get("text"):
            return t["text"]
    return ""


def _same_boxes(a: list[dict], b: list[dict]) -> bool:
    """두 박스 집합이 같은 템플릿에서 온 것인지(위치·페이지 지문 비교)."""
    def fp(bx):
        return sorted((int(x.get("page", 0)), round(float(x["x0"])), round(float(x["y0"])),
                       round(float(x["x1"])), round(float(x["y1"]))) for x in bx)
    return len(a) == len(b) and fp(a) == fp(b)


def _pdf_apply_auto(files: list[UploadFile], req_dir, stamp: str,
                    box_list: list[dict] | None = None,
                    cur_pdf_path: str | None = None,
                    overrides: dict[str, str] | None = None) -> JSONResponse:
    """기본 일괄 처리: 입력 파일의 '페이지 단위'로 템플릿과 대조해 분류한다.

    페이지마다 (제목 유사 0.6 + 라벨 일치 0.4)로 가장 맞는 템플릿에 배정하고,
    템플릿별로 배정된 페이지 안에서 묶음(조사표)을 짜서 추출한다.
    제목 유사: 페이지 큰 글씨 vs 템플릿 양식 PDF의 제목 또는 템플릿 이름(포함/유사율).
    시트는 제목 값별로 나뉘고, 제목이 전혀 없으면 시트 하나."""
    from core.analysis import find_outliers
    from core.normalize import normalize_key
    from core.pdf_pipeline import detect_title

    def _label_sets(bx: list[dict]) -> dict[int, set[str]]:
        out: dict[int, set[str]] = {}
        for b in bx:
            if b.get("mode") == "table":
                # 표(여러 행) 박스는 머리글 열 이름들이 그 쪽의 지문 — 스캔본에서 제목 OCR이
                # 깨져도 머리글(기관명·성명·연락처…)이 있으면 같은 양식으로 알아본다
                for c in b.get("columns") or []:
                    k = normalize_key(c)
                    if k and not k.startswith("열"):
                        out.setdefault(int(b.get("page", 0)), set()).add(k)
                continue
            lbl = ((b.get("anchor") or {}).get("label")) or b.get("field") or ""
            k = normalize_key(lbl)
            if k and k != "칸":
                out.setdefault(int(b.get("page", 0)), set()).add(k)
        return out

    def _page_title_of(pdf_path, pno: int) -> str:
        try:
            t = detect_title(str(pdf_path), pno)
            return (t.get("text") or "").strip() if t else ""
        except Exception:  # noqa: BLE001
            return ""

    def _mk_template(name: str, boxes: list[dict], tpdf) -> dict:
        bx, flds = _dedup_box_fields(boxes)
        if tpdf:   # 박스 자리와 맞지 않게 저장된 라벨은 따라가지 않게(좌표로 읽음)
            from core.anchor_check import validate_anchors
            validate_anchors(bx, tpdf)
        tpages = sorted({int(b.get("page", 0)) for b in bx})
        # 템플릿 페이지별 제목 — 여러 쪽에 제목이 있으면 '쪽 = 소양식' 묶음집이다
        ptitles = {tp: (_page_title_of(tpdf, tp) if tpdf else "") for tp in tpages}
        return {"name": name, "boxes": bx, "fields": flds,
                "title": next((v for v in ptitles.values() if v), ""),
                "labels": _label_sets(bx),
                "page_titles": ptitles,
                "multi": sum(1 for v in ptitles.values() if v) >= 2,
                "npages": max(1, len(tpages))}

    templates: list[dict] = []
    saved: list[tuple[str, dict]] = [(n, _TEMPLATES.get(n)) for n in _TEMPLATES.list_names()]
    saved = [(n, t) for n, t in saved if t and t.get("boxes")]
    # 같은 양식을 고쳐 가며 다른 이름으로 여러 번 저장했으면(예: 22·33·44) 쪽 배정 점수가 같아
    # 먼저 저장한 것이 이겨 버렸다(이미지 유형으로 바꾼 최신본이 무시됨) → 동점일 때 앞의 것이 배정되므로
    # ① 화면에 불러온 템플릿 ② 가장 최근 저장본 순으로 앞에 둔다.
    cur_name = next((n for n, t in saved if box_list and _same_boxes(box_list, t["boxes"])), None)
    saved.sort(key=lambda nt: nt[1].get("saved_at") or "", reverse=True)   # 최근 저장 순(없으면 뒤로, 순서 유지)
    # 조사표를 올려 자동으로 만든 디지털 입력용 템플릿(라벨 칸 뺌·선택지 칸 합침)은 사람이 다듬은 템플릿보다 뒤로
    saved.sort(key=lambda nt: 1 if nt[1].get("origin") == "auto" else 0)
    saved.sort(key=lambda nt: 0 if nt[0] == cur_name else 1)
    # 화면의 박스가 저장 템플릿을 그대로 불러온 것(템플릿 모드)이면 '현재 양식'으로
    # 중복 등록하지 않는다 — 제목 없는 복사본이 끼어들어 미등록 양식을 흡수하는 것 방지
    if box_list and cur_name is None:
        templates.append(_mk_template("현재 양식", box_list, cur_pdf_path))
    for name, t in saved:
        tpdf = _tpl_pdf_path(name)
        templates.append(_mk_template(t["name"], t["boxes"],
                                      tpdf if tpdf.exists() else None))
    # 템플릿이 하나도 없어도 진행 — 설문지(문항 번호·척도표)는 템플릿 없이 인식되므로,
    # 아무것도 못 뽑았을 때만 마지막에 안내한다.

    # 분류 단위: 묶음집(multi) 템플릿은 '페이지 하나 = 소양식 하나'로 쪼개고,
    # 일반 템플릿은 통째로 한 단위(묶음 추출 유지)
    units: list[dict] = []
    for T in templates:
        if T["multi"]:
            for tp, ptitle in T["page_titles"].items():
                ub = [b for b in T["boxes"] if int(b.get("page", 0)) == tp]
                if not ub:
                    continue
                units.append({"kind": "page", "T": T, "tp": tp,
                              "key": f"{T['name']}#{tp}",
                              "label": ptitle or f"{T['name']} {tp + 1}쪽",
                              "title": ptitle,
                              "labels": T["labels"].get(tp, set()),
                              "boxes": ub,
                              "fields": [b["field"] for b in
                                         sorted(ub, key=lambda z: z.get("order", 0))]})
        else:
            units.append({"kind": "whole", "T": T, "key": T["name"],
                          "label": T["title"] or T["name"], "title": T["title"]})
    unit_by_key = {u["key"]: u for u in units}
    overrides = overrides or {}   # 확인 절차: {페이지 제목: 유닛 key | "__discard__"}

    groups: dict[str, dict] = {}  # 제목 값 → {"label", "fields", "rows"}
    failed, match_info = [], []
    discarded: dict[str, int] = {}  # 버려진 페이지 제목 → 쪽수(맞는 양식 없음)
    ocr_gap: list[dict] = []        # 글자를 못 읽은 스캔 쪽이 있는 파일(글자 인식 기능 없음)
    for uf in files:
        dest = req_dir / (uf.filename or "unnamed")
        with dest.open("wb") as f:
            shutil.copyfileobj(uf.file, f)
        try:
            pdf_path = to_pdf(str(dest), str(config.PDF_CACHE_DIR))
            doc = read_pdf(pdf_path)
            if (n_unread := _unread_scan_pages(doc)):
                ocr_gap.append({"name": uf.filename, "pages": n_unread, "total": len(doc.pages)})

            ptitle: dict[int, str] = {}
            by_page = {p.page_no: p for p in doc.pages}
            def page_title(ip: int) -> str:
                if ip not in ptitle:
                    try:
                        t = detect_title(pdf_path, ip)
                        txt = (t.get("text") or "").strip() if t else ""
                    except Exception:  # noqa: BLE001
                        txt = ""
                    if not txt:   # 스캔(OCR) 페이지 — 글자 레이어가 없으면 OCR 단어 크기로
                        pg = by_page.get(ip)
                        if pg is not None and getattr(pg, "ocr", False):
                            from core.pdf_pipeline import detect_title_from_words
                            txt = detect_title_from_words(pg)
                    ptitle[ip] = txt
                return ptitle[ip]

            # ① 페이지 단위 배정 — 페이지마다 모든 분류 단위(소양식 쪽·전체 템플릿)와
            #    대조해 가장 유사한 쪽으로. 제목 유사가 갈라주고 라벨 일치율이 받쳐준다.
            page_text = {p.page_no: normalize_key("".join(w.text for w in p.words))
                         for p in doc.pages}

            def _lbl_hit(labels: set, text: str) -> float:
                if not labels:
                    return 0.0
                return sum(1 for l in labels if l in text) / len(labels)

            page_assign: dict[int, dict] = {}
            unmatched: list[int] = []
            for ip, text in page_text.items():
                pt = page_title(ip)
                # 확인 절차에서 사용자가 정한 처리(버림 확정 / 특정 양식으로 배정)
                ov = overrides.get(pt) if pt else None
                if ov == "__discard__":
                    unmatched.append(ip)
                    continue
                if ov and ov in unit_by_key:
                    page_assign[ip] = unit_by_key[ov]
                    continue
                best_u, best_sc, best_ts, best_ls = None, -1.0, 0.0, 0.0
                for u in units:
                    T = u["T"]
                    if u["kind"] == "page":
                        tsim = _title_match(pt, u["title"])
                        if tsim < 0:      # 제목 확인 결과 다른 양식(꼬리 번호 불일치)
                            continue
                        lbest = _lbl_hit(u["labels"], text)
                    else:
                        tsim = _title_match(pt, T["title"])
                        if tsim < 0:
                            continue
                        tsim = max(tsim, _title_sim(pt, T["name"]))
                        lbest = max((_lbl_hit(ls, text)
                                     for ls in T["labels"].values()), default=0.0)
                    sc = 0.6 * tsim + 0.4 * lbest
                    if sc > best_sc:
                        best_u, best_sc, best_ts, best_ls = u, sc, tsim, lbest
                # 확인 통과 기준 — 제목 확인이 원칙:
                #   · 제목이 사실상 같으면(포함·0.85↑, 또는 0.7↑ + 라벨 뒷받침) 배정
                #   · 제목이 '있는' 양식(유닛)에는 제목 확인 없이 라벨만으로 넣지 않음
                #     — 제목이 다른 미등록 양식을 억지로 넣지 않고 버린다.
                #   · 제목 정보가 없는 유닛(현재 양식 등)만 구조(라벨 0.35↑)로 인정.
                ok = False
                if best_u is not None:
                    unit_title = (best_u["title"] if best_u["kind"] == "page"
                                  else best_u["T"]["title"])
                    if best_ts >= 0.85 or (best_ts >= 0.7 and best_ls >= 0.25):
                        ok = True
                    elif best_ls >= 0.35 and (not unit_title or not pt):
                        ok = True   # 제목 확인이 불가능한 경우(무제 유닛/제목 없는 쪽)만 구조로
                if ok:
                    page_assign[ip] = best_u
                else:
                    unmatched.append(ip)

            # 설문지(칸 없음) 자동 인식 — 어떤 양식과도 안 맞는 페이지가 '문항 번호' 구조를
            # 가지면 버리지 않고 설문 파서로 추출한다(스캔본은 잉크 밀도로 표시 판정).
            survey_rows: list[tuple[int, dict]] = []   # (첫 쪽, 행) — 행에 '_쪽들' = 합쳐진 쪽 번호들
            if unmatched:
                from core.survey import extract_survey, is_survey_page, merge_survey_rows
                keep: list[int] = []
                prev_ip, prev_last, prev_nq = None, None, 0
                for ip in sorted(unmatched):
                    pg = by_page.get(ip)
                    if pg is None or not is_survey_page(pg, pdf_path=pdf_path):
                        keep.append(ip)
                        prev_ip = None
                        continue
                    srow = extract_survey(pg, pdf_path=pdf_path)
                    span = srow.pop("_문항범위", None)
                    nq = srow.pop("_문항수", 0)
                    # 문항 번호가 앞 쪽에서 이어지면(1~10 → 11~17) 같은 응답자 → 한 행으로 합침
                    if (prev_ip is not None and ip == prev_ip + 1 and prev_last is not None
                            and span and span[0] == prev_last + 1):
                        base = survey_rows[-1][1]
                        merge_survey_rows(base, srow, prev_nq)
                        base["_쪽들"].append(ip)
                        prev_ip, prev_last, prev_nq = ip, span[1], prev_nq + nq
                    else:
                        srow["_쪽들"] = [ip]
                        survey_rows.append((ip, srow))
                        prev_ip, prev_last, prev_nq = ip, (span[1] if span else None), nq
                unmatched = keep

            # 사진만 모은 쪽(현장 사진 대지) — 맞는 양식이 없어도 버리지 않고 사진과 설명을 한 장씩 꺼낸다.
            # 조사표·설문이 있는 파일에서는 그 쪽 바로 뒤에 이어지는 사진 쪽만(조사표에 딸린 사진 대지) —
            # 지침·보고서의 그림 쪽('<그림 10> 조사정점 설정', 화면 캡처)을 현장 사진으로 오인하지 않게.
            # 조사표·설문이 하나도 없는 파일은 사진 대지 파일로 보고 사진 쪽을 모두 꺼낸다.
            photo_rows: list[dict] = []
            if unmatched:
                from core.pdf_pipeline import crop_box_image
                from core.photos import photo_form_items, photo_page_items
                data_pages = set(page_assign) | {p for _, s in survey_rows for p in s.get("_쪽들", [])}
                taken: set[int] = set()
                keep = []
                for ip in sorted(unmatched):
                    pg = by_page.get(ip)
                    items = None
                    if pg is not None and (not data_pages or ip - 1 in data_pages or ip - 1 in taken):
                        try:   # 사진 양식(칸 이름 + 사진) 먼저, 아니면 사진 대지(사진 + 아래 설명)
                            items = photo_form_items(pdf_path, pg) or photo_page_items(pdf_path, pg)
                        except Exception:  # noqa: BLE001
                            items = None
                    if not items:
                        keep.append(ip)
                        continue
                    taken.add(ip)
                    for k, it in enumerate(items, start=1):
                        x0, y0, x1, y1 = it["rect"]
                        photo_rows.append({"_파일명": f"{uf.filename} #{ip + 1}쪽", "쪽": ip + 1, "번호": k,
                                           "설명": it["caption"],
                                           "사진": crop_box_image(pdf_path, ip, {"x0": x0, "y0": y0,
                                                                            "x1": x1, "y1": y1})})
                unmatched = keep

            # ② 추출 대상 확정 — 소양식 쪽은 '페이지 1장 = 1행',
            #    전체 템플릿은 배정된 페이지 안에서 묶음(조사표) 구성
            accepted = []  # (첫 페이지, {name, boxes, fields, title}, page_map)
            by_whole: dict[str, list[int]] = {}
            for ip, u in page_assign.items():
                if u["kind"] == "page":
                    accepted.append((ip, {"name": u["T"]["name"], "boxes": u["boxes"],
                                          "fields": u["fields"], "title": u["title"]},
                                     {u["tp"]: ip}))
                else:
                    by_whole.setdefault(u["T"]["name"], []).append(ip)
            tpl_by_name = {T["name"]: T for T in templates}
            for tname, ips in by_whole.items():
                T = tpl_by_name[tname]
                sub_pages = [p for p in doc.pages if p.page_no in ips]
                try:
                    maps = match_bundles(T["boxes"], sub_pages)
                except Exception:  # noqa: BLE001
                    maps = []
                if not maps and sub_pages:
                    # 라벨 지문이 약해 묶음을 못 짜면 — 제목으로 배정된 페이지를
                    # 템플릿 페이지 수 단위로 문서 순서대로 묶는다(제목만으로도 동작)
                    tps = sorted({int(b.get("page", 0)) for b in T["boxes"]}) or [0]
                    ips_sorted = sorted(ips)
                    for i in range(0, len(ips_sorted), len(tps)):
                        chunk = ips_sorted[i:i + len(tps)]
                        maps.append(dict(zip(tps, chunk)))
                for pm in maps:
                    if pm:
                        accepted.append((min(pm.values()),
                                         {"name": T["name"], "boxes": T["boxes"],
                                          "fields": T["fields"], "title": T["title"]},
                                         pm))
            if (not accepted and box_list
                    and not any(page_title(ip) for ip in page_text)):
                # 제목이 전혀 없는 문서(스캔 등)만 — 현재 양식으로 폴백(기존 동작).
                # 제목이 있는데 안 맞으면 억지로 넣지 않고 버림 처리한다.
                cur = templates[0]
                maps = (match_bundles(cur["boxes"], doc.pages)
                        or [match_pages(cur["boxes"], doc.pages)])
                accepted = [(min(pm.values()) if pm else 0,
                             {"name": cur["name"], "boxes": cur["boxes"],
                              "fields": cur["fields"], "title": cur["title"]}, pm)
                            for pm in maps]
            if not accepted and not survey_rows and not photo_rows:
                failed.append({"name": uf.filename,
                               "error": "맞는 양식(템플릿)이 없어 버림 처리했습니다."})
                if unmatched:
                    match_info.append({"name": uf.filename,
                                       "template": "버림(맞는 양식 없음)",
                                       "bundles": len(unmatched)})
                    for ip in unmatched:
                        t = page_title(ip) or "(제목 없음)"
                        discarded[t] = discarded.get(t, 0) + 1
                continue

            accepted.sort(key=lambda a: a[0])  # 문서 순서대로 행 생성
            # 제목이 없는 템플릿(스캔 양식 등)은 시트 하나 — 이름은 그 템플릿 쪽들 가운데 처음
            # 제대로 읽힌 큰 글씨(3자 이상, 한글 낱말 포함), 없으면 템플릿 이름.
            # (쪽마다 OCR이 조금씩 다르게 읽은 제목('!', '용', '… 제출서 {')으로 시트가 갈리지 않게)
            import re as _re
            tpl_sheet: dict[str, str] = {}
            for first_ip, ext, page_map in accepted:
                if (ext.get("title") or "").strip():
                    continue
                name = ext["name"]
                if tpl_sheet.get(name, name) != name:
                    continue
                t = (page_title(first_ip) if page_map else "").strip()
                if len(t) >= 3 and _re.search(r"[가-힣]{2,}", t):
                    tpl_sheet[name] = t
                else:   # 저장된 템플릿은 그 이름으로, 저장 안 한 '현재 양식'은 기본 시트('추출결과')로
                    tpl_sheet.setdefault(name, "" if name == "현재 양식" else name)
            tcount: dict[str, int] = {}
            for bi, (first_ip, ext, page_map) in enumerate(accepted, start=1):
                row = apply_pixel_template(doc.pages, ext["boxes"], page_map=page_map,
                                           pdf_path=pdf_path)
                fname = uf.filename if len(accepted) == 1 else f"{uf.filename} #{bi}"
                # 시트 제목: 템플릿(양식) 기준이 원칙 — 양식 쪽 제목을 시트 이름으로.
                # 차수 표기 등으로 입력 제목이 조금씩 달라도 같은 양식이면 같은 시트에
                # 축적된다. 템플릿에 제목이 없을 때만 입력 문서의 큰 글씨로 폴백.
                title = (ext.get("title") or "").strip()
                if not title:
                    title = tpl_sheet.get(ext["name"], "")     # 제목 없는 템플릿 → 시트 하나
                if not title:
                    title_field = next((b["field"] for b in sorted(ext["boxes"],
                                                                   key=lambda z: z.get("order", 0))
                                        if b.get("mode") == "title"), None)
                    title = (row.get(title_field) or "").strip() if title_field else ""
                if not title:
                    title = page_title(first_ip) if page_map else ""
                # 템플릿에 제목이 없어 입력 쪽의 큰 글씨를 썼는데 그 쪽이 스캔(OCR)이면,
                # 오탈자('… 제출서 {')로 시트가 갈리지 않게 이미 있는 비슷한 시트에 합친다
                pg0 = by_page.get(first_ip)
                if not (ext.get("title") or "").strip() and title and pg0 is not None \
                        and getattr(pg0, "ocr", False):
                    for existing in list(groups):
                        if existing and existing != title and _title_sim(title, existing) >= 0.6:
                            title = existing
                            break
                g = groups.setdefault(title, {"label": title, "fields": [], "rows": [],
                                              "num_fields": []})
                # 표(여러 행) 박스가 있으면 데이터 줄마다 한 행으로 펼친다(열 = 표 머리글)
                from core.table_rows import explode_rows
                out_rows, out_fields = explode_rows(row, ext["fields"])
                for fld in out_fields:
                    if fld not in g["fields"]:
                        g["fields"].append(fld)
                # '숫자' 유형 열은 엑셀에 수로 기록(합계·평균이 되도록)
                for b in ext["boxes"]:
                    if b.get("mode") == "number" and b["field"] not in g["num_fields"]:
                        g["num_fields"].append(b["field"])
                for r in out_rows:
                    g["rows"].append({"_파일명": fname, "_제목": title, **r})
                tcount[ext["name"]] = tcount.get(ext["name"], 0) + 1
            for ip, srow in survey_rows:
                # 설문지 제목: 섹션 머리글('Ⅰ. 의료서비스의 질')이 큰 글씨여도 그건 건너뛰고
                # 진짜 제목 줄을 고른다(글자 레이어 없는 스캔본은 일반 제목 탐지)
                try:
                    from core.survey import survey_title
                    title = survey_title(pdf_path, ip) or page_title(ip) or "설문지"
                except Exception:  # noqa: BLE001
                    title = page_title(ip) or "설문지"
                # 같은 설문인데 OCR이 제목을 쪽마다 조금씩 다르게 읽으면(오탈자·줄 끊김)
                # 이미 만든 설문 시트 중 유사한 제목으로 합친다 — 스캔(OCR) 쪽만.
                # 글자 레이어가 있는 문서는 제목이 정확하므로 '외래…조사'와 '입원…조사'처럼
                # 비슷하지만 다른 설문을 섞지 않는다.
                pg0 = by_page.get(ip)
                if pg0 is not None and getattr(pg0, "ocr", False):
                    for existing in list(groups):
                        if existing and existing != title and _title_sim(title, existing) >= 0.6:
                            title = existing
                            break
                pages_in = srow.pop("_쪽들", [ip])
                fname = (f"{uf.filename} #{pages_in[0] + 1}~{pages_in[-1] + 1}쪽" if len(pages_in) > 1
                         else f"{uf.filename} #{ip + 1}쪽")
                g = groups.setdefault(title, {"label": title, "fields": [], "rows": []})
                for fld in srow:
                    if not fld.startswith("_") and fld not in g["fields"]:
                        g["fields"].append(fld)
                g["rows"].append({"_파일명": fname, "_제목": title, **srow})
                tcount["설문지(자동 인식)"] = tcount.get("설문지(자동 인식)", 0) + 1
            if photo_rows:   # 사진 모음 쪽 — 사진 한 장이 한 행(쪽·번호·설명·사진)
                title = "현장 사진"
                g = groups.setdefault(title, {"label": title, "fields": [], "rows": []})
                for fld in ("쪽", "번호", "설명", "사진"):
                    if fld not in g["fields"]:
                        g["fields"].append(fld)
                g["rows"].extend({"_제목": title, **r} for r in photo_rows)
                tcount["사진 모음(자동 인식)"] = len({r["쪽"] for r in photo_rows})
            for tname, cnt in tcount.items():
                match_info.append({"name": uf.filename, "template": tname,
                                   "bundles": cnt})
            if unmatched:
                match_info.append({"name": uf.filename, "template": "버림(맞는 양식 없음)",
                                   "bundles": len(unmatched)})
                for ip in unmatched:
                    t = page_title(ip) or "(제목 없음)"
                    discarded[t] = discarded.get(t, 0) + 1
        except Exception as e:  # noqa: BLE001
            failed.append({"name": uf.filename, "error": str(e)})

    if not groups:
        if discarded:   # 전부 버림 — 확인 절차(재배정)를 거칠 수 있게 정상 응답으로
            _PDF_APPLY.update({"rows": [], "groups": [], "fields": [], "excel_path": None})
            return JSONResponse({"auto_classify": True, "forms": 0, "ok_count": 0,
                                 "by_form": [], "failed": failed, "match_info": match_info,
                                 "discarded": [{"title": t, "pages": n}
                                               for t, n in discarded.items()],
                                 "units": [{"key": u["key"], "label": u["label"]}
                                           for u in units],
                                 "outlier_count": 0, "report_used": False,
                                 **_ocr_gap_payload(ocr_gap)})
        if ocr_gap:
            msg = ("스캔(사진) 문서인데 글자 인식 기능이 없어 글자를 읽지 못했습니다. "
                   "글자 인식 기능을 받은 뒤 다시 처리해 주세요.")
        elif templates:
            msg = "처리된 파일이 없습니다. 양식과 입력 파일이 맞는지 확인하세요."
        else:
            msg = ("추출할 박스가 없습니다. 양식을 올려 박스를 만들거나 템플릿을 저장하세요. "
                   "(설문지는 템플릿 없이 인식되지만, 이 파일에서 설문 구조를 찾지 못했습니다)")
        return JSONResponse({"error": msg, "failed": failed, **_ocr_gap_payload(ocr_gap)}, status_code=400)
    if "" in groups:  # 제목이 없는 조사표: 전부 무제면 시트 하나, 섞였으면 별도 시트
        groups[""]["label"] = "추출결과" if len(groups) == 1 else "(제목없음)"
    group_list = list(groups.values())

    # 이상치 탐지 → 행에 부착(엑셀 셀 서식용) → 엑셀 저장
    by_form, outlier_total = [], 0
    for g in group_list:
        og = find_outliers([{f: r.get(f, "") for f in g["fields"]} for r in g["rows"]])
        for r, o in zip(g["rows"], og):
            if o:
                r["_이상치"] = {**(r.get("_이상치") or {}), **o}
        cnt = sum(len(o) for o in og)
        outlier_total += cnt
        by_form.append({"form": g["label"], "count": len(g["rows"]), "outliers": cnt})
    excel_path = config.OUTPUT_DIR / f"조사데이터_추출_{stamp}.xlsx"
    write_bundle_excel(group_list, str(excel_path))

    _PDF_APPLY["excel_path"] = str(excel_path)
    _PDF_APPLY["groups"] = group_list
    _PDF_APPLY["rows"] = [r for g in group_list for r in g["rows"]]
    _PDF_APPLY["fields"] = []
    return JSONResponse({"auto_classify": True, "forms": len(group_list),
                         "ok_count": sum(len(g["rows"]) for g in group_list),
                         "by_form": by_form, "failed": failed, "match_info": match_info,
                         "discarded": [{"title": t, "pages": n}
                                       for t, n in discarded.items()],
                         "units": [{"key": u["key"], "label": u["label"]} for u in units],
                         "outlier_count": outlier_total, "report_used": False,
                         **_ocr_gap_payload(ocr_gap)})


@app.post("/api/pdf/apply")
async def pdf_apply(files: list[UploadFile], boxes: str = Form(""),
                    report_id: str = Form(""), report_edits: str = Form(""),
                    sheet_name_field: str = Form(""), auto_classify: str = Form(""),
                    doc_id: str = Form(""), assign_overrides: str = Form(""),
                    report_template: UploadFile | None = None) -> JSONResponse:
    import json as _json
    auto = auto_classify.strip().lower() in ("1", "true", "on", "yes")
    try:
        box_list = _json.loads(boxes) if boxes else []
    except _json.JSONDecodeError:
        return JSONResponse({"error": "박스 형식 오류"}, status_code=400)
    if not box_list and not auto:
        return JSONResponse({"error": "추출할 박스가 없습니다."}, status_code=400)

    req_dir = config.UPLOAD_DIR / ("pdfapply_" + uuid.uuid4().hex[:8])
    req_dir.mkdir(parents=True, exist_ok=True)
    stamp0 = datetime.now().strftime("%Y%m%d_%H%M%S")

    # 기본 흐름: 자동 대조 + 제목별 시트. 보고서 양식(5번)을 쓸 때만 기존 경로로.
    has_report = bool(report_id) or (report_template is not None
                                     and bool(report_template.filename))
    if auto and not has_report:
        entry = _PDF_DOCS.get(doc_id) if doc_id else None
        cur_pdf = entry["pdf_path"] if entry else None
        try:
            ov = _json.loads(assign_overrides) if assign_overrides else {}
        except _json.JSONDecodeError:
            ov = {}
        return _pdf_apply_auto(files, req_dir, stamp0, box_list, cur_pdf,
                               overrides=ov if isinstance(ov, dict) else {})

    # 중복 이름은 접미사로 유일화(엑셀 열 충돌 방지). 사용자가 이름을 안 바꾼 경우 대비.
    box_list, fields = _dedup_box_fields(box_list)
    # 화면에 불러온 양식이 있으면 그 PDF로 라벨을 확인 — 박스 자리와 맞지 않는 라벨은 따라가지 않음
    _entry = _PDF_DOCS.get(doc_id) if doc_id else None
    if _entry:
        from core.anchor_check import validate_anchors
        validate_anchors(box_list, _entry["pdf_path"])

    # '제목별 분류' — 제목(위계) 박스 값으로 같은 양식끼리 시트를 묶는다.
    # 제목 박스가 없는(예전) 템플릿이면 입력 문서의 큰 글씨 제목을 감지해 폴백.
    group_field = None
    if sheet_name_field == "__group_title__":
        title_box = next((b for b in sorted(box_list, key=lambda z: z.get("order", 0))
                          if b.get("mode") == "title"), None)
        group_field = title_box["field"] if title_box else "_제목"
        sheet_name_field = group_field  # 보고서 양식 경로에선 제목이 시트 이름이 됨

    rows, failed, match_info = [], [], []
    ocr_gap: list[dict] = []
    n_tmpl_pages = len({int(b["page"]) for b in box_list})
    for uf in files:
        dest = req_dir / (uf.filename or "unnamed")
        with dest.open("wb") as f:
            shutil.copyfileobj(uf.file, f)
        try:
            pdf_path = to_pdf(str(dest), str(config.PDF_CACHE_DIR))
            doc = read_pdf(pdf_path)
            if (n_unread := _unread_scan_pages(doc)):
                ocr_gap.append({"name": uf.filename, "pages": n_unread, "total": len(doc.pages)})
            # 페이지 자동 매칭 — 한 파일에 같은 서식이 여러 묶음이면 묶음마다 한 행
            bundle_maps = match_bundles(box_list, doc.pages)
            if not bundle_maps:
                bundle_maps = [match_pages(box_list, doc.pages)]  # 기존 동작(1행) 유지
            for bi, page_map in enumerate(bundle_maps, start=1):
                row = apply_pixel_template(doc.pages, box_list, page_map=page_map,
                                           pdf_path=pdf_path)  # 유기적(라벨 칸 기준) 추출
                row["_파일명"] = (uf.filename if len(bundle_maps) == 1
                                  else f"{uf.filename} #{bi}")
                # 제목별 분류 폴백: 제목 값이 비면 이 묶음 첫 페이지의 큰 글씨를 제목으로
                if group_field and not (row.get(group_field) or "").strip():
                    from core.pdf_pipeline import detect_title
                    first_ip = min(page_map.values()) if page_map else 0
                    t = detect_title(pdf_path, first_ip)
                    if t and t.get("text"):
                        row[group_field] = t["text"]
                from core.table_rows import explode_rows
                out_rows, fields = explode_rows(row, fields)   # 표(여러 행) → 줄마다 한 행
                rows.extend(out_rows)
            match_info.append({"name": uf.filename,
                               "matched": len(bundle_maps[0]) if bundle_maps[0] else 0,
                               "bundles": len(bundle_maps),
                               "template_pages": n_tmpl_pages, "input_pages": len(doc.pages)})
        except Exception as e:  # noqa: BLE001
            failed.append({"name": uf.filename, "error": str(e)})

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_used = False

    # 이상치(오추출 의심) — 여러 파일(행) 교차비교. 엑셀 저장 전에 행에 부착해
    # 해당 칸이 주황 서식 + 사유 메모로 표시되게 한다.
    from core.analysis import find_outliers
    outliers = find_outliers([{f: r.get(f, "") for f in fields} for r in rows])
    for r, o in zip(rows, outliers):
        if o:
            r["_이상치"] = o

    # 편집된 양식(report_id) 우선, 없으면 직접 업로드한 양식(backward compat)
    tpl_path = None
    if report_id and report_id in _REPORT_DOCS:
        try:
            from core.report import save_with_edits
            edits = _json.loads(report_edits) if report_edits else {}
            tpl_path = str(req_dir / "_tpl_edited.xlsx")
            save_with_edits(_REPORT_DOCS[report_id], edits, tpl_path)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": f"보고서 양식 편집 반영 실패: {e}"}, status_code=400)
    elif report_template is not None and report_template.filename:
        tpl_path = str(req_dir / ("_tpl_" + report_template.filename))
        with open(tpl_path, "wb") as f:
            shutil.copyfileobj(report_template.file, f)

    if tpl_path:
        excel_path = config.OUTPUT_DIR / f"조사데이터_보고서_{stamp}.xlsx"
        try:
            from core.report import build_report_workbook
            build_report_workbook(tpl_path, rows, fields, str(excel_path),
                                  sheet_name_field=sheet_name_field or None,
                                  num_fields=[b["field"] for b in box_list
                                              if b.get("mode") == "number"])
            report_used = True
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": f"보고서 양식 처리 실패(엑셀 양식이 맞는지 확인): {e}"},
                                status_code=400)
    else:
        excel_path = config.OUTPUT_DIR / f"조사데이터_추출_{stamp}.xlsx"
        write_template_excel(rows, fields, str(excel_path),
                             sheet_name_field=(None if group_field else (sheet_name_field or None)),
                             group_field=group_field,
                             num_fields=[b["field"] for b in box_list
                                         if b.get("mode") == "number"])

    _PDF_APPLY["excel_path"] = str(excel_path)
    _PDF_APPLY["rows"] = rows            # AI 분석용 보관
    _PDF_APPLY["fields"] = fields
    _PDF_APPLY["groups"] = [{"label": "템플릿 추출", "fields": fields, "rows": rows,
                             "num_fields": [b["field"] for b in box_list
                                            if b.get("mode") == "number"]}]
    return JSONResponse({"rows": rows, "fields": fields, "ok_count": len(rows),
                         "failed": failed, "match_info": match_info,
                         "report_used": report_used,
                         "outliers": outliers,
                         "outlier_count": sum(len(o) for o in outliers),
                         **_ocr_gap_payload(ocr_gap)})


@app.post("/api/pdf/analyze")
def pdf_analyze() -> JSONResponse:
    """템플릿 대량추출 결과(엑셀 표)를 AI가 종합·추세 분석 → 마크다운."""
    from core.analysis import analyze_records
    from core.vision_extract import available
    ok, msg = available()
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)
    groups = _PDF_APPLY.get("groups") or []
    if not groups:
        rows = _PDF_APPLY.get("rows") or []
        fields = _PDF_APPLY.get("fields") or []
        groups = [{"label": "템플릿 추출", "fields": fields, "rows": rows}] if rows else []
    if not groups or not any(g["rows"] for g in groups):
        return JSONResponse({"error": "먼저 템플릿 추출을 실행하세요."}, status_code=400)
    try:
        text = analyze_records(groups)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": _friendly_vision_error(e)}, status_code=502)
    return JSONResponse({"analysis": text})


@app.post("/api/report/ai_draft")
def report_ai_draft(payload: dict = Body(...)) -> JSONResponse:
    """AI 보고서 양식 초안 — 추출 항목·샘플값·제목 위계로 초안 xlsx 생성.

    생성 즉시 편집기(report_id)로 장착되고, 다운로드해 엑셀에서 편집 후
    다시 업로드하는 왕복 흐름을 지원한다.
    """
    entry = _PDF_DOCS.get((payload.get("doc_id") or "").strip())
    box_list = payload.get("boxes") or []
    if not box_list:
        return JSONResponse({"error": "추출 항목(박스)이 없습니다."}, status_code=400)
    from core.llm_understand import available as _ai_ok
    ok, msg = _ai_ok()
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)

    # 필드 정리(중복 유일화, 순서 유지) + 제목 위계
    _seen: dict[str, int] = {}
    for b in sorted(box_list, key=lambda z: z.get("order", 0)):
        f = (b.get("field") or "항목").strip()
        if f in _seen:
            _seen[f] += 1
            b["field"] = f"{f} ({_seen[f]})"
        else:
            _seen[f] = 1
    fields = pdf_field_order(box_list)
    title_fields = [b["field"] for b in sorted(box_list, key=lambda z: z.get("order", 0))
                    if b.get("mode") == "title"]
    # 샘플값: 현재 불러온 기준 양식에서 1건 추출(없으면 빈 샘플)
    sample: dict = {}
    if entry:
        try:
            from core.table_rows import explode_rows
            raw = apply_pixel_template(entry["doc"].pages, box_list,
                                       pdf_path=entry["pdf_path"])
            rows0, fields = explode_rows(raw, fields)   # 표 박스는 첫 줄 값으로 샘플
            sample = rows0[0] if rows0 else {}
        except Exception:  # noqa: BLE001
            sample = {}

    rid = uuid.uuid4().hex[:10]
    path = config.REPORT_CACHE_DIR / f"{rid}.xlsx"
    try:
        from core.report_draft import make_draft
        make_draft(fields, sample, title_fields, str(path))
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"초안 생성 실패: {e}"}, status_code=502)
    _REPORT_DOCS[rid] = str(path)
    from core.report import list_placeholders, read_grid
    grid = read_grid(str(path))
    grid["report_id"] = rid
    grid["placeholders"] = list_placeholders(str(path))
    grid["filename"] = "AI초안_보고서양식.xlsx"
    grid["download_url"] = f"/api/report/draft_download/{rid}"
    return JSONResponse(grid)


@app.get("/api/report/draft_download/{rid}")
def report_draft_download(rid: str):
    path = _REPORT_DOCS.get(rid)
    if not path:
        return JSONResponse({"error": "초안을 찾을 수 없습니다."}, status_code=404)
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="AI초안_보고서양식.xlsx")


_REPORT_RESULT: dict[str, str] = {}   # 5번 '보고서 양식으로 정리' 결과 파일


@app.post("/api/report/generate")
def report_generate(payload: dict = Body(...)) -> JSONResponse:
    """5번: 4번 일괄 처리 '결과'를 보고서 양식에 채워 정리한다(재추출 없음)."""
    report_id = (payload.get("report_id") or "").strip()
    edits = payload.get("edits") or {}
    rows = _PDF_APPLY.get("rows") or []
    if not rows:
        return JSONResponse(
            {"error": "먼저 4번 일괄 처리를 실행하세요 — 그 결과로 보고서를 만듭니다."},
            status_code=400)
    src = _REPORT_DOCS.get(report_id)
    if not src:
        return JSONResponse(
            {"error": "보고서 양식을 먼저 올리거나 AI 초안을 만들어 주세요."},
            status_code=400)

    req_dir = config.UPLOAD_DIR / ("rptgen_" + uuid.uuid4().hex[:8])
    req_dir.mkdir(parents=True, exist_ok=True)
    tpl_path = str(req_dir / "_tpl_edited.xlsx")
    try:
        from core.report import build_report_workbook, save_with_edits
        save_with_edits(src, edits, tpl_path)
        fields = _PDF_APPLY.get("fields") or []
        if not fields:  # 자동 분류 결과 — 그룹 필드 합집합(순서 보존)
            for g in _PDF_APPLY.get("groups") or []:
                for f in g.get("fields", []):
                    if f not in fields:
                        fields.append(f)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        excel_path = config.OUTPUT_DIR / f"조사데이터_보고서_{stamp}.xlsx"
        sheet_field = ("_제목" if any((r.get("_제목") or "").strip() for r in rows)
                       else None)
        nums = [f for g in (_PDF_APPLY.get("groups") or []) for f in (g.get("num_fields") or [])]
        build_report_workbook(tpl_path, rows, fields, str(excel_path),
                              sheet_name_field=sheet_field, num_fields=nums)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"보고서 양식 처리 실패(엑셀 양식이 맞는지 확인): {e}"},
                            status_code=400)
    _REPORT_RESULT["path"] = str(excel_path)
    return JSONResponse({"ok": True, "rows": len(rows),
                         "download": "/api/report/result"})


@app.get("/api/report/result")
def report_result():
    path = _REPORT_RESULT.get("path")
    if not path or not Path(path).exists():
        return JSONResponse({"error": "정리된 보고서가 없습니다. 먼저 실행하세요."},
                            status_code=404)
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=Path(path).name)


# ---------- SCE(수생태계 종적 연속성 평가 프로그램) 연계 — 선택 기능 ----------
# 4번 일괄 처리 결과(서식별 시트 엑셀)를 SCE 입력 양식(구조물목록·구조물조사·어류조사…)으로 변환한다.
# 기본은 꺼짐 — 환경설정에서 켜고, 필요하면 SCE 프로그램 폴더를 지정한다(core/sce_link.py).
# 꺼져 있으면 4번 결과 화면에 SCE 버튼이 나오지 않는다(SCE를 안 쓰는 곳에 배포할 때).
_SCE: dict[str, object] = {"path": None}


def _sce_module():
    from core import sce_link
    return sce_link.module(sce_link.load(config.SCE_CONFIG_PATH))


@app.get("/api/sce/status")
def sce_status() -> JSONResponse:
    from core import sce_link
    st = sce_link.status(config.SCE_CONFIG_PATH)
    st["has_result"] = bool(_PDF_APPLY.get("excel_path"))
    return JSONResponse(st)


@app.get("/api/ocr/corrections")
def ocr_corrections_get() -> JSONResponse:
    """스캔 글자 교정 사전(data/ocr_교정사전.txt) — 파일이 없으면 설명 머리말만."""
    from core import ocr_fix
    path = config.DATA_DIR / ocr_fix.DICT_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ocr_fix.DICT_HEADER
    return JSONResponse({"text": text, "count": len(ocr_fix.load_pairs(path)),
                         "builtin": [f"{a} = {b}" for a, b in ocr_fix.DEFAULT_PAIRS]})


@app.post("/api/ocr/corrections")
def ocr_corrections_save(payload: dict = Body(default={})) -> JSONResponse:
    """교정 사전 저장 — 다음 일괄 처리부터 스캔(OCR) 문서 값에 반영된다."""
    from core import ocr_fix
    text = str(payload.get("text") or "")
    path = config.DATA_DIR / ocr_fix.DICT_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if (not text or text.endswith("\n")) else text + "\n", encoding="utf-8")
    return JSONResponse({"ok": True, "count": len(ocr_fix.load_pairs(path))})


# ---------- 글자 인식(OCR) 기능 내려받기(경량 도우미) ----------
# 공개 저장소(PyPI·PyTorch·EasyOCR)에서 받아 이 PC에만 둔다(core/ocr_runtime.py). 웹 시작 페이지 등
# 다른 사이트는 이 요청을 보낼 수 없다(web_entry_guard — 이 PC의 작업 화면에서만).
@app.get("/api/ocr/runtime")
def ocr_runtime_status() -> JSONResponse:
    return JSONResponse(ocr_runtime.status())


@app.post("/api/ocr/runtime/install")
def ocr_runtime_install(payload: dict = Body(default={})) -> JSONResponse:
    variant = str(payload.get("variant") or "")
    if variant not in ocr_runtime.VARIANTS:
        return JSONResponse({"error": "받을 판(cpu 또는 gpu)을 골라 주세요."}, status_code=400)
    if ocr_runtime.bundled():
        return JSONResponse({"error": "이 도우미에는 글자 인식 엔진이 이미 들어 있어 받을 필요가 없습니다."}, status_code=400)
    ocr_runtime.start_install(variant)
    return JSONResponse(ocr_runtime.status())


@app.post("/api/ocr/runtime/cancel")
def ocr_runtime_cancel() -> JSONResponse:
    ocr_runtime.cancel()
    return JSONResponse(ocr_runtime.status())


@app.post("/api/ocr/runtime/remove")
def ocr_runtime_remove(payload: dict = Body(default={})) -> JSONResponse:
    try:
        ocr_runtime.remove(str(payload.get("variant") or ""))
    except (ValueError, RuntimeError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse(ocr_runtime.status())


@app.post("/api/sce/config")
def sce_config(payload: dict = Body(default={})) -> JSONResponse:
    """SCE 연계 사용 여부·폴더 저장 → 저장 후 상태(불러올 수 있는지)까지 돌려준다."""
    from core import sce_link
    enabled = bool(payload.get("enabled"))
    folder = str(payload.get("path") or "").strip()
    if enabled and folder and not Path(folder).is_dir():
        return JSONResponse({"error": f"폴더를 찾을 수 없습니다: {folder}"}, status_code=400)
    sce_link.save(config.SCE_CONFIG_PATH, enabled, folder)
    st = sce_link.status(config.SCE_CONFIG_PATH)
    st["ok"] = True
    return JSONResponse(st)


@app.post("/api/sce/export")
def sce_export(payload: dict = Body(default={})) -> JSONResponse:
    """4번 결과 엑셀 → SCE 입력 양식. evaluate=true 면 SCE 평가(엑셀·워드)까지 실행해 zip 으로 묶는다."""
    import zipfile

    mod, err = _sce_module()
    if mod is None:
        return JSONResponse({"error": err}, status_code=400)
    src = _PDF_APPLY.get("excel_path")
    if not src or not Path(str(src)).exists():
        return JSONResponse({"error": "먼저 4번 일괄 처리를 실행하세요 — 그 결과를 SCE 입력 양식으로 정리합니다."},
                            status_code=400)
    river = str(payload.get("river") or "").strip()
    length = payload.get("length_km")
    try:
        length_km = float(length) if length not in (None, "") else None
    except (TypeError, ValueError):
        length_km = None
    evaluate = bool(payload.get("evaluate"))
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = config.OUTPUT_DIR / f"SCE_{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        path, rep = mod.convert(str(src), out_dir / f"SCE입력_{stamp}.xlsx",
                                river_name=river, length_km=length_km)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"SCE 입력 양식 변환 실패: {e}"}, status_code=400)
    river_used = river or (rep.rivers.most_common(1)[0][0] if rep.rivers else "")
    final = Path(str(path)).with_name(f"SCE입력_{river_used or '조사하천'}_{stamp}.xlsx")
    Path(str(path)).rename(final)
    result: dict = {
        "ok": True, "river": river_used, "n_struct": rep.n_struct, "n_surveys": rep.n_surveys,
        "n_fish": rep.n_fish_rows, "n_notes": len(rep.notes),
        "notes": [{"structure": n.structure, "round": n.round, "sheet": n.sheet, "message": n.message}
                  for n in rep.notes],
    }
    download = final
    if evaluate:
        try:
            from sce.cli import run_file  # type: ignore
            res = run_file(final, out_dir, docx=False, hwpx=True, log=lambda *_a, **_k: None)
            rv = res["result"].river
            result["evaluation"] = {
                "river_rating": rv.rating, "secured_km": rv.secured_km, "secured_pct": rv.secured_pct,
                "counts": rv.counts, "warnings": res["result"].warnings,
            }
            zpath = out_dir / f"SCE결과_{river_used or '조사하천'}_{stamp}.zip"
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
                for p in (final, res.get("xlsx"), res.get("hwpx"), res.get("docx")):
                    if p and Path(str(p)).exists():
                        z.write(str(p), Path(str(p)).name)
            download = zpath
        except Exception as e:  # noqa: BLE001
            result["evaluation_error"] = f"SCE 평가 실행 실패: {e}"
    _SCE["path"] = str(download)
    result["download"] = "/api/sce/result"
    result["filename"] = download.name
    return JSONResponse(result)


@app.get("/api/sce/result")
def sce_result():
    path = _SCE.get("path")
    if not path or not Path(str(path)).exists():
        return JSONResponse({"error": "SCE 결과가 없습니다. 먼저 내보내기를 실행하세요."}, status_code=404)
    p = Path(str(path))
    media = ("application/zip" if p.suffix == ".zip"
             else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return FileResponse(str(p), media_type=media, filename=p.name)


@app.post("/api/report/load")
async def report_load(file: UploadFile) -> JSONResponse:
    """보고서 엑셀 양식 업로드 → 격자 데이터 반환(화면 편집용). 원본은 서버 보관."""
    if not (file.filename or "").lower().endswith(".xlsx"):
        return JSONResponse({"error": "엑셀(.xlsx) 양식만 지원합니다."}, status_code=400)
    rid = uuid.uuid4().hex[:10]
    path = config.REPORT_CACHE_DIR / f"{rid}.xlsx"
    with path.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    _REPORT_DOCS[rid] = str(path)
    try:
        from core.report import list_placeholders, read_grid
        grid = read_grid(str(path))
        grid["report_id"] = rid
        grid["placeholders"] = list_placeholders(str(path))
        grid["filename"] = file.filename
        return JSONResponse(grid)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"양식을 읽지 못했습니다(엑셀 파일이 맞는지 확인): {e}"},
                            status_code=400)


@app.get("/api/pdf/download")
def pdf_download() -> FileResponse:
    path = _PDF_APPLY.get("excel_path")
    if not path:
        return JSONResponse({"error": "먼저 추출을 실행하세요."}, status_code=404)  # type: ignore[return-value]
    fname = str(path).replace("\\", "/").split("/")[-1]
    return FileResponse(path, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename=fname)


@app.get("/api/download")
def download() -> FileResponse:
    path = _LAST.get("excel_path")
    if not path:
        return JSONResponse({"error": "먼저 변환을 실행하세요."}, status_code=404)  # type: ignore[return-value]
    fname = str(path).replace("\\", "/").split("/")[-1]
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=fname,
    )


app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")
