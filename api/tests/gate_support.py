from datetime import UTC, datetime
from decimal import Decimal

from support import BTC, ETH, SOL

from desk import config
from desk.risk.models import GateContext, OrderRequest

D = Decimal
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
CHECK_NAMES = (
    "kill_switch",
    "network_unlocked",
    "symbol_allowlist",
    "max_order_notional",
    "max_position_per_symbol",
    "max_total_exposure",
    "max_leverage",
    "max_daily_loss",
    "price_band",
    "rebase_sanity",
    "stale_data",
    "stop_required",
    "stop_side",
    "venue_rules",
    "mode",
    "reduce_only_valid",
)


def limits(network: str = "testnet", **changes):
    return config.networks().networks[network].limits.model_copy(update=changes)


def order(**changes) -> OrderRequest:
    base = {
        "network": "testnet",
        "symbol": "BTC",
        "side": "buy",
        "order_class": "opening",
        "order_type": "limit",
        "tif": "gtt",
        "size": D("0.002"),
        "price": D("60000"),
        "reduce_only": False,
        "leverage": D("2"),
        "stop_loss": D("59000"),
    }
    return OrderRequest(**{**base, **changes})


def ctx(network: str = "testnet", limit_changes: dict | None = None, **changes) -> GateContext:
    cfg = config.networks().networks[network]
    base = {
        "network": network,
        "limits": limits(network, **(limit_changes or {})),
        "force_approval": cfg.force_approval,
        "locked": False,
        "killed": False,
        "mode": "approval",
        "positions": (),
        "open_orders": (),
        "marks": {"BTC": D("60000"), "ETH": D("3000"), "SOL": D("150")},
        "ref_marks": {"BTC": D("60000"), "ETH": D("3000"), "SOL": D("150")},
        "approval_max_age_s": config.gate().approval_max_age_s,
        "mark_age_s": D("1"),
        "ref_mark_age_s": D("1"),
        "equity": D("1000"),
        "daily_pnl": D("0"),
        "chop_score": 10,
        "markets": {"BTC": BTC, "ETH": ETH, "SOL": SOL},
    }
    return GateContext(**{**base, **changes})


def reduce_order(**changes) -> OrderRequest:
    base = {"order_class": "reduce_only", "reduce_only": True, "side": "sell", "stop_loss": None}
    return order(**{**base, **changes})


def protective_order(**changes) -> OrderRequest:
    base = {
        "order_class": "protective",
        "order_type": "stop_loss",
        "tif": "ioc",
        "reduce_only": True,
        "side": "sell",
        "price": D("59400"),
        "trigger_price": D("59500"),
        "stop_loss": None,
    }
    return order(**{**base, **changes})
