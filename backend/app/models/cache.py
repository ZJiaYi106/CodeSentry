"""Prompt cache — caches stable prompt prefixes in Redis.

Cached blocks:
  - System prompt (agent role definition, rules)
  - Repo summary (static until files change)
  - Tool definitions (static until tools change)

Cache hit/miss is logged for observability.
"""

from __future__ import annotations

import hashlib
import logging
import time

from app.config import account_id, get_settings, model_scope

logger = logging.getLogger("codesentry.cache")

# In-memory fallback when Redis is unavailable
_memory_cache: dict[str, tuple[str, float]] = {}
MAX_CACHE_ENTRIES = 256
MAX_CACHE_VALUE_CHARS = 64_000


def _prune_expired(now: float) -> None:
    for key, (_, deadline) in list(_memory_cache.items()):
        if deadline <= now:
            del _memory_cache[key]


def _namespace(prefix: str) -> str:
    if not account_id.get():
        return f"codesentry:prompt:{prefix}:"
    return f"codesentry:accounts:{account_id.get()}:{model_scope.get()}:{prefix}:"


def _cache_key(prefix: str, content: str) -> str:
    """Generate a deterministic cache key."""
    h = hashlib.sha256(f"{prefix}:{content}".encode()).hexdigest()[:32]
    return _namespace(prefix) + h


async def _get_redis():
    """Return a Redis connection, or None if unavailable.

    Connection timeout is set to 2 seconds so DNS / network failures
    don't add long delays to every cache operation.
    """
    try:
        import redis.asyncio as aioredis

        settings = get_settings()
        return aioredis.from_url(
            settings.redis_dsn,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    except Exception:
        return None


async def get_cached(prefix: str, content: str) -> str | None:
    """Check if `content` is cached under `prefix`.

    Returns the cached value on hit, None on miss.
    """
    settings = get_settings()
    if not settings.prompt_cache_enabled or settings.prompt_cache_ttl_seconds <= 0:
        logger.debug("Prompt cache disabled — skipping lookup for %s", prefix)
        return None

    key = _cache_key(prefix, content)

    # Try Redis first
    redis = await _get_redis()
    if redis is not None:
        try:
            async with redis:
                cached = await redis.get(key)
            _memory_cache.pop(key, None)
            if cached is not None:
                logger.info("CACHE HIT  | prefix=%s key=%s", prefix, key)
                return cached
            else:
                logger.info("CACHE MISS | prefix=%s key=%s", prefix, key)
                return None
        except Exception as exc:
            logger.warning("Redis error during cache lookup: %s", exc)

    # Fallback to in-memory
    if key in _memory_cache:
        value, deadline = _memory_cache[key]
        if deadline > time.time():
            logger.info("CACHE HIT  | prefix=%s key=%s (memory)", prefix, key)
            return value
        del _memory_cache[key]

    logger.info("CACHE MISS | prefix=%s key=%s (memory)", prefix, key)
    return None


async def set_cached(prefix: str, content: str, value: str) -> None:
    """Store `value` under `prefix` keyed by `content`."""
    settings = get_settings()
    if not settings.prompt_cache_enabled or settings.prompt_cache_ttl_seconds <= 0:
        return

    key = _cache_key(prefix, content)

    # Try Redis
    redis = await _get_redis()
    if redis is not None:
        try:
            async with redis:
                await redis.set(key, value, ex=settings.prompt_cache_ttl_seconds)
            _memory_cache.pop(key, None)
            logger.info("CACHE SET  | prefix=%s key=%s ttl=%ds", prefix, key, settings.prompt_cache_ttl_seconds)
            return
        except Exception as exc:
            logger.warning("Redis error during cache set: %s", exc)

    # Fallback to in-memory
    now = time.time()
    _prune_expired(now)
    _memory_cache.pop(key, None)
    if len(value) > MAX_CACHE_VALUE_CHARS:
        return
    # Dictionary insertion order gives oldest-write-first eviction.
    if len(_memory_cache) >= MAX_CACHE_ENTRIES:
        del _memory_cache[next(iter(_memory_cache))]
    _memory_cache[key] = (value, now + settings.prompt_cache_ttl_seconds)
    logger.info("CACHE SET  | prefix=%s key=%s (memory)", prefix, key)


async def invalidate_prefix(prefix: str) -> int:
    """Remove all cache entries under `prefix`. Returns count removed."""
    count = 0
    pattern = _namespace(prefix) + "*"

    # Memory cache
    _prune_expired(time.time())

    to_remove = [k for k in _memory_cache if k.startswith(_namespace(prefix))]
    for k in to_remove:
        del _memory_cache[k]
    count += len(to_remove)

    # Redis
    redis = await _get_redis()
    if redis is not None:
        try:
            async with redis:
                keys = [k async for k in redis.scan_iter(match=pattern)]
                if keys:
                    count += await redis.delete(*keys)
        except Exception as exc:
            logger.warning("Redis error during cache invalidation: %s", exc)

    logger.info("CACHE INVALIDATE | prefix=%s removed=%d", prefix, count)
    return count
