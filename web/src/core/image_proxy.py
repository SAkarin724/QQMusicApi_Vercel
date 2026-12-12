"""封面图转发: 代浏览器读取不开放 CORS 的图床."""

from urllib.parse import urlparse

from fastapi import HTTPException
from niquests import AsyncSession
from niquests.exceptions import RequestException, Timeout

ALLOWED_IMAGE_HOSTS: frozenset[str] = frozenset({"y.gtimg.cn", "imgcache.gtimg.cn"})
"""允许代取的图床域名. 腾讯的封面 CDN 只服务于页面展示, 从不返回 CORS 头."""

MAX_IMAGE_BYTES: int = 8 * 1024 * 1024
"""单张图片的体积上限, 超过即拒, 避免这条公开路由被当成大流量出口."""

IMAGE_TIMEOUT: tuple[float, float] = (5.0, 10.0)
"""建连与读取的超时秒数."""

IMAGE_USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def resolve_image_url(raw_url: str) -> str:
    """校验调用方给出的图片地址并归一化.

    只接受 https 且主机在白名单内的地址; `fetch_image` 不跟随重定向, 所以白名单
    无法被 3xx 绕开.

    Args:
        raw_url: 调用方给出的原始地址, 通常来自 `?url=` 查询参数.

    Returns:
        通过校验的 https 地址, 已去掉片段标识.

    Raises:
        HTTPException: 地址缺失或非法时抛 400, 主机不在白名单时抛 403.
    """
    text = raw_url.strip()
    if not text:
        raise HTTPException(status_code=400, detail="缺少 url 参数")

    try:
        parsed = urlparse(text)
        hostname = parsed.hostname
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="url 参数不是合法地址") from exc

    if parsed.scheme != "https":
        raise HTTPException(status_code=400, detail="只支持 https 图片地址")
    if hostname is None or hostname not in ALLOWED_IMAGE_HOSTS:
        raise HTTPException(status_code=403, detail="不允许代理该图床")

    return parsed._replace(fragment="").geturl()


async def fetch_image(url: str) -> tuple[bytes, str]:
    """抓取白名单图床的图片字节.

    Args:
        url: 已由 `resolve_image_url` 校验过的地址.

    Returns:
        图片字节与可直接回传的 Content-Type.

    Raises:
        HTTPException: 上游超时抛 504, 上游请求失败或返回的不是图片抛 502, 体积超限抛 413.
    """
    status_code = 0
    content_type = ""
    oversized = False
    body: bytes = b""

    session = AsyncSession()
    try:
        try:
            response = await session.request(
                "GET",
                url,
                timeout=IMAGE_TIMEOUT,
                allow_redirects=False,
                headers={"Accept": "image/*", "User-Agent": IMAGE_USER_AGENT},
            )
            status_code = response.status_code
            content_type = response.headers.get("Content-Type", "")
            declared = response.headers.get("Content-Length", "")
            oversized = declared.isdecimal() and int(declared) > MAX_IMAGE_BYTES
            # 状态或类型不对、声明体积已经超限时就不读正文了, 省下一次无谓的下载
            if status_code == 200 and content_type.startswith("image/") and not oversized:
                if response.lazy:
                    await session.gather(response)
                body = response.content or b""
        except Timeout as exc:
            raise HTTPException(status_code=504, detail="图片源响应超时") from exc
        except RequestException as exc:
            raise HTTPException(status_code=502, detail="图片源请求失败") from exc
    finally:
        await session.close()

    if status_code != 200:
        raise HTTPException(status_code=502, detail="图片源返回异常状态")
    if not content_type.startswith("image/"):
        raise HTTPException(status_code=502, detail="图片源返回的不是图片")
    if oversized or len(body) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="图片体积超过上限")

    return body, content_type
