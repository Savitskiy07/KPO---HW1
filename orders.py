import asyncio
import logging
from typing import Annotated
import os
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import asyncpg
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

import rabbitmq

User = Annotated[str, Query(min_length=1, max_length=100, pattern=r"^\S+$")]


SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id uuid PRIMARY KEY,
    user_id text NOT NULL,
    amount bigint NOT NULL CHECK (amount > 0),
    description text NOT NULL,
    status text NOT NULL DEFAULT 'NEW' CHECK (status IN ('NEW','FINISHED','CANCELLED'))
);
CREATE TABLE IF NOT EXISTS outbox (
    order_id uuid PRIMARY KEY REFERENCES orders(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz
);
"""


class CreateOrder(BaseModel):
    amount: int = Field(strict=True, gt=0, le=9223372036854775807)
    description: str = Field(min_length=1, max_length=500, pattern=r"\S")


class Order(CreateOrder):
    id: UUID
    user_id: str
    status: str


async def send_orders(pool, channel):
    while True:
        try:
            row = await pool.fetchrow("""
                SELECT order_id,user_id,amount FROM outbox JOIN orders ON id=order_id
                WHERE sent_at IS NULL ORDER BY created_at LIMIT 1
            """)
            if row:
                await rabbitmq.publish(channel, rabbitmq.REQUESTS, dict(row))
                await pool.execute("UPDATE outbox SET sent_at=now() WHERE order_id=$1",
                                   row["order_id"])
            else:
                await asyncio.sleep(0.2)
        except Exception:
            logging.exception("Ошибка отправки заказа")
            await asyncio.sleep(2)


@asynccontextmanager
async def lifespan(app):
    async with asyncpg.create_pool(os.environ["DATABASE_URL"]) as pool:
        app.state.pool = pool
        await pool.execute(SCHEMA)
        async with rabbitmq.connect() as channel:
            async def complete(event):
                await pool.execute("""
                    UPDATE orders SET status=$2 WHERE id=$1 AND status='NEW'
                """, UUID(event["order_id"]), event["status"])

            await rabbitmq.listen(channel, rabbitmq.RESULTS, complete)
            sender = asyncio.create_task(send_orders(pool, channel))
            try:
                yield
            finally:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)


app = FastAPI(title="ВышМаркет · Заказы", lifespan=lifespan,
              docs_url="/orders/docs", openapi_url="/orders/openapi.json", redoc_url=None)


@app.post("/orders", status_code=202, summary="Оформить заказ и запустить оплату")
async def create(user_id: User, body: CreateOrder) -> Order:
    order_id = uuid4()
    async with app.state.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow("""
            INSERT INTO orders(id,user_id,amount,description)
            VALUES ($1,$2,$3,$4) RETURNING *
        """, order_id, user_id, body.amount, body.description)
        await conn.execute("INSERT INTO outbox(order_id) VALUES ($1)", order_id)
    return Order(**dict(row))


@app.get("/orders", summary="Список заказов пользователя")
async def orders(user_id: User) -> list[Order]:
    rows = await app.state.pool.fetch(
        "SELECT * FROM orders WHERE user_id=$1", user_id)
    return [Order(**dict(row)) for row in rows]


@app.get("/orders/{order_id}", summary="Заказ и текущий статус оплаты")
async def status(user_id: User, order_id: UUID) -> Order:
    row = await app.state.pool.fetchrow(
        "SELECT * FROM orders WHERE id=$1 AND user_id=$2", order_id, user_id)
    if not row:
        raise HTTPException(404, "Заказ не найден")
    return Order(**dict(row))

