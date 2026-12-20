"""A small key-value interface over Redis, so services (and tests) depend on four methods only."""

from typing import Protocol

from redis.asyncio import Redis


class KeyValue(Protocol):
    """What the services need from a cache."""

    async def get(self, key: str) -> str | None:
        """Return the value or None."""
        ...

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        """Store a value that expires after `ttl_s` seconds."""
        ...

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        """Store only when the key is free; return whether this call stored it."""
        ...

    async def delete(self, key: str) -> None:
        """Remove a key."""
        ...

    async def ping(self) -> bool:
        """Return True when Redis answers."""
        ...


class RedisCache:
    """`KeyValue` backed by redis.asyncio (strings in, strings out)."""

    def __init__(self, redis: Redis) -> None:
        """Wrap a client created with `decode_responses=True`."""
        self._redis = redis

    async def get(self, key: str) -> str | None:
        """Return the value or None."""
        value = await self._redis.get(key)
        return None if value is None else str(value)

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        """Store a value that expires after `ttl_s` seconds."""
        await self._redis.set(key, value, ex=ttl_s)

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        """Store only when the key is free; return whether this call stored it."""
        return bool(await self._redis.set(key, value, ex=ttl_s, nx=True))

    async def delete(self, key: str) -> None:
        """Remove a key."""
        await self._redis.delete(key)

    async def ping(self) -> bool:
        """Return True when Redis answers."""
        return bool(await self._redis.ping())
