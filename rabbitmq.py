import json
import os
from contextlib import asynccontextmanager

import aio_pika

REQUESTS = "payment.requested"
RESULTS = "payment.completed"


@asynccontextmanager
async def connect():
    connection = await aio_pika.connect_robust(os.environ["AMQP_URL"], fail_fast=False)
    async with connection:
        channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
        await channel.set_qos(prefetch_count=1)
        for name in (REQUESTS, RESULTS):
            await channel.declare_queue(name, durable=True)
        yield channel


async def publish(channel, name, data):
    message = aio_pika.Message(
        json.dumps(data, default=str).encode(),
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        content_type="application/json",
    )
    await channel.default_exchange.publish(message, routing_key=name, mandatory=True, timeout=10)


async def listen(channel, name, handler):
    queue = await channel.declare_queue(name, durable=True)

    async def consume(message):
        async with message.process(requeue=True):
            await handler(json.loads(message.body))

    await queue.consume(consume)
