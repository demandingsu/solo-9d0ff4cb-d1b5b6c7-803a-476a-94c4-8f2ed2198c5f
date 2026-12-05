"""运行配置：全部可由环境变量覆盖，Docker Compose 已给出演示默认值。"""

from __future__ import annotations

import os
from pathlib import Path


def _truthy(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# SQLite 数据库文件路径。容器内默认 /app/data/netlabel.db（由 Compose 挂卷）。
DB_PATH = Path(os.getenv("NETLABEL_DB", str(Path.cwd() / "data" / "netlabel.db")))

# 启动且库为空时写入一套演示空称记录与现用签。
SEED_DEMO = _truthy("NETLABEL_SEED_DEMO", False)

# 启用 /api/admin/reset 等运维演示接口（仅演示/自测环境开启）。
ENABLE_ADMIN = _truthy("NETLABEL_ENABLE_ADMIN", False)

APP_NAME = "分装台净重标签 API"
APP_VERSION = "1.0.0"
