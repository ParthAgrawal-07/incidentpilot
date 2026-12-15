"""Payments: charges an amount plus a percentage fee taken from config."""

import os

from fastapi import FastAPI
from pydantic import BaseModel, Field

from demo.common.app import ServiceContext, create_app


class ChargeRequest(BaseModel):
    amount: float = Field(gt=0)


class InvalidConfigError(RuntimeError):
    """Raised when a config value is out of range, as after a bad deploy."""


def fee_for(amount: float, fee_percent: str) -> float:
    percent = float(fee_percent)
    if not 0 <= percent <= 10:
        msg = f"fee_percent must be between 0 and 10, got {fee_percent}"
        raise InvalidConfigError(msg)
    return round(amount * percent / 100, 2)


def build(ctx: ServiceContext | None = None) -> FastAPI:
    ctx = ctx or ServiceContext(
        name="payments", config={"fee_percent": os.getenv("PAYMENTS_FEE_PERCENT", "2.5")}
    )
    app = create_app(ctx)

    @app.post("/charge")
    async def charge(request: ChargeRequest) -> dict[str, object]:
        fee = fee_for(request.amount, ctx.setting("fee_percent"))
        await ctx.query("insert_charge")
        return {"status": "charged", "amount": request.amount, "fee": fee}

    return app


app = build()
