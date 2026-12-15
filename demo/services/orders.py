"""Orders: reserves stock in inventory, charges payments, then stores the order."""

import os
import uuid

from fastapi import FastAPI
from pydantic import BaseModel, Field

from demo.common.app import ServiceContext, create_app


class OrderRequest(BaseModel):
    item: str = Field(min_length=1)
    qty: int = Field(ge=1, le=100)


def build(ctx: ServiceContext | None = None) -> FastAPI:
    ctx = ctx or ServiceContext(
        name="orders",
        config={
            "inventory_url": os.getenv("INVENTORY_URL", "http://inventory:8000"),
            "payments_url": os.getenv("PAYMENTS_URL", "http://payments:8000"),
            "unit_price": os.getenv("ORDERS_UNIT_PRICE", "9.99"),
        },
    )
    app = create_app(ctx)

    @app.post("/orders")
    async def place_order(order: OrderRequest) -> dict[str, object]:
        stock = await ctx.call(
            "inventory", "GET", f"{ctx.setting('inventory_url')}/stock/{order.item}"
        )
        if int(stock.json()["available"]) < order.qty:
            return {"status": "rejected", "reason": "out of stock"}
        amount = round(float(ctx.setting("unit_price")) * order.qty, 2)
        await ctx.call(
            "payments", "POST", f"{ctx.setting('payments_url')}/charge", json={"amount": amount}
        )
        await ctx.query("insert_order")
        return {
            "order_id": uuid.uuid4().hex,
            "item": order.item,
            "qty": order.qty,
            "amount": amount,
        }

    return app


app = build()
