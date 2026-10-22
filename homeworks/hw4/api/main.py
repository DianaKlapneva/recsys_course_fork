import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

DATABASE_URL = os.environ["DATABASE_URL"]

pool: asyncpg.Pool | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10, timeout=10)
    try:
        yield
    finally:
        await pool.close()


app = FastAPI(lifespan=lifespan)


async def require_ready():
    async with pool.acquire() as conn:
        ready = await conn.fetchval("SELECT EXISTS(SELECT 1 FROM interactions)")
    if not ready:
        raise HTTPException(status_code=503, detail="service not ready: import in progress")


class UserOut(BaseModel):
    user_id: str
    created_at: datetime


class ItemOut(BaseModel):
    item_id: str
    title: str
    is_available: bool
    created_at: datetime


class ItemCreate(BaseModel):
    title: str

    @field_validator("title")
    @classmethod
    def title_ok(cls, v: str) -> str:
        v = v.strip()
        if not (1 <= len(v) <= 256):
            raise ValueError("title length must be 1..256 after trim")
        return v


class ItemPatch(BaseModel):
    title: Optional[str] = None
    is_available: Optional[bool] = None

    @field_validator("title")
    @classmethod
    def title_ok(cls, v):
        if v is None:
            return v
        v = v.strip()
        if not (1 <= len(v) <= 256):
            raise ValueError("title length must be 1..256 after trim")
        return v


class EventIn(BaseModel):
    event_id: uuid.UUID
    user_id: str = Field(min_length=1)
    item_id: str = Field(min_length=1)
    rating: int = Field(ge=1, le=5)


class ListResponse(BaseModel):
    items: list
    limit: int
    offset: int


class RecResponse(BaseModel):
    user_id: str
    item_ids: list[str]
    source: str
    generated_at: datetime


@app.post("/users", status_code=201, response_model=UserOut, dependencies=[Depends(require_ready)])
async def create_user():
    uid = str(uuid.uuid4())
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO users(user_id) VALUES($1) RETURNING user_id, created_at", uid
        )
    return UserOut(user_id=row["user_id"], created_at=row["created_at"])


@app.get("/users", response_model=ListResponse, dependencies=[Depends(require_ready)])
async def list_users(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT user_id, created_at FROM users WHERE deleted_at IS NULL "
            "ORDER BY user_id LIMIT $1 OFFSET $2",
            limit, offset,
        )
    items = [UserOut(user_id=r["user_id"], created_at=r["created_at"]).model_dump() for r in rows]
    return ListResponse(items=items, limit=limit, offset=offset)


@app.get("/users/{user_id}", response_model=UserOut, dependencies=[Depends(require_ready)])
async def get_user(user_id: str):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT user_id, created_at FROM users WHERE user_id=$1 AND deleted_at IS NULL",
            user_id,
        )
    if not row:
        raise HTTPException(404, "user not found")
    return UserOut(user_id=row["user_id"], created_at=row["created_at"])


@app.delete("/users/{user_id}", status_code=204, dependencies=[Depends(require_ready)])
async def delete_user(user_id: str):
    async with pool.acquire() as conn:
        res = await conn.execute(
            "UPDATE users SET deleted_at=now() WHERE user_id=$1 AND deleted_at IS NULL",
            user_id,
        )
    if res.endswith("0"):
        raise HTTPException(404, "user not found")
    return None


@app.post("/items", status_code=201, response_model=ItemOut, dependencies=[Depends(require_ready)])
async def create_item(body: ItemCreate):
    iid = str(uuid.uuid4())
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO items(item_id, title, is_available) VALUES($1,$2,TRUE) "
            "RETURNING item_id, title, is_available, created_at",
            iid, body.title,
        )
    return ItemOut(**dict(row))


@app.get("/items", response_model=ListResponse, dependencies=[Depends(require_ready)])
async def list_items(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT item_id, title, is_available, created_at FROM items "
            "WHERE deleted_at IS NULL ORDER BY item_id LIMIT $1 OFFSET $2",
            limit, offset,
        )
    items = [ItemOut(**dict(r)).model_dump() for r in rows]
    return ListResponse(items=items, limit=limit, offset=offset)


@app.get("/items/{item_id}", response_model=ItemOut, dependencies=[Depends(require_ready)])
async def get_item(item_id: str):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT item_id, title, is_available, created_at FROM items "
            "WHERE item_id=$1 AND deleted_at IS NULL",
            item_id,
        )
    if not row:
        raise HTTPException(404, "item not found")
    return ItemOut(**dict(row))


@app.patch("/items/{item_id}", response_model=ItemOut, dependencies=[Depends(require_ready)])
async def patch_item(item_id: str, body: ItemPatch):
    if body.title is None and body.is_available is None:
        raise HTTPException(422, "at least one of title/is_available is required")
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT item_id, title, is_available, deleted_at FROM items WHERE item_id=$1",
            item_id,
        )
        if not row or row["deleted_at"] is not None:
            raise HTTPException(404, "item not found")
        new_title = body.title if body.title is not None else row["title"]
        new_avail = body.is_available if body.is_available is not None else row["is_available"]
        updated = await conn.fetchrow(
            "UPDATE items SET title=$2, is_available=$3 WHERE item_id=$1 "
            "RETURNING item_id, title, is_available, created_at",
            item_id, new_title, new_avail,
        )
    return ItemOut(**dict(updated))


@app.delete("/items/{item_id}", status_code=204, dependencies=[Depends(require_ready)])
async def delete_item(item_id: str):
    async with pool.acquire() as conn:
        res = await conn.execute(
            "UPDATE items SET deleted_at=now(), is_available=FALSE "
            "WHERE item_id=$1 AND deleted_at IS NULL",
            item_id,
        )
    if res.endswith("0"):
        raise HTTPException(404, "item not found")
    return None


@app.post("/events", dependencies=[Depends(require_ready)])
async def post_event(body: EventIn):
    async with pool.acquire() as conn:
        async with conn.transaction():
            existing = await conn.fetchrow(
                "SELECT user_id, item_id, rating FROM interactions WHERE event_id=$1",
                body.event_id,
            )
            if existing:
                if (existing["user_id"] == body.user_id
                        and existing["item_id"] == body.item_id
                        and float(existing["rating"]) == float(body.rating)):
                    return {"event_id": str(body.event_id), "status": "duplicate"}
                raise HTTPException(409, "event_id conflict")

            user = await conn.fetchrow(
                "SELECT deleted_at FROM users WHERE user_id=$1", body.user_id
            )
            item = await conn.fetchrow(
                "SELECT is_available, deleted_at FROM items WHERE item_id=$1", body.item_id
            )
            ok = (
                user is not None and user["deleted_at"] is None
                and item is not None and item["deleted_at"] is None and item["is_available"]
            )

            if not ok:
                again = await conn.fetchrow(
                    "SELECT user_id, item_id, rating FROM interactions WHERE event_id=$1",
                    body.event_id,
                )
                if again:
                    if (again["user_id"] == body.user_id
                            and again["item_id"] == body.item_id
                            and float(again["rating"]) == float(body.rating)):
                        return {"event_id": str(body.event_id), "status": "duplicate"}
                    raise HTTPException(409, "event_id conflict")
                raise HTTPException(404, "user or item not found/unavailable")

            inserted = await conn.fetchval(
                "INSERT INTO interactions(event_id, user_id, item_id, rating) "
                "VALUES($1,$2,$3,$4) ON CONFLICT (event_id) DO NOTHING RETURNING event_id",
                body.event_id, body.user_id, body.item_id, body.rating,
            )
            if inserted:
                return {"event_id": str(body.event_id), "status": "accepted"}
            again = await conn.fetchrow(
                "SELECT user_id, item_id, rating FROM interactions WHERE event_id=$1",
                body.event_id,
            )
            if (again["user_id"] == body.user_id
                    and again["item_id"] == body.item_id
                    and float(again["rating"]) == float(body.rating)):
                return {"event_id": str(body.event_id), "status": "duplicate"}
            raise HTTPException(409, "event_id conflict")


@app.get("/recommendations", response_model=RecResponse, dependencies=[Depends(require_ready)])
async def recommendations(
    user_id: str = Query(..., min_length=1),
    k: int = Query(20, ge=1, le=50),
):
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="repeatable_read"):
            user = await conn.fetchrow(
                "SELECT deleted_at FROM users WHERE user_id=$1", user_id
            )
            if not user or user["deleted_at"] is not None:
                raise HTTPException(404, "user not found")

            rows = await conn.fetch(
                """
                WITH src AS (
                    SELECT item_ids, generated_at, 'personal' AS source, 0 AS prio
                    FROM recommendations WHERE user_id = $1
                    UNION ALL
                    SELECT item_ids, generated_at, 'default', 1
                    FROM default_recommendations WHERE id = 1
                )
                SELECT s.source, s.generated_at, i.item_id, t.ord
                FROM src s
                CROSS JOIN LATERAL unnest(s.item_ids) WITH ORDINALITY AS t(item_id, ord)
                JOIN items i ON i.item_id = t.item_id
                WHERE i.is_available = TRUE AND i.deleted_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM interactions e
                      WHERE e.user_id = $1 AND e.item_id = i.item_id
                  )
                ORDER BY s.prio, t.ord
                """,
                user_id,
            )

    personal = [r for r in rows if r["source"] == "personal"]
    default = [r for r in rows if r["source"] == "default"]

    chosen = personal if personal else default
    if not chosen:
        async with pool.acquire() as conn:
            has_default = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM default_recommendations WHERE id=1)"
            )
        if not has_default:
            raise HTTPException(503, "recommendations not ready")
        return RecResponse(user_id=user_id, item_ids=[], source="default",
                           generated_at=datetime.now(timezone.utc))

    source = "personal" if personal else "default"
    item_ids = [r["item_id"] for r in chosen[:k]]
    generated_at = chosen[0]["generated_at"]
    return RecResponse(user_id=user_id, item_ids=item_ids, source=source,
                       generated_at=generated_at)