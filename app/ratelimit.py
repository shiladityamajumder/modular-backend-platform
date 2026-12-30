"""Rate limits, counted in Redis so that all processes share them."""

import structlog
from redis.exceptions import RedisError

from app.config import get_settings
from app.errors import Problem
from app.redis_client import redis

logger = structlog.get_logger(__name__)


async def limit(name: str, who: object, times: int, seconds: int = 60) -> None:
    """Allow `times` calls in each period of `seconds`, and refuse the rest."""
    if not get_settings().rate_limits:
        return
    key = f"limit:{name}:{who}"
    try:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.set(key, 0, ex=seconds, nx=True)
            pipe.incr(key)
            pipe.ttl(key)
            _, count, ttl = await pipe.execute()
    except RedisError:
        # Serving everyone without limits is better than serving nobody.
        logger.warning("rate_limit_skipped", exc_info=True)
        return
    if count > times:
        wait = str(max(ttl, 1))
        raise Problem(429, "rate_limited", "Too many requests. Try later.", **{"Retry-After": wait})
