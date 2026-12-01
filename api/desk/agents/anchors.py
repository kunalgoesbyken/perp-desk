from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from desk.agents.intent import Side, TradeAnchors
from desk.config import AnchorsConfig

BPS = Decimal(10_000)


def _positive(value: Decimal, name: str) -> None:
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be a positive finite number, got {value}")


@dataclass(frozen=True)
class BookTopRow:
    best_bid: Decimal
    best_ask: Decimal

    def __post_init__(self) -> None:
        _positive(self.best_bid, "best_bid")
        _positive(self.best_ask, "best_ask")
        if self.best_bid > self.best_ask:
            raise ValueError("book is crossed: best_bid above best_ask")

    @property
    def price(self) -> Decimal:
        return (self.best_bid + self.best_ask) / 2

    @property
    def formula(self) -> str:
        return "mid(best_bid,best_ask)"

    @property
    def inputs(self) -> dict[str, str]:
        return {"best_bid": str(self.best_bid), "best_ask": str(self.best_ask)}


@dataclass(frozen=True)
class CandleRow:
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal

    def __post_init__(self) -> None:
        for name in ("open", "high", "low", "close"):
            _positive(getattr(self, name), name)
        if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError("candle ohlc is outside its range")

    @property
    def price(self) -> Decimal:
        return self.close

    @property
    def formula(self) -> str:
        return "close"

    @property
    def inputs(self) -> dict[str, str]:
        return {k: str(getattr(self, k)) for k in ("open", "high", "low", "close")}


@dataclass(frozen=True)
class MarketCtxRow:
    mark: Decimal

    def __post_init__(self) -> None:
        _positive(self.mark, "mark")

    @property
    def price(self) -> Decimal:
        return self.mark

    @property
    def formula(self) -> str:
        return "mark"

    @property
    def inputs(self) -> dict[str, str]:
        return {"mark": str(self.mark)}


AnchorRow = BookTopRow | CandleRow | MarketCtxRow


@dataclass(frozen=True)
class Violation:
    code: str
    field: str
    message: str


class AnchorError(ValueError):
    def __init__(self, violations: list[Violation]) -> None:
        super().__init__("; ".join(f"{v.code}: {v.message}" for v in violations))
        self.violations = tuple(violations)


@dataclass(frozen=True)
class Derivation:
    level: str
    ref: str
    formula: str
    inputs: dict[str, str]
    value: Decimal


@dataclass(frozen=True)
class ResolvedLevels:
    limit_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal
    derivations: tuple[Derivation, ...]

    def to_json(self) -> dict:
        return {
            "limit_price": str(self.limit_price),
            "stop_loss": str(self.stop_loss),
            "take_profit": str(self.take_profit),
            "derivations": [
                {
                    "level": d.level,
                    "ref": d.ref,
                    "formula": d.formula,
                    "inputs": d.inputs,
                    "value": str(d.value),
                }
                for d in self.derivations
            ],
        }


def _dec(value: float) -> Decimal:
    return Decimal(str(value))


def _atr_ok(atr: Decimal) -> bool:
    return isinstance(atr, Decimal) and atr.is_finite() and atr > 0


def _op(sign: int) -> str:
    return "-" if sign < 0 else "+"


def _priced(violations: list[Violation], level: str, value: Decimal) -> Decimal | None:
    if value <= 0:
        violations.append(Violation("non_positive_price", level, f"{level} resolves to {value}"))
        return None
    return value


def _derivation(
    level: str, ref: str, formula: str, inputs: dict[str, str], value: Decimal | None
) -> Derivation:
    return Derivation(level, ref, formula, inputs, value if value is not None else Decimal(0))


def _entry(
    anchors: TradeAnchors, row: AnchorRow, violations: list[Violation]
) -> tuple[Decimal | None, Derivation]:
    offset = _dec(anchors.entry_offset_bps)
    limit = _priced(violations, "limit_price", row.price * (1 + offset / BPS))
    formula = f"{row.formula} * (1 + entry_offset_bps / 10000)"
    inputs = {**row.inputs, "entry_offset_bps": str(offset)}
    return limit, _derivation("limit_price", anchors.entry_ref, formula, inputs, limit)


def _stop(
    anchors: TradeAnchors, row: AnchorRow, adverse: int, atr: Decimal, violations: list[Violation]
) -> tuple[Decimal | None, Derivation]:
    value = _dec(anchors.stop_value)
    inputs = {**row.inputs, "stop_mode": anchors.stop_mode, "stop_value": str(value)}
    stop: Decimal | None = None
    if anchors.stop_mode == "atr_mult":
        if _atr_ok(atr):
            stop = _priced(violations, "stop_loss", row.price + adverse * value * atr)
        formula = f"{row.formula} {_op(adverse)} stop_value * atr"
        inputs["atr"] = str(atr)
    else:
        stop = _priced(violations, "stop_loss", row.price * (1 + adverse * value / BPS))
        formula = f"{row.formula} * (1 {_op(adverse)} stop_value / 10000)"
    return stop, _derivation("stop_loss", anchors.stop_ref, formula, inputs, stop)


def _stop_checks(
    limit: Decimal, stop: Decimal, adverse: int, atr: Decimal, cfg: AnchorsConfig
) -> list[Violation]:
    found = []
    if (limit - stop) * adverse > 0:
        found.append(
            Violation("stop_side", "stop_loss", f"stop {stop} is on the wrong side of entry {limit}")
        )
    if _atr_ok(atr) and not cfg.stop_atr_min <= abs(limit - stop) / atr <= cfg.stop_atr_max:
        found.append(
            Violation(
                "stop_distance",
                "stop_loss",
                f"stop is {abs(limit - stop) / atr:.4f} atr from entry, "
                f"allowed {cfg.stop_atr_min} to {cfg.stop_atr_max}",
            )
        )
    return found


def _take_profit(
    anchors: TradeAnchors,
    row: AnchorRow,
    adverse: int,
    limit: Decimal | None,
    stop: Decimal | None,
    violations: list[Violation],
) -> tuple[Decimal | None, Derivation]:
    value = _dec(anchors.tp_value)
    inputs = {**row.inputs, "tp_mode": anchors.tp_mode, "tp_value": str(value)}
    tp: Decimal | None = None
    if anchors.tp_mode == "offset_bps":
        tp = _priced(violations, "take_profit", row.price * (1 - adverse * value / BPS))
        formula = f"{row.formula} * (1 {_op(-adverse)} tp_value / 10000)"
    else:
        formula = f"limit_price {_op(-adverse)} tp_value * risk"
        if limit is not None and stop is not None:
            risk = abs(limit - stop)
            inputs["risk"] = str(risk)
            tp = _priced(violations, "take_profit", limit - adverse * value * risk)
    return tp, _derivation("take_profit", anchors.tp_ref, formula, inputs, tp)


def resolve(
    anchors: TradeAnchors,
    side: Side,
    rows: Mapping[str, AnchorRow],
    atr: Decimal,
    cfg: AnchorsConfig,
) -> ResolvedLevels:
    unknown = [
        Violation("unknown_ref", name, f"{name} {ref!r} is not among the rows read")
        for name, ref in (
            ("entry_ref", anchors.entry_ref),
            ("stop_ref", anchors.stop_ref),
            ("tp_ref", anchors.tp_ref),
        )
        if ref not in rows
    ]
    if unknown:
        raise AnchorError(unknown)

    violations: list[Violation] = []
    adverse = -1 if side == "buy" else 1
    if not _atr_ok(atr):
        violations.append(Violation("bad_atr", "atr", f"atr must be positive and finite, got {atr}"))
    limit, entry = _entry(anchors, rows[anchors.entry_ref], violations)
    stop, stop_derivation = _stop(anchors, rows[anchors.stop_ref], adverse, atr, violations)
    if limit is not None and stop is not None:
        violations += _stop_checks(limit, stop, adverse, atr, cfg)
    tp, tp_derivation = _take_profit(anchors, rows[anchors.tp_ref], adverse, limit, stop, violations)
    if limit is not None and tp is not None and (tp - limit) * adverse >= 0:
        violations.append(
            Violation("tp_side", "take_profit", f"take-profit {tp} is not beyond entry {limit}")
        )

    if violations:
        raise AnchorError(violations)
    return ResolvedLevels(limit, stop, tp, (entry, stop_derivation, tp_derivation))
