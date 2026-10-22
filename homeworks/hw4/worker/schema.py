import asyncio
import asyncpg

DDL = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS items (
    item_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    is_available BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS interactions (
    event_id UUID PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id),
    item_id TEXT NOT NULL REFERENCES items(item_id),
    rating DOUBLE PRECISION NOT NULL CHECK (rating BETWEEN 1 AND 5),
    timestamp TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS interactions_user_item_idx ON interactions (user_id, item_id);
CREATE TABLE IF NOT EXISTS recommendations (
    user_id TEXT PRIMARY KEY REFERENCES users(user_id),
    item_ids TEXT[] NOT NULL CHECK (cardinality(item_ids) BETWEEN 1 AND 100),
    trained_at TIMESTAMPTZ NOT NULL,
    generated_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS default_recommendations (
    id SMALLINT PRIMARY KEY CHECK (id = 1),
    item_ids TEXT[] NOT NULL CHECK (cardinality(item_ids) <= 300),
    generated_at TIMESTAMPTZ NOT NULL
);
"""


async def wait_for_db(dsn: str, tries: int = 60, delay: float = 2.0) -> asyncpg.Pool:
    last = None
    for _ in range(tries):
        try:
            pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10, timeout=10)
            async with pool.acquire() as conn:
                await conn.execute("SELECT 1")
            return pool
        except Exception as e:  # noqa
            last = e
            await asyncio.sleep(delay)
    raise RuntimeError(f"DB not ready: {last}")


async def ensure_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(DDL)