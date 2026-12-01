from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol

from desk.config import Network
from desk.data.marks import Mark
from desk.exec.units import MarketMeta, OrderType, Side
from desk.risk.gate import ApprovedOrder, GateRejected, ProtectiveOrder

Issued = ApprovedOrder | ProtectiveOrder
TxStatus = Literal["unknown", "pending", "executed", "failed"]
VenueOrderStatus = Literal["open", "pending", "filled", "cancelled", "expired"]
LIVE = ("open", "pending")
INVALID_NONCE = "invalid_nonce"


class VenueTimeout(Exception):
    pass


class VenueRejected(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


@dataclass(frozen=True)
class SignedTx:
    api_key_index: int
    nonce: int
    client_order_index: int
    tx_type: int
    tx_info: str
    tx_hash: str
    signed_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class VenueOrder:
    client_order_index: int
    venue_order_index: int
    symbol: str
    side: Side
    order_type: OrderType
    reduce_only: bool
    base: Decimal
    filled_base: Decimal
    avg_fill_px: Decimal | None
    price: Decimal
    trigger_price: Decimal | None
    status: VenueOrderStatus
    expires_at: datetime | None

    @property
    def live(self) -> bool:
        return self.status in LIVE

    @property
    def remaining(self) -> Decimal:
        return self.base - self.filled_base


@dataclass(frozen=True)
class VenuePosition:
    symbol: str
    base: Decimal
    entry_px: Decimal
    mark: Decimal | None
    liq_px: Decimal | None
    upnl: Decimal
    funding_paid: Decimal
    margin: Decimal


@dataclass(frozen=True)
class Account:
    collateral: Decimal
    equity: Decimal
    available: Decimal


@dataclass(frozen=True)
class Fill:
    trade_id: str
    client_order_index: int | None
    symbol: str
    side: Side
    base: Decimal
    price: Decimal
    fee: Decimal
    ts: datetime


@dataclass(frozen=True)
class FillPage:
    fills: tuple[Fill, ...]
    cursor: str | None


class Venue(Protocol):
    network: Network
    api_key_index: int

    async def meta(self) -> dict[str, MarketMeta]: ...

    async def mark(self, symbol: str) -> Mark | None: ...

    async def set_leverage(self, order: ApprovedOrder) -> None: ...

    async def next_nonce(self) -> int: ...

    async def refresh_nonce(self) -> None: ...

    async def sign_place(
        self, order: Issued, client_order_index: int, nonce: int, now: datetime
    ) -> SignedTx: ...

    async def send(self, tx: SignedTx) -> datetime: ...

    async def tx_status(self, tx_hash: str) -> TxStatus: ...

    async def cancel(self, symbol: str, client_order_index: int) -> None: ...

    async def cancel_all(self) -> None: ...

    async def orders_by_coi(self, cois: Sequence[int]) -> dict[int, VenueOrder]: ...

    async def active_orders(self) -> list[VenueOrder]: ...

    async def positions(self) -> dict[str, VenuePosition]: ...

    async def account(self) -> Account: ...

    async def fills(self, cursor: str | None) -> FillPage: ...


def require_issued(order: object, now: datetime) -> Issued:
    if not isinstance(order, ApprovedOrder | ProtectiveOrder):
        raise TypeError("venues accept only ApprovedOrder or ProtectiveOrder")
    if not order.is_fresh(now):
        raise GateRejected(("approved_order_ttl",))
    return order
