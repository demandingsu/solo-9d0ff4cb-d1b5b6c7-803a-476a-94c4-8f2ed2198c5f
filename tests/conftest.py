import sys
from pathlib import Path

import pytest

# 确保从仓库根目录导入 app（无论 pytest 从哪里启动）
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config, database  # noqa: E402


@pytest.fixture
def client(tmp_path):
    """每个测试一个全新的临时 SQLite 库，并开启 admin 重置接口。"""
    config.SEED_DEMO = False
    config.ENABLE_ADMIN = True
    database.configure_db(tmp_path / "pytest-netlabel.db")
    database.init_db()

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c
