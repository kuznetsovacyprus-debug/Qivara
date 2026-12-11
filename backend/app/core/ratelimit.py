"""Fixed-window rate limiter on Redis. Falls open (logs) only if Redis is unreachable in non-production."""
import time

import redis

from app.core.config import get_settings
from app.core.logging import get_logger

log = get_logger(__name__)
_client: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(get_settings().redis_url, socket_timeout=2, socket_connect_timeout=2)
    return _client


def hit(key: str, limit: int, window_seconds: int = 60) -> bool:
    """Returns True if allowed."""
    bucket = int(time.time() // window_seconds)
    k = f"rl:{key}:{bucket}"
    try:
        r = get_redis()
        n = r.incr(k)
        if n == 1:
            r.expire(k, window_seconds + 5)
        return n <= limit
    except redis.RedisError as e:
        if get_settings().env == "production":
            log.error("rate_limiter_unavailable", error=str(e))
            return False
        log.warning("rate_limiter_unavailable", error=str(e))
        return True


def wait_for_slot(key: str, per_minute: int, max_wait_seconds: float = 120) -> None:
    """Blocking limiter used by fetchers: sleeps until a slot in the current minute is available."""
    deadline = time.time() + max_wait_seconds
    while True:
        if hit(f"fetch:{key}", per_minute, 60):
            return
        if time.time() > deadline:
            from app.core.errors import FetchFailed
            raise FetchFailed(f"rate limit wait exceeded for {key}", code="rate_limited")
        time.sleep(min(5.0, 60 - (time.time() % 60) + 0.05))


_ACQUIRE = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if redis.call('ZCARD', KEYS[1]) < tonumber(ARGV[2]) then
  redis.call('ZADD', KEYS[1], ARGV[3], ARGV[4])
  redis.call('EXPIRE', KEYS[1], ARGV[5])
  return 1
end
return 0
"""


class host_slot:  # noqa: N801 - used as a context manager
    """Distributed semaphore: at most `limit` concurrent requests per key across all workers.

    Slots expire after `ttl` seconds so a crashed worker cannot hold one forever."""

    def __init__(self, key: str, limit: int = 1, ttl: int = 120, wait_seconds: float = 90):
        import uuid

        self.key, self.limit, self.ttl, self.wait = f"conc:{key}", max(int(limit), 1), ttl, wait_seconds
        self.token = uuid.uuid4().hex
        self.held = False

    def __enter__(self):
        deadline = time.time() + self.wait
        delay = 0.05
        while True:
            now = time.time()
            try:
                ok = get_redis().eval(_ACQUIRE, 1, self.key, now, self.limit, now + self.ttl, self.token, self.ttl + 5)
            except redis.RedisError as e:
                if get_settings().env == "production":
                    from app.core.errors import FetchFailed
                    raise FetchFailed("concurrency lock unavailable (Redis)", code="lock_unavailable") from e
                log.warning("concurrency_lock_unavailable", error=str(e))
                return self
            if ok:
                self.held = True
                return self
            if now > deadline:
                from app.core.errors import FetchFailed
                raise FetchFailed(f"host busy: {self.limit} concurrent request(s) already running", code="host_busy")
            time.sleep(delay)
            delay = min(delay * 2, 1.0)

    def __exit__(self, *a):
        if self.held:
            try:
                get_redis().zrem(self.key, self.token)
            except redis.RedisError:
                pass
        return False


_RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""


class TaskLock:
    """Non-blocking distributed lock (SET NX EX) so periodic tasks never overlap across workers.

    `acquired` is False when another worker holds it. If Redis is unreachable the lock is NOT granted in
    production (skipping one tick is safe; running twice is what the lock prevents)."""

    def __init__(self, name: str, ttl: int = 300):
        import secrets

        self.key, self.ttl, self.token, self.acquired = f"lock:{name}", ttl, secrets.token_hex(8), False

    def __enter__(self):
        try:
            self.acquired = bool(get_redis().set(self.key, self.token, nx=True, ex=self.ttl))
        except redis.RedisError as e:
            self.acquired = get_settings().env != "production"
            log.warning("task_lock_unavailable", key=self.key, error=str(e), granted=self.acquired)
        return self

    def __exit__(self, *a):
        if self.acquired:
            try:
                get_redis().eval(_RELEASE, 1, self.key, self.token)
            except redis.RedisError:
                pass
