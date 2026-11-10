"""pytest 공통 설정 — 프로젝트 루트를 import 경로에 추가."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FIXTURE = ROOT / "tests" / "fixtures" / "sample.hwpx"


@pytest.fixture(autouse=True)
def _no_real_backup_dir(tmp_path_factory, monkeypatch):
    """시험이 실제 '문서\\AutoData 백업'에 쓰지 않게 — 백업 폴더 기본값을 임시 폴더로(시험마다 따로)."""
    from core import web_storage
    d = tmp_path_factory.mktemp("backup_home") / "AutoData 백업"
    monkeypatch.setattr(web_storage, "default_backup_dir", lambda: d)


@pytest.fixture(scope="session")
def sample_hwpx() -> Path:
    if not FIXTURE.exists():
        pytest.skip(
            f"샘플 파일이 없습니다: {FIXTURE}\n"
            "조사표 hwpx 하나를 이 경로에 sample.hwpx 로 복사하면 테스트가 실행됩니다."
        )
    return FIXTURE
