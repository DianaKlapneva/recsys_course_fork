import logging
import uuid
import pandas as pd
import asyncpg

log = logging.getLogger(__name__)


NS = uuid.UUID("6f1c1a2e-0000-4000-8000-000000000001")

EMPTY_TITLES = {"", "unknown title"}


async def import_if_needed(pool: asyncpg.Pool, data_dir: str) -> bool:
    """Возвращает True, если импорт выполнен, False — если пропущен."""
    async with pool.acquire() as conn:
        has = await conn.fetchval("SELECT EXISTS(SELECT 1 FROM interactions)")
        if has:
            log.info("interactions не пуста — импорт пропущен")
            return False

    users = pd.read_parquet(f"{data_dir}/users.parquet")
    items = pd.read_parquet(f"{data_dir}/items.parquet")
    inter = pd.read_parquet(f"{data_dir}/interactions.parquet")

    if inter.empty:
        raise RuntimeError("исходная история взаимодействий пуста")

    
    users["user_id"] = users["user_id"].astype(str)
    users = users.drop_duplicates("user_id")

    
    items["item_id"] = items["item_id"].astype(str)
    if "title" not in items.columns:
        items["title"] = ""
    items["title"] = items["title"].fillna("").astype(str).str.strip()
    
    items.loc[items["title"].str.lower().isin(EMPTY_TITLES), "title"] = ""
    items.loc[items["title"] == "", "title"] = items.loc[items["title"] == "", "item_id"]
    items = items.drop_duplicates("item_id")

    
    inter["user_id"] = inter["user_id"].astype(str)
    inter["item_id"] = inter["item_id"].astype(str)
    inter["rating"] = inter["rating"].astype(float)
    inter["timestamp"] = pd.to_datetime(inter["timestamp"], utc=True)
    inter = inter.reset_index(drop=True)

    min_ts = inter["timestamp"].min().to_pydatetime()

    
    uids = set(users["user_id"])
    iids = set(items["item_id"])
    missing_users = set(inter["user_id"]) - uids
    missing_items = set(inter["item_id"]) - iids
    if missing_users:
        raise RuntimeError(f"interactions содержит неизвестных user_id: {len(missing_users)}")
    if missing_items:
        raise RuntimeError(f"interactions содержит неизвестных item_id: {len(missing_items)}")

   
    event_ids = [uuid.uuid5(NS, f"interaction:{i}") for i in range(len(inter))]

    user_rows = [(r.user_id, min_ts) for r in users.itertuples(index=False)]
    item_rows = [(r.item_id, r.title, min_ts) for r in items.itertuples(index=False)]
    inter_rows = [
        (
            event_ids[i],
            inter.at[i, "user_id"],
            inter.at[i, "item_id"],
            float(inter.at[i, "rating"]),
            inter.at[i, "timestamp"].to_pydatetime(),
        )
        for i in range(len(inter))
    ]


    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.executemany(
                "INSERT INTO users(user_id, created_at) VALUES($1,$2) "
                "ON CONFLICT (user_id) DO NOTHING",
                user_rows,
            )
            await conn.executemany(
                "INSERT INTO items(item_id, title, is_available, created_at) "
                "VALUES($1,$2,TRUE,$3) ON CONFLICT (item_id) DO NOTHING",
                item_rows,
            )
            await conn.executemany(
                "INSERT INTO interactions(event_id, user_id, item_id, rating, timestamp) "
                "VALUES($1,$2,$3,$4,$5) ON CONFLICT (event_id) DO NOTHING",
                inter_rows,
            )

    log.info(
        "импорт выполнен: users=%d items=%d interactions=%d min_ts=%s",
        len(user_rows), len(item_rows), len(inter_rows), min_ts.isoformat(),
    )
    return True