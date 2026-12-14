"""QQ 音乐分享短链解析: 把 `c*.y.qq.com` 的分享码换成专辑/歌曲标识."""

import re
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

from fastapi import HTTPException
from niquests import AsyncSession
from niquests.exceptions import RequestException, Timeout

QQ_HOST_PATTERN = re.compile(r"^(?:[ci]\d*\.)?y\.qq\.com$")
"""允许的 QQ 音乐域名: `y.qq.com`、`c[0-9]*.y.qq.com`、`i[0-9]*.y.qq.com`."""

REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})
"""按 3xx 处理的状态码; 跳转由本模块逐跳校验, 不让 HTTP 客户端自动跟随."""

MAX_REDIRECTS = 4
"""分享短链最多跳几跳 (实测 pc 分享是两跳)."""

MAX_TOTAL_SECONDS = 20.0
"""整次解析的时间预算; 超过即放弃, 免得顶穿调用方的请求超时."""

SHARE_TIMEOUT: tuple[float, float] = (5.0, 8.0)
"""建连与读取的超时秒数."""

SHARE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.0 Mobile/15E148 Safari/604.1"
)

_ALBUM_PATH_PATTERN = re.compile(r"/(?:albumDetail|album)/([0-9A-Za-z]+)")
_SONG_PATH_PATTERN = re.compile(r"/songDetail/([0-9A-Za-z]+)")
_ALBUM_QUERY_KEY = ("albummid", "albumid")
_SONG_QUERY_KEY = ("songmid", "songid")


@dataclass(frozen=True)
class ShareTarget:
    """分享链接最终指向的目标.

    Attributes:
        url: 跳转结束后的地址.
        kind: `album` / `song` / `unknown`.
        album_id: 专辑数字 ID (纯数字), 没有则为空串.
        album_mid: 专辑 MID, 没有则为空串.
        song_id: 歌曲数字 ID, 没有则为空串.
        song_mid: 歌曲 MID, 没有则为空串.
    """

    url: str
    kind: str
    album_id: str = ""
    album_mid: str = ""
    song_id: str = ""
    song_mid: str = ""

    def as_payload(self) -> dict[str, str]:
        """转换为稳定的 JSON 载荷 (值统一为字符串)."""
        return {
            "url": self.url,
            "type": self.kind,
            "album_id": self.album_id,
            "album_mid": self.album_mid,
            "song_id": self.song_id,
            "song_mid": self.song_mid,
        }


def validate_share_url(raw_url: str) -> str:
    """校验分享链接只指向 QQ 音乐域名.

    Args:
        raw_url: 调用方给出的地址, 通常来自 `?url=` 查询参数.

    Returns:
        规范化后的 https 地址 (去掉片段标识).

    Raises:
        HTTPException: 地址缺失或非法抛 400, 域名不在白名单抛 403.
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
        raise HTTPException(status_code=400, detail="只支持 https 链接")
    if hostname is None or QQ_HOST_PATTERN.match(hostname) is None:
        raise HTTPException(status_code=403, detail="只允许 QQ 音乐域名")

    return parsed._replace(fragment="").geturl()


def parse_share_target(url: str) -> ShareTarget:
    """从跳转后的地址里认出专辑/歌曲标识.

    只认 QQ 音乐网页的两种写法: 路径里的 `albumDetail/<id>` / `songDetail/<mid>`
    (以及老版的 `/n/yqq/album/<mid>.html`), 或查询串里的 `albummid=` / `albumId=` /
    `songmid=` / `songid=`. 纯数字的值按数字 ID 处理, 其余按 MID 处理.

    Args:
        url: 跳转结束后的地址.

    Returns:
        目标描述; 认不出时 `kind` 为 `unknown`.
    """
    parsed = urlparse(url)
    query = {key.lower(): value for key, value in _query_items(parsed.query)}

    album = _ALBUM_PATH_PATTERN.search(parsed.path)
    if album is not None:
        return _with_album(url, album.group(1))

    song = _SONG_PATH_PATTERN.search(parsed.path)
    if song is not None:
        return ShareTarget(url=url, kind="song", **_split_id(song.group(1), song=True))

    for key in _ALBUM_QUERY_KEY:
        value = query.get(key, "").strip()
        if value:
            return _with_album(url, value)

    for key in _SONG_QUERY_KEY:
        value = query.get(key, "").strip()
        if value:
            return ShareTarget(url=url, kind="song", **_split_id(value, song=True))

    return ShareTarget(url=url, kind="unknown")


async def follow_share_url(raw_url: str) -> str:
    """逐跳跟随分享链接的 3xx 跳转, 返回最终地址.

    每一跳都校验域名, 且不交给 HTTP 客户端自动跟随, 避免白名单被跳转绕开.

    Args:
        raw_url: 调用方给出的分享链接.

    Returns:
        跳转结束后的地址.

    Raises:
        HTTPException: 域名被换掉抛 403, 跳转过多或缺少目标抛 422, 上游异常抛 502/504.
    """
    url = validate_share_url(raw_url)
    deadline = time.monotonic() + MAX_TOTAL_SECONDS
    session = AsyncSession()
    try:
        for _ in range(MAX_REDIRECTS + 1):
            if time.monotonic() > deadline:
                raise HTTPException(status_code=504, detail="分享链接解析超时")
            try:
                response = await session.request(
                    "GET",
                    url,
                    timeout=SHARE_TIMEOUT,
                    allow_redirects=False,
                    headers={"Accept": "text/html", "User-Agent": SHARE_USER_AGENT},
                )
                # niquests 把 status_code 标注为 int | None, 响应未就绪时按 0 处理
                status_code = response.status_code or 0
                location = response.headers.get("Location", "")
                resolved = str(response.url or url)
            except Timeout as exc:
                raise HTTPException(status_code=504, detail="分享链接响应超时") from exc
            except RequestException as exc:
                raise HTTPException(status_code=502, detail="分享链接请求失败") from exc

            if status_code not in REDIRECT_STATUS:
                if status_code >= 400:
                    raise HTTPException(status_code=502, detail="分享链接返回异常状态")
                return url

            if not location:
                raise HTTPException(status_code=422, detail="分享链接跳转缺少目标地址")
            url = urljoin(resolved, location)
            hostname = urlparse(url).hostname
            if hostname is None or QQ_HOST_PATTERN.match(hostname) is None:
                raise HTTPException(status_code=403, detail="分享链接跳转到了非 QQ 音乐域名")

        raise HTTPException(status_code=422, detail="分享链接跳转次数过多")
    finally:
        await _close(session)


async def resolve_share_link(raw_url: str) -> ShareTarget:
    """解析分享链接并返回目标标识.

    Args:
        raw_url: 调用方给出的分享链接.

    Returns:
        目标描述 (含跳转结束后的地址).

    Raises:
        HTTPException: 见 `validate_share_url` 与 `follow_share_url`.
    """
    return parse_share_target(await follow_share_url(raw_url))


def _with_album(url: str, value: str) -> ShareTarget:
    """按「纯数字即数字 ID」的约定拼出专辑目标."""
    return ShareTarget(url=url, kind="album", **_split_id(value, song=False))


def _split_id(value: str, *, song: bool) -> dict[str, str]:
    """把标识值拆到 `album_id`/`album_mid` 或 `song_id`/`song_mid` 上."""
    prefix = "song" if song else "album"
    if value.isdecimal():
        return {f"{prefix}_id": value, f"{prefix}_mid": ""}
    return {f"{prefix}_id": "", f"{prefix}_mid": value}


def _query_items(query: str) -> list[tuple[str, str]]:
    """把查询串拆成键值对 (不依赖 `parse_qsl` 的 Strict 校验)."""
    items: list[tuple[str, str]] = []
    for part in query.split("&"):
        if not part:
            continue
        key, _, value = part.partition("=")
        items.append((key, value))
    return items


async def _close(session: AsyncSession) -> None:
    """释放会话 (niquests 的 close 可能是同步或异步实现)."""
    closer = getattr(session, "close", None)
    if closer is None:
        return
    result = closer()
    if hasattr(result, "__await__"):
        await result
