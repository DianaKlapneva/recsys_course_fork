import logging
import os
import pickle
import tempfile
from datetime import datetime, timezone

import asyncpg
import implicit
import numpy as np
import pandas as pd
from scipy import sparse

log = logging.getLogger("train")

MODEL_PATH = "/app/models/current_model.pkl"


ALS_FACTORS = 32
ALS_REGULARIZATION = 0.1
ALS_ALPHA = 1.0       
ALS_ITERATIONS = 15
ALS_SEED = 42


async def load_snapshot(pool: asyncpg.Pool):
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="repeatable_read"):
            items = await conn.fetch("SELECT item_id, created_at FROM items")
            inter = await conn.fetch(
                "SELECT user_id, item_id, rating, timestamp FROM interactions"
            )
    items_df = pd.DataFrame([dict(r) for r in items])
    inter_df = pd.DataFrame([dict(r) for r in inter])
    if not inter_df.empty:
        inter_df["timestamp"] = pd.to_datetime(inter_df["timestamp"], utc=True)
    if not items_df.empty:
        items_df["created_at"] = pd.to_datetime(items_df["created_at"], utc=True)
    return items_df, inter_df


def time_split(inter_df: pd.DataFrame, frac: float = 0.8):
    ts = inter_df["timestamp"].sort_values()
    uniq = ts.drop_duplicates().reset_index(drop=True)
    if len(uniq) < 2:
        return None, None
    idx = int(len(uniq) * frac)
    idx = min(max(idx, 1), len(uniq) - 1)
    T = uniq.iloc[idx]
    train = inter_df[inter_df["timestamp"] < T]
    val = inter_df[inter_df["timestamp"] >= T]
    return T, (train, val)



def top_popular_list(train_df: pd.DataFrame, items_df: pd.DataFrame, T) -> list[str]:
    catalog = items_df[items_df["created_at"] < T]["item_id"].tolist()
    counts = train_df.groupby("item_id").size().to_dict()
    return sorted(catalog, key=lambda x: (-counts.get(x, 0), x))


def recall_at_100_for_list(train_df, val_df, rec_list, k=100):
    train_items = train_df.groupby("user_id")["item_id"].apply(set).to_dict()
    val_items = val_df.groupby("user_id")["item_id"].apply(set).to_dict()
    recalls = []
    for uid, val_set in val_items.items():
        seen = train_items.get(uid)
        if not seen:
            continue
        gt = val_set - seen
        if not gt:
            continue
        filtered = [i for i in rec_list if i not in seen][:k]
        hits = len(set(filtered) & gt)
        recalls.append(hits / len(gt))
    if not recalls:
        return 0.0, 0
    return float(np.mean(recalls)), len(recalls)


def build_als(train_df: pd.DataFrame):
    user_ids = sorted(train_df["user_id"].unique())
    item_ids = sorted(train_df["item_id"].unique())
    user_to_idx = {u: i for i, u in enumerate(user_ids)}
    item_to_idx = {it: i for i, it in enumerate(item_ids)}

    rows = train_df["user_id"].map(user_to_idx).to_numpy()
    cols = train_df["item_id"].map(item_to_idx).to_numpy()
    data = np.ones(len(rows), dtype=np.float32)
    matrix = sparse.csr_matrix(
        (data, (rows, cols)), shape=(len(user_ids), len(item_ids))
    )

    model = implicit.als.AlternatingLeastSquares(
        factors=ALS_FACTORS,
        regularization=ALS_REGULARIZATION,
        alpha=1.0 + ALS_ALPHA,
        iterations=ALS_ITERATIONS,
        random_state=ALS_SEED,
        use_gpu=False,
    )
    model.fit(matrix, show_progress=False)
    return model, user_ids, item_ids, user_to_idx, item_to_idx


def als_candidates_for_user(model, user_idx, seen_item_indices, item_ids,
                            k=100):
    scores = model.user_factors[user_idx] @ model.item_factors.T
    scores = np.asarray(scores, dtype=np.float32)
    if len(seen_item_indices) > 0:
        scores[list(seen_item_indices)] = -np.inf

    n = len(scores)
    m = min(n, k + len(seen_item_indices))
    top_idx = np.argpartition(-scores, m - 1)[:m]
    top_idx = top_idx[np.isfinite(scores[top_idx])]
    order = sorted(top_idx, key=lambda i: (-scores[i], item_ids[i]))[:k]
    return [item_ids[i] for i in order]


def recall_at_100_for_als(train_df, val_df, model, user_to_idx, item_to_idx,
                          item_ids, k=100):
    train_items = train_df.groupby("user_id")["item_id"].apply(set).to_dict()
    val_items = val_df.groupby("user_id")["item_id"].apply(set).to_dict()
    recalls = []
    for uid, val_set in val_items.items():
        seen = train_items.get(uid)
        if not seen:
            continue
        gt = val_set - seen
        if not gt:
            continue
        uidx = user_to_idx.get(uid)
        if uidx is None:
            recalls.append(0.0)
            continue
        seen_idx = {item_to_idx[i] for i in seen if i in item_to_idx}
        cand = als_candidates_for_user(model, uidx, seen_idx, item_ids, k=k)
        hits = len(set(cand) & gt)
        recalls.append(hits / len(gt))
    if not recalls:
        return 0.0, 0
    return float(np.mean(recalls)), len(recalls)



def save_artifact(artifact: dict) -> None:
    os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(MODEL_PATH), suffix=".pkl")
    os.close(fd)
    with open(tmp, "wb") as f:
        pickle.dump(artifact, f)
    os.replace(tmp, MODEL_PATH)
    log.info("модель сохранена: %s", MODEL_PATH)


async def train_all(pool: asyncpg.Pool) -> bool:
    items_df, inter_df = await load_snapshot(pool)
    if inter_df.empty:
        log.error("история пуста — Train пропущен")
        return False

    T, split = time_split(inter_df)
    if split is None:
        log.error("недостаточно уникальных timestamp для разбиения — Train пропущен")
        return False
    train_df, val_df = split
    if train_df.empty or val_df.empty:
        log.error("train или val пуст (train=%d, val=%d) — Train пропущен",
                  len(train_df), len(val_df))
        return False

  
    tp_val_list = top_popular_list(train_df, items_df, T)
    tp_recall, n_users_tp = recall_at_100_for_list(train_df, val_df, tp_val_list)


    als_model, als_users, als_items, user_to_idx, item_to_idx = build_als(train_df)
    als_recall, n_users_als = recall_at_100_for_als(
        train_df, val_df, als_model, user_to_idx, item_to_idx, als_items
    )

    log.info(
        "TopPopular: T=%s train=%d val=%d users_eval=%d recall@100=%.4f",
        T.isoformat(), len(train_df), len(val_df), n_users_tp, tp_recall,
    )
    log.info(
        "ALS: factors=%d reg=%.2f alpha=%.1f iters=%d users=%d items=%d "
        "users_eval=%d recall@100=%.4f",
        ALS_FACTORS, ALS_REGULARIZATION, ALS_ALPHA, ALS_ITERATIONS,
        len(als_users), len(als_items), n_users_als, als_recall,
    )


    full_df = pd.concat([train_df, val_df], ignore_index=True)

    final_tp = top_popular_list(
        full_df, items_df, T=pd.Timestamp.max.tz_localize("UTC")
    )

    full_model, full_users, full_items, full_u2i, full_i2i = build_als(full_df)

    artifact = {
        "top_popular": final_tp,
        "als_model": full_model,
        "als_user_ids": full_users,
        "als_item_ids": full_items,
        "als_user_to_idx": full_u2i,
        "als_item_to_idx": full_i2i,
        "trained_at": datetime.now(timezone.utc),
    }
    save_artifact(artifact)

    log.info(
        "финальное обучение: events=%d top_popular=%d als_users=%d als_items=%d",
        len(full_df), len(final_tp), len(full_users), len(full_items),
    )
    return True