import logging
import os
import pickle
from datetime import datetime, timezone

import asyncpg
import numpy as np

log = logging.getLogger("inference")

MODEL_PATH = "/app/models/current_model.pkl"

BATCH_USERS = 500
K_CANDIDATES = 100


def load_artifact():
    if not os.path.exists(MODEL_PATH):
        return None
    with open(MODEL_PATH, "rb") as f:
        return pickle.load(f)


def als_candidates(model, user_idx, seen_idx, item_ids, k=K_CANDIDATES):
    scores = model.user_factors[user_idx] @ model.item_factors.T
    scores = np.asarray(scores, dtype=np.float32)
    if seen_idx:
        scores[list(seen_idx)] = -np.inf

    n = len(scores)
    m = min(n, k + len(seen_idx))
    top_idx = np.argpartition(-scores, m - 1)[:m]
    top_idx = top_idx[np.isfinite(scores[top_idx])]
    order = sorted(top_idx, key=lambda i: (-scores[i], item_ids[i]))[:k]
    return [item_ids[i] for i in order]


def top_popular_candidates(top_list, seen_items, avail_set, k=K_CANDIDATES):
    out = []
    for item in top_list:
        if item in seen_items or item not in avail_set:
            continue
        out.append(item)
        if len(out) >= k:
            break
    return out


def interleave(als_list, tp_list, k=K_CANDIDATES):
    out = []
    seen = set()
    i = j = 0
    while len(out) < k and (i < len(als_list) or j < len(tp_list)):
        if i < len(als_list):
            item = als_list[i]; i += 1
            if item not in seen:
                seen.add(item); out.append(item)
        if len(out) >= k:
            break
        if j < len(tp_list):
            item = tp_list[j]; j += 1
            if item not in seen:
                seen.add(item); out.append(item)
    return out


async def run_inference(pool: asyncpg.Pool) -> bool:
    artifact = load_artifact()
    if artifact is None:
        log.info("модель ещё не обучена — Inference пропущен")
        return False

    top_popular = artifact["top_popular"]
    trained_at = artifact["trained_at"]
    als_model = artifact.get("als_model")
    als_item_ids = artifact.get("als_item_ids", [])
    als_user_to_idx = artifact.get("als_user_to_idx", {})
    als_item_to_idx = artifact.get("als_item_to_idx", {})


    async with pool.acquire() as conn:
        async with conn.transaction(isolation="repeatable_read"):
            active_users = await conn.fetch(
                "SELECT user_id FROM users WHERE deleted_at IS NULL"
            )
            avail_items = await conn.fetch(
                "SELECT item_id FROM items WHERE is_available = TRUE AND deleted_at IS NULL"
            )
            seen_rows = await conn.fetch(
                "SELECT user_id, item_id FROM interactions"
            )

    avail_set = {r["item_id"] for r in avail_items}
    seen_by_user: dict[str, set[str]] = {}
    for r in seen_rows:
        seen_by_user.setdefault(r["user_id"], set()).add(r["item_id"])

    active_ids = [r["user_id"] for r in active_users]
    log.info("Inference: active_users=%d available_items=%d",
             len(active_ids), len(avail_set))


    personal_rows = []  # (user_id, item_ids)
    for start in range(0, len(active_ids), BATCH_USERS):
        batch = active_ids[start:start + BATCH_USERS]
        for uid in batch:
            seen = seen_by_user.get(uid, set())
            uidx = als_user_to_idx.get(uid) if als_model is not None else None

            als_list = []
            if uidx is not None:
                seen_idx = {als_item_to_idx[i] for i in seen if i in als_item_to_idx}
                raw_als = als_candidates(als_model, uidx, seen_idx, als_item_ids)
                als_list = [i for i in raw_als if i in avail_set][:K_CANDIDATES]

            tp_list = top_popular_candidates(top_popular, seen, avail_set)

            merged = interleave(als_list, tp_list, K_CANDIDATES)
            if merged:
                personal_rows.append((uid, merged))

    default_list = [i for i in top_popular if i in avail_set][:300]

    generated_at = datetime.now(timezone.utc)


    for uid, item_ids in personal_rows:
        if not item_ids or len(item_ids) > 100:
            raise RuntimeError(f"некорректный personal для {uid}: {len(item_ids)}")
        if len(set(item_ids)) != len(item_ids):
            raise RuntimeError(f"дубли в personal для {uid}")


    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM recommendations")
            if personal_rows:
                await conn.executemany(
                    "INSERT INTO recommendations(user_id, item_ids, trained_at, generated_at) "
                    "VALUES($1,$2,$3,$4)",
                    [(uid, ids, trained_at, generated_at) for uid, ids in personal_rows],
                )
            await conn.execute(
                """
                INSERT INTO default_recommendations (id, item_ids, generated_at)
                VALUES (1, $1, $2)
                ON CONFLICT (id) DO UPDATE
                SET item_ids = EXCLUDED.item_ids,
                    generated_at = EXCLUDED.generated_at
                """,
                default_list, generated_at,
            )

    log.info("опубликовано: personal=%d default=%d",
             len(personal_rows), len(default_list))
    return True