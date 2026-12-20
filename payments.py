from typing import Annotated
import os
from contextlib import asynccontextmanager
from uuid import UUID

import asyncpg
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

import rabbitmq

User = Annotated[str, Query(min_length=1, max_length=100, pattern=r"^\S+$")]


SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    user_id text PRIMARY KEY,
    balance bigint NOT NULL DEFAULT 0 CHECK (balance >= 0)
);
CREATE TABLE IF NOT EXISTS payments (
    order_id uuid PRIMARY KEY,
    user_id text NOT NULL,
    amount bigint NOT NULL CHECK (amount > 0),
    status text NOT NULL CHECK (status IN ('FINISHED','CANCELLED'))
);
"""


class Account(BaseModel):
    user_id: str
    balance: int


class Amount(BaseModel):
    amount: int = Field(strict=True, gt=0, le=9223372036854775807)


async def charge(conn, order_id, user, amount):
    payment = await conn.fetchval("""
        INSERT INTO payments(order_id,user_id,amount,status)
        VALUES ($1,$2,$3,'CANCELLED')
        ON CONFLICT (order_id) DO NOTHING RETURNING order_id
    """, order_id, user, amount)
    if payment is None:
        return await conn.fetchval("SELECT status FROM payments WHERE order_id=$1", order_id)

    balance = await conn.fetchval("""
        UPDATE accounts SET balance=balance-$2
        WHERE user_id=$1 AND balance >= $2 RETURNING balance
    """, user, amount)
    if balance is None:
        return "CANCELLED"
    await conn.execute("UPDATE payments SET status='FINISHED' WHERE order_id=$1", order_id)
    return "FINISHED"


@asynccontextmanager
async def lifespan(app):
    async with asyncpg.create_pool(os.environ["DATABASE_URL"]) as pool:
        app.state.pool = pool
        await pool.execute(SCHEMA)
        async with rabbitmq.connect() as channel:
            async def pay(event):
                order_id = UUID(event["order_id"])
                async with pool.acquire() as conn, conn.transaction():
                    status = await charge(conn, order_id, event["user_id"], event["amount"])
                await rabbitmq.publish(channel, rabbitmq.RESULTS,
                                       {"order_id": str(order_id), "status": status})

            await rabbitmq.listen(channel, rabbitmq.REQUESTS, pay)
            yield


app = FastAPI(title="ВышМаркет · Счета", lifespan=lifespan,
              docs_url="/payments/docs", openapi_url="/payments/openapi.json", redoc_url=None)


@app.post("/payments/accounts", status_code=201, summary="Открыть счёт")
async def create(user_id: User) -> Account:
    row = await app.state.pool.fetchrow("""
        INSERT INTO accounts(user_id) VALUES ($1) ON CONFLICT DO NOTHING RETURNING *
    """, user_id)
    if not row:
        raise HTTPException(409, "Счёт уже открыт")
    return Account(**dict(row))


@app.post("/payments/accounts/topup", summary="Пополнить счёт в копейках")
async def topup(user_id: User, body: Amount) -> Account:
    row = await app.state.pool.fetchrow("""
        UPDATE accounts SET balance=balance+$2 WHERE user_id=$1
        RETURNING *
    """, user_id, body.amount)
    if not row:
        raise HTTPException(404, "Счёт не найден")
    return Account(**dict(row))


@app.get("/payments/accounts", summary="Баланс в копейках")
async def balance(user_id: User) -> Account:
    row = await app.state.pool.fetchrow("SELECT * FROM accounts WHERE user_id=$1", user_id)
    if not row:
        raise HTTPException(404, "Счёт не найден")
    return Account(**dict(row))
