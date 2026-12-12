# 部署到 Vercel

本仓库在 `L-1124/QQMusicApi` 的基础上增加了 Serverless 部署支持：FastAPI Web 端口以单个 Vercel Function 运行，并带有与上游仓库自动同步的工作流。本文只描述 Vercel 相关的行为与限制。

## 部署前提

* 已 Fork 本仓库，并拥有 Vercel 账号。
* 不需要填写 Build Command 或 Output Directory。
* 运行版本由根目录 `.python-version` 固定为 Python 3.12。

Serverless 相关文件:

| 文件 | 作用 |
| --- | --- |
| `index.py` | Vercel 入口，暴露名为 `app` 的 FastAPI 实例。 |
| `requirements.txt` | 由 `uv.lock` 导出的运行时依赖，Vercel 只安装这一份。 |
| `vercel.json` | Function 时长与打包排除规则。 |
| `.vercelignore` | 上传范围，并排除 `pyproject.toml` / `uv.lock`。 |
| `.github/workflows/sync-upstream.yml` | 上游同步工作流。 |

## 部署步骤

### Dashboard 导入

1. 在 Vercel 选择 **Add New → Project**，导入本 fork。
2. **Framework Preset** 应为 **FastAPI**。若显示为 Other，请手动选择 FastAPI，否则请求不会被路由到 `index.py`。
3. **Root Directory** 保持仓库根目录，Build Command 与 Output Directory 均留空。
4. 按需添加环境变量（见下文「环境变量」），然后 Deploy。

### CLI 部署

```bash
npx vercel@latest link
npx vercel@latest --prod
```

### 部署后验证

```bash
curl https://<your-domain>/
curl https://<your-domain>/openapi.json
```

`/` 返回 `{"code":0,"msg":"ok",...}` 即表示 Function 已启动。交互式文档位于 `/docs`、`/swagger`、`/redoc`。

## 认证方式

Vercel 上不启用 `web/accounts.toml` 中的“全局默认账号”。原因是项目目录只读、没有持久盘，SQLite 凭证池与账号文件无法跨冷启动、跨实例可靠存在。

因此需要登录的接口请使用**调用方自己的凭证**：先用登录接口拿到 `Credential`，再把其中的字段作为 Cookie 传给业务接口。所有登录步骤都是独立的 HTTP 请求，没有服务端会话，适合 Serverless。

### 扫码登录

```bash
# 1. 获取二维码（qq 或 wx）
curl "https://<your-domain>/login/qrcode/qq"

# 2. 用返回的 identifier 轮询，直到 data.done 为 true
curl "https://<your-domain>/login/qrcode/qq/status?identifier=<identifier>"

# 3. 取出 data.credential 中的 musicid / musickey 等字段作为 Cookie
curl -H "Cookie: musicid=<musicid>; musickey=<musickey>" \
  "https://<your-domain>/user/get_vip_info"
```

二维码图片由第 1 步返回的 `data.img`（Data URL）提供，轮询间隔与超时由调用方控制。

### 手机验证码登录

```bash
curl -X POST "https://<your-domain>/login/phone/authcode?phone=13000000000&country_code=86"
curl -X POST "https://<your-domain>/login/phone/authorize?phone=13000000000&auth_code=<auth_code>"
```

### 检查与刷新

```bash
curl -H "Cookie: musicid=<musicid>; musickey=<musickey>" \
  "https://<your-domain>/login/check_expired"
curl -H "Cookie: musicid=<musicid>; musickey=<musickey>" \
  "https://<your-domain>/login/refresh_credential"
```

刷新结果只在响应中返回，调用方需要用新的 `credential` 替换 Cookie；服务端不会保存调用方凭证。

### 关于 QQ 音乐 APP 扫码

`MOBILE` 类型（QQ 音乐 APP 扫码）依赖 MQTT 长连接，Web 端口未暴露该类型，Serverless 环境也不适合维持长连接，本部署不支持。

## 环境变量

配置优先级为 **环境变量 > `.env` > `web/config.toml` > 默认值**。Vercel 上无法编辑 `web/config.toml`，请使用环境变量（前缀 `QQMUSIC_`）。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `QQMUSIC_RUNTIME_DIR` | `/tmp/qqmusic` | 可写运行时目录，SQLite 与设备文件放在这里。 |
| `QQMUSIC_CREDENTIAL_STORE_PATH` | `<runtime_dir>/credentials.sqlite3` | 凭证状态库路径。 |
| `QQMUSIC_CLIENT` | `{"device_path": "<runtime_dir>/device.json"}` | 设备配置，JSON 形式。 |
| `QQMUSIC_SECURITY_ENABLED` | `false` | 在 Vercel 默认关闭应用层访问控制与限流。 |
| `QQMUSIC_LOGGING_LEVEL` | `INFO` | 日志级别。 |
| `QQMUSIC_CACHE_TTL` | `60` | 默认缓存秒数。 |
| `QQMUSIC_CACHE_BACKEND` | `memory` | 可选 `redis`；需自行把 `redis` 加入依赖后重新生成 `requirements.txt`。 |

`index.py` 仅在检测到 Vercel 平台的 `VERCEL` 环境变量时写入上述默认值，且使用 `setdefault`，Dashboard 中的设置始终优先。

### CORS 默认值（不依赖环境变量）

`index.py` 在 Vercel 上还会**默认开启跨域**（`cors_enabled = true`、`cors_allow_origins = ["*"]`、`cors_allow_credentials = false`），供浏览器端工具（如 `EXEC_WIKI-BGM` 的专辑导入）直接调用。这两个字段名含下划线，环境变量表达不了，所以这组默认值由入口直接写入配置对象：

* 不需要（也不会）配置 `QQMUSIC_SECURITY`；入口不注入任何与环境变量同名的组覆盖。
* 只在「完全没有配置 CORS」时套用：你自己设了 `cors_enabled` / `cors_allow_origins`（例如用下文的 `QQMUSIC_SECURITY` JSON），入口不会覆盖。
* 因为不经过环境变量，Vercel 上没法用配置把 CORS 关掉或换成白名单；要改就改入口代码，或改用非 Vercel 部署。

### 环境变量命名限制

Web 配置来自 pydantic-settings，嵌套字段用 `_` 拼接为变量名（例如 `QQMUSIC_CREDENTIAL_STORE_PATH` 对应 `credential.store.path`）。但字段名本身含下划线时（如 `device_path`、`cors_enabled`），逐级变量名无法被正确拆分，需要改用 **JSON 整组覆盖** 对应的一级配置组。

一组的 JSON 与同级扁平变量同时存在时，扁平变量优先。例如 `QQMUSIC_SECURITY_ENABLED` 会覆盖 `QQMUSIC_SECURITY` JSON 中的 `enabled`。

### CORS 示例

```bash
QQMUSIC_SECURITY={"cors_enabled":true,"cors_allow_origins":["https://example.com"]}
```

该写法只覆盖 `security` 组内的字段，其余项保留默认值。若还需要开启应用层访问控制/限流，请另行设置 `QQMUSIC_SECURITY_ENABLED=true`。

其他含下划线的字段（如 `cache.coalesce_enabled`、`security.rate_limit_*`）同理，使用所属一级组的 JSON 覆盖。

### 关于安全开关

Vercel 上应用层限流与 IP 名单默认关闭：所有请求经由 Vercel 代理进入，实例内看到的来源 IP 并非真实客户端，按 IP 计数会误伤全局；而 `workers > 1` 或实例水平扩展后进程内计数本身也失效。请在 Vercel 平台侧使用 WAF/防火墙规则。确需在应用内启用时，请用 JSON 同时配置真实 IP 头与可信代理，例如 `QQMUSIC_SECURITY={"client_ip_header":"x-forwarded-for","trusted_proxy_ips":["10.0.0.0/8"]}`，并确认转发头不可被客户端伪造。

## 运行边界

* **写入**: 项目目录只读，只有 `/tmp` 可写。凭证库、设备文件、设备缓存都放在 `/tmp/qqmusic`，随实例销毁而丢失。
* **设备指纹**: 新实例冷启动会重新生成设备身份，同一实例内保持稳定。
* **缓存与请求合并**: 内存缓存按实例生效，多个实例之间不共享。需要跨实例缓存时启用 Redis 后端并安装 `redis` 依赖。
* **超时**: `vercel.json` 将 Function `maxDuration` 设为 60 秒，可按套餐上限调整。上游响应很慢时可能返回 504。
* **响应体**: 受 Vercel Function 响应体上限约束，超大响应请使用分页参数。
* **不支持**: 全局默认账号、QQ 音乐 APP 扫码、WebSocket/MQTT 长连接。

## 依赖维护

`requirements.txt` 由锁文件导出，请勿手工编辑:

```bash
uv export --frozen --no-default-groups --group web \
  --no-hashes --no-emit-project --output-file requirements.txt
```

`.vercelignore` 排除了 `pyproject.toml` 与 `uv.lock`，目的是让 Vercel 只按 `requirements.txt` 安装运行时依赖；否则会按默认依赖组安装文档、测试与检查工具，并且拿不到 `fastapi`。

## 上游同步

`.github/workflows/sync-upstream.yml` 每天 03:00 UTC 运行，也可在 Actions 页面手动触发（Run workflow）。流程为：

1. 拉取 `https://github.com/L-1124/QQMusicApi.git` 的 `main`。
2. 合并到本 fork 的 `main`。
3. 用最新的 `uv.lock` 重新导出 `requirements.txt`。
4. 推送 `main`，Vercel 的 Git 集成随之自动重新部署。

首次使用前需要完成两件事:

* Fork 仓库的 **Scheduled workflows 默认被 GitHub 禁用**，请在 Actions 页面启用该工作流。
* 在 **Settings → Actions → General → Workflow permissions** 中允许 **Read and write permissions**。

若上游改动与本地改动冲突，工作流会失败并在运行摘要中列出冲突文件，推送不会发生。解决冲突并提交后，重新手动触发即可恢复自动同步。

本 fork 的 Vercel 相关文件均为新增文件，正常的上游更新不会与它们冲突。若上游调整了依赖声明结构（例如拆分 `web` 依赖组），需要同步修改上面的导出命令与工作流。

## 常见问题

### 部署后所有路径返回 404

Framework Preset 未被识别为 FastAPI。请在项目设置中手动选择 FastAPI 并重新部署；同时确认根目录存在 `index.py`、`requirements.txt` 中包含 `fastapi`。

### 冷启动报只读文件系统错误

`VERCEL` 环境变量缺失或运行时目录不可写。运行时目录默认 `/tmp/qqmusic`，可用 `QQMUSIC_RUNTIME_DIR` 调整；凭证库与设备文件由入口自动放到该目录下。

### 调用业务接口返回认证错误

该接口需要登录。按「认证方式」获取 `Credential`，并同时提供 `musicid` 与 `musickey` 两个 Cookie。

### 与本机 `web/run.py` 的关系

`index.py` 只在 Vercel 环境下改写默认配置；本地 `uv run --no-sync web/run.py` 与 Docker 部署行为不变。Vercel CLI 的本地预览会设置 `VERCEL` 环境变量，因此同样使用 `/tmp` 运行时目录。
