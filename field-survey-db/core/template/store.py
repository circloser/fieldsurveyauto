"""템플릿 저장소 — 사용자가 만든 추출 템플릿을 JSON으로 영속화."""
from __future__ import annotations

import json
from pathlib import Path


class TemplateStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._data: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self._data = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def save(self, name: str, boxes: list[dict], origin: str = "") -> None:
        import time
        # saved_at: 같은 양식의 템플릿이 여러 개일 때 일괄 처리가 '가장 최근 저장본'을 고르는 기준
        # origin="auto": 조사표를 올려 자동으로 만든 디지털 입력용 — 일괄 처리에서는 사람이 다듬은 템플릿보다 뒤로
        self._data[name] = {"name": name, "boxes": boxes, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        if origin:
            self._data[name]["origin"] = origin
        self._save()

    def get(self, name: str) -> dict | None:
        return self._data.get(name)

    def list_names(self) -> list[str]:
        return list(self._data.keys())

    def delete(self, name: str) -> None:
        self._data.pop(name, None)
        self._save()
