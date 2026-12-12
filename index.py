"""Vercel Serverless 入口: 将 Web API 暴露为 ASGI 应用."""

import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI

if TYPE_CHECKING:
    from web.src.core.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _configure_serverless_runtime() -> None:
    """在 Vercel 上把可写状态与安全默认值切换到 Serverless 友好的配置."""
    if not os.environ.get("VERCEL"):
        return
    runtime_dir = Path(os.environ.get("QQMUSIC_RUNTIME_DIR", "/tmp/qqmusic"))
    runtime_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("QQMUSIC_CREDENTIAL_STORE_PATH", str(runtime_dir / "credentials.sqlite3"))
    # client.device_path 的字段名含下划线, 逐级环境变量无法表达, 只能整组传入
    os.environ.setdefault("QQMUSIC_CLIENT", json.dumps({"device_path": str(runtime_dir / "device.json")}))
    # 代理链下应用层限流按共享 IP 计数且实例彼此独立, 交给 Vercel 平台处理
    os.environ.setdefault("QQMUSIC_SECURITY_ENABLED", "false")


def _apply_vercel_cors_defaults(settings: "Settings") -> None:
    """在 Vercel 上默认放开跨域, 供浏览器端工具直连; 自建部署不受影响.

    `cors_enabled` / `cors_allow_origins` 的字段名含下划线, 环境变量表达不出来, 所以这里
    直接落到配置对象上, 不绕环境变量. 只在这份配置还是「完全没配过 CORS」的默认值时兜底,
    调用方自己配过的来源不会被覆盖; 通配符来源必须同时关掉跨域凭据, 否则启动时
    `_configure_cors` 会直接抛错.
    """
    if not os.environ.get("VERCEL"):
        return
    if settings.security.cors_enabled or settings.security.cors_allow_origins:
        return
    settings.security.cors_enabled = True
    settings.security.cors_allow_origins = ["*"]
    settings.security.cors_allow_credentials = False


def _create_app() -> FastAPI:
    """注入 Serverless 默认环境变量后构建应用."""
    # Web 配置在导入期实例化, 因此环境变量必须先于导入注入
    _configure_serverless_runtime()
    from web.src.app import create_app
    from web.src.core.config import settings

    _apply_vercel_cors_defaults(settings)
    return create_app()


app = _create_app()
