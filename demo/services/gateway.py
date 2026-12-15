"""Gateway: the public entry point. GET /checkout places an order through the orders service."""

import os

from fastapi import FastAPI, Query

from demo.common.app import ServiceContext, create_app


def build(ctx: ServiceContext | None = None) -> FastAPI:
    ctx = ctx or ServiceContext(
        name="gateway",
        config={"orders_url": os.getenv("ORDERS_URL", "http://orders:8000")},
    )
    app = create_app(ctx)

    @app.get("/checkout")
    async def checkout(
        item: str = Query("widget", min_length=1), qty: int = Query(1, ge=1, le=100)
    ) -> dict[str, object]:
        response = await ctx.call(
            "orders", "POST", f"{ctx.setting('orders_url')}/orders", json={"item": item, "qty": qty}
        )
        order: dict[str, object] = response.json()
        return {"status": "confirmed", "order": order}

    return app


app = build()
