from typing import Any

from redis.asyncio import Redis

from app.config import get_settings

# Any, because the type hints of redis-py allow bytes everywhere, and we decode all answers.
redis: Any = Redis.from_url(
    get_settings().redis_url, socket_timeout=2, socket_connect_timeout=1, decode_responses=True
)
