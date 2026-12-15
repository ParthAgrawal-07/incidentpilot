"""Inventory: reports how many units of an item are in stock."""

import os

from fastapi import FastAPI

from demo.common.app import ServiceContext, create_app

STOCK = {"widget": 1000, "gadget": 250, "gizmo": 40}


def build(ctx: ServiceContext | None = None) -> FastAPI:
    ctx = ctx or ServiceContext(
        name="inventory", config={"default_stock": os.getenv("INVENTORY_DEFAULT_STOCK", "100")}
    )
    app = create_app(ctx)

    @app.get("/stock/{item}")
    async def stock(item: str) -> dict[str, object]:
        await ctx.query("select_stock")
        available = STOCK.get(item, int(ctx.setting("default_stock")))
        return {"item": item, "available": available}

    return app


app = build()
