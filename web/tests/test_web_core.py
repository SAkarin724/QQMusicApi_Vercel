"""Web 核心组件单元测试."""

import asyncio

import pytest
from fastapi import HTTPException

from web.src.core.cache import MemoryBackend, cached_response, parse_failure_status
from web.src.core.credential_pool import _credential_refresh_lock, _credential_refresh_locks
from web.src.core.image_proxy import resolve_image_url
from web.src.core.security import AccessPolicy, InMemoryConcurrencyLimiter, InMemoryRateLimiter
from web.src.core.share_link import parse_share_target, validate_share_url

# Credential refresh lock


@pytest.mark.asyncio
async def test_credential_refresh_lock_does_not_retain_unused_accounts() -> None:
    """测试凭证刷新锁在无人使用后移除账号条目."""
    musicid = 123456
    async with _credential_refresh_lock(musicid):
        assert musicid in _credential_refresh_locks
    assert musicid not in _credential_refresh_locks


# MemoryBackend


@pytest.mark.asyncio
async def test_memory_backend_returns_none_after_ttl_expires() -> None:
    """测试内存缓存 TTL 过期后返回 None."""
    cache = MemoryBackend(_max_size=10)
    await cache.set("k", "v", ttl=1)
    assert await cache.get("k") == b'"v"'
    await asyncio.sleep(1.1)
    assert await cache.get("k") is None


@pytest.mark.asyncio
async def test_memory_backend_evicts_oldest_when_full() -> None:
    """测试内存缓存满时驱逐最旧条目."""
    cache = MemoryBackend(_max_size=2)
    await cache.set("a", 1, ttl=60)
    await cache.set("b", 2, ttl=60)
    await cache.set("c", 3, ttl=60)
    assert await cache.get("a") is None
    assert await cache.get("b") == b"2"
    assert await cache.get("c") == b"3"


# 缓存序列化与负缓存载荷


@pytest.mark.asyncio
async def test_cached_response_etag_is_stable_between_write_and_hit() -> None:
    """测试首次响应与命中缓存的 ETag 一致 (两处序列化输入必须同源)."""
    cache = MemoryBackend()
    payload = {"b": 2, "a": 1}
    first = cached_response(payload, 60)

    await cache.set("k", payload, 60)
    hit = cached_response(await cache.get("k"), 60)

    assert first.headers["etag"] == hit.headers["etag"]


def test_parse_failure_status_normalizes_backend_payloads() -> None:
    """测试负缓存载荷解析兼容内存后端的字节与 Redis 的已解析对象."""
    assert parse_failure_status(b'{"status": 503}') == 503
    assert parse_failure_status({"status": 502}) == 502
    assert parse_failure_status(b"not-json") is None
    assert parse_failure_status({"status": "503"}) is None
    assert parse_failure_status(None) is None


# InMemoryRateLimiter


def test_rate_limiter_allows_within_capacity() -> None:
    """测试限流器在容量内允许请求."""
    clock_time = 100.0
    limiter = InMemoryRateLimiter(capacity=3, window_seconds=60, clock=lambda: clock_time)
    for _ in range(3):
        assert limiter.check("1.2.3.4").allowed is True
    assert limiter.check("1.2.3.4").allowed is False
    assert limiter.check("1.2.3.4").remaining == 0


def test_rate_limiter_exempt_ip_always_allowed() -> None:
    """测试限流豁免 IP 始终被允许."""
    limiter = InMemoryRateLimiter(capacity=1, window_seconds=60, exempt_ips=["10.0.0.0/8"], clock=lambda: 100.0)
    for _ in range(5):
        result = limiter.check("10.1.2.3")
        assert result.allowed is True
        assert result.remaining == 1


# InMemoryConcurrencyLimiter


@pytest.mark.asyncio
async def test_concurrency_limiter_rejects_over_limit() -> None:
    """测试并发限制器超限后拒绝请求."""
    limiter = InMemoryConcurrencyLimiter(limit=2)
    assert await limiter.acquire() is True
    assert await limiter.acquire() is True
    assert await limiter.acquire() is False
    await limiter.release()
    assert await limiter.acquire() is True


# AccessPolicy


def test_access_policy_allowlist_blocks_unlisted_ip() -> None:
    """测试白名单模式阻止未列出的 IP."""
    policy = AccessPolicy(ip_list_mode="allowlist", ip_allowlist=["192.168.1.0/24"], ip_denylist=[])
    assert policy.allows("192.168.1.100") is True
    assert policy.allows("10.0.0.1") is False


def test_access_policy_denylist_blocks_listed_ip() -> None:
    """测试黑名单模式阻止已列出的 IP."""
    policy = AccessPolicy(ip_list_mode="denylist", ip_allowlist=[], ip_denylist=["10.0.0.1"])
    assert policy.allows("10.0.0.1") is False
    assert policy.allows("192.168.1.1") is True


# image_proxy


def test_image_proxy_keeps_query_and_drops_fragment() -> None:
    """测试封面转发接受白名单地址, 保留查询参数并去掉片段标识."""
    url = resolve_image_url("https://y.gtimg.cn/music/photo_new/T002R1500x1500M000004PS4Jr0xVExY.jpg?v=1#cover")

    assert url == "https://y.gtimg.cn/music/photo_new/T002R1500x1500M000004PS4Jr0xVExY.jpg?v=1"


@pytest.mark.parametrize(
    ("raw_url", "expected_status"),
    [
        ("", 400),
        ("   ", 400),
        ("http://y.gtimg.cn/a.jpg", 400),
        ("https://[::1/a.jpg", 400),
        ("https://evil.example.com/a.jpg", 403),
        ("https://localhost/a.jpg", 403),
        ("https://169.254.169.254/latest/meta-data/", 403),
        ("https://y.gtimg.cn.evil.example.com/a.jpg", 403),
    ],
)
def test_image_proxy_rejects_unsupported_urls(raw_url: str, expected_status: int) -> None:
    """测试封面转发拒绝空地址, 非 https 与白名单外主机."""
    with pytest.raises(HTTPException) as exc_info:
        resolve_image_url(raw_url)

    assert exc_info.value.status_code == expected_status


# share_link


@pytest.mark.parametrize(
    "raw_url",
    [
        "https://y.qq.com/n/ryqq_v2/albumDetail/74672140",
        "https://c6.y.qq.com/base/fcgi-bin/u?__=M32Gfbg0RL0a",
        "https://c.y.qq.com/base/fcgi-bin/u?__=M32Gfbg0RL0a",
        "https://i2.y.qq.com/n3/other/pages/details/album.html?albumId=1#frag",
    ],
)
def test_share_link_accepts_qq_music_hosts(raw_url: str) -> None:
    """测试分享解析接受 QQ 音乐各子域并去掉片段标识."""
    assert "#" not in validate_share_url(raw_url)


@pytest.mark.parametrize(
    ("raw_url", "expected_status"),
    [
        ("", 400),
        ("   ", 400),
        ("http://c6.y.qq.com/base/fcgi-bin/u?__=x", 400),
        ("https://evil.example.com/base/fcgi-bin/u?__=x", 403),
        ("https://y.qq.com.evil.example.com/albumDetail/74672140", 403),
        ("https://localhost/albumDetail/74672140", 403),
    ],
)
def test_share_link_rejects_unsupported_urls(raw_url: str, expected_status: int) -> None:
    """测试分享解析拒绝空地址, 非 https 与非 QQ 音乐域名."""
    with pytest.raises(HTTPException) as exc_info:
        validate_share_url(raw_url)

    assert exc_info.value.status_code == expected_status


@pytest.mark.parametrize(
    ("url", "kind", "field", "expected"),
    [
        ("https://y.qq.com/n/ryqq_v2/albumDetail/74672140", "album", "album_id", "74672140"),
        ("https://y.qq.com/n/ryqq_v2/albumDetail/004PS4Jr0xVExY", "album", "album_mid", "004PS4Jr0xVExY"),
        ("https://y.qq.com/n/yqq/album/004PS4Jr0xVExY.html", "album", "album_mid", "004PS4Jr0xVExY"),
        (
            "https://i2.y.qq.com/n3/other/pages/details/album.html?albumId=74672140",
            "album",
            "album_id",
            "74672140",
        ),
        (
            "https://i.y.qq.com/n2/m/share/details/album.html?albummid=004PS4Jr0xVExY&ADTAG=pc_v17",
            "album",
            "album_mid",
            "004PS4Jr0xVExY",
        ),
        ("https://y.qq.com/n/ryqq_v2/songDetail/0024CcEr36Lfca", "song", "song_mid", "0024CcEr36Lfca"),
        (
            "https://i.y.qq.com/n2/m/share/details/song.html?songid=605003856",
            "song",
            "song_id",
            "605003856",
        ),
    ],
)
def test_share_target_recognizes_album_and_song(url: str, kind: str, field: str, expected: str) -> None:
    """测试跳转地址能认出专辑/歌曲的数字 ID 与 MID."""
    target = parse_share_target(url)

    assert target.kind == kind
    assert getattr(target, field) == expected
    assert target.as_payload()[field] == expected


def test_share_target_falls_back_to_unknown() -> None:
    """测试认不出目标的跳转地址标记为 unknown 且标识留空."""
    target = parse_share_target("https://y.qq.com/n/ryqq_v2/singer/abc123")

    assert target.kind == "unknown"
    assert (target.album_id, target.album_mid, target.song_id, target.song_mid) == ("", "", "", "")
