from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, model_validator

Side = Literal["buy", "sell"]
Tif = Literal["ioc", "gtt", "post_only"]

Amount = Annotated[
    Decimal, Field(gt=0, allow_inf_nan=False), WithJsonSchema({"type": "string", "description": "decimal"})
]
Ref = Annotated[str, Field(min_length=1)]
Number = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TradeAnchors(Strict):
    entry_ref: Ref = Field(description="row ref the entry price is anchored to")
    entry_offset_bps: float = Field(
        allow_inf_nan=False, description="signed offset from the entry ref price, positive means higher price"
    )
    stop_ref: Ref = Field(description="row ref the stop is anchored to")
    stop_mode: Literal["atr_mult", "offset_bps"] = Field(description="unit of stop_value")
    stop_value: Number = Field(description="distance from stop_ref price in the losing direction")
    tp_ref: Ref = Field(description="row ref the take-profit is anchored to")
    tp_mode: Literal["offset_bps", "r_multiple"] = Field(description="unit of tp_value")
    tp_value: Number = Field(
        description="offset_bps: distance from tp_ref price; r_multiple: multiple of entry-to-stop risk"
    )


class OrderIntent(Strict):
    symbol: Annotated[str, Field(min_length=1)]
    side: Side
    notional_usd: Amount
    order_type: Literal["market", "limit"]
    limit_price: Amount
    leverage: Amount
    stop_loss: Amount
    take_profit: Amount
    reduce_only: bool
    tif: Tif
    thesis: Annotated[str, Field(min_length=1)]
    invalidation: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def levels_are_consistent(self) -> Self:
        buy = self.side == "buy"
        if buy and not self.stop_loss < self.limit_price < self.take_profit:
            raise ValueError("a buy needs stop_loss < limit_price < take_profit")
        if not buy and not self.take_profit < self.limit_price < self.stop_loss:
            raise ValueError("a sell needs take_profit < limit_price < stop_loss")
        if self.order_type == "market" and self.tif != "ioc":
            raise ValueError("a market order must be immediate-or-cancel")
        return self
