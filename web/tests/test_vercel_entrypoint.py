"""Vercel 入口测试."""

import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

CHECK_SCRIPT = """
import json

import index
from web.src.core.config import settings

print(
    json.dumps(
        {
            "app_type": type(index.app).__name__,
            "routes": [route.path for route in index.app.routes],
            "security_enabled": settings.security.enabled,
            "cors_enabled": settings.security.cors_enabled,
            "cors_allow_origins": settings.security.cors_allow_origins,
            "cors_allow_credentials": settings.security.cors_allow_credentials,
            "store_path": settings.credential.store.path,
            "device_path": settings.client.device_path,
        }
    )
)
"""


def test_vercel_entrypoint_uses_writable_runtime_dir(tmp_path: Path) -> None:
    """测试 Vercel 入口暴露 ASGI 应用并把状态文件指向可写运行时目录."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("QQMUSIC_")}
    env["VERCEL"] = "1"
    env["QQMUSIC_RUNTIME_DIR"] = str(tmp_path)

    completed = subprocess.run(
        [sys.executable, "-c", CHECK_SCRIPT],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["app_type"] == "FastAPI"
    assert "/" in payload["routes"]
    assert "/openapi.json" in payload["routes"]
    assert "/img" in payload["routes"]
    assert "/share" in payload["routes"]
    assert payload["security_enabled"] is False
    assert payload["cors_enabled"] is True
    assert payload["cors_allow_origins"] == ["*"]
    assert payload["cors_allow_credentials"] is False
    assert Path(payload["store_path"]) == tmp_path / "credentials.sqlite3"
    assert Path(payload["device_path"]) == tmp_path / "device.json"
    assert tmp_path.is_dir()
