from dataclasses import dataclass
from datetime import datetime, timedelta

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from desk.config import Network
from desk.risk.checks import CHECKS, SKIPPED, measure_exposure
from desk.risk.models import (
    Approval,
    CheckResult,
    GateContext,
    OrderClass,
    OrderRequest,
    reduce_only_violation,
)

_TOKEN = object()


@dataclass(frozen=True)
class GateResult:
    order: OrderRequest
    checks: tuple[CheckResult, ...]
    requires_approval: bool

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.checks if not c.passed)

    @property
    def network(self) -> Network:
        return self.order.network

    @property
    def order_class(self) -> OrderClass:
        return self.order.order_class

    def checks_json(self) -> list[dict]:
        return [
            {
                "name": c.name,
                "passed": c.passed,
                "observed": c.observed,
                "limit": c.limit,
                "message": c.message,
                "skipped": c.skipped,
            }
            for c in self.checks
        ]


class GateRejected(Exception):
    def __init__(self, failed: tuple[str, ...]) -> None:
        super().__init__(f"gate rejected: {', '.join(failed)}")
        self.failed = failed


class ApprovalRequired(Exception):
    pass


class ApprovalInvalid(ValueError):
    pass


def check(order: OrderRequest, ctx: GateContext) -> GateResult:
    if order.network != ctx.network:
        raise ValueError(f"network mismatch: order is for {order.network} but the context is {ctx.network}")
    meta = ctx.markets.get(order.symbol)
    if meta is not None and meta.symbol != order.symbol:
        raise ValueError(f"meta for {meta.symbol} was supplied under {order.symbol}")
    exposure = measure_exposure(order, ctx)
    skipped = SKIPPED[order.order_class]
    results: list[CheckResult] = []
    for name, fn in CHECKS:
        if name in skipped:
            results.append(
                CheckResult(
                    name, True, "-", "-", f"not applicable to {order.order_class} orders", skipped=True
                )
            )
            continue
        out = fn(order, ctx, exposure)
        results.append(CheckResult(name, out.passed, out.observed, out.limit, out.message))
    requires_approval = order.order_class != "protective" and (ctx.force_approval or ctx.mode == "approval")
    return GateResult(order=order, checks=tuple(results), requires_approval=requires_approval)


async def record(
    conn: AsyncConnection, result: GateResult, *, subject_type: str, subject_id: str, actor: str
) -> int:
    async with conn.transaction():
        cursor = await conn.execute(
            "insert into desk.gate_audit "
            "(network, subject_type, subject_id, order_class, passed, checks, actor) "
            "values (%s, %s, %s, %s, %s, %s, %s) returning id",
            (
                result.network,
                subject_type,
                subject_id,
                result.order_class,
                result.passed,
                Jsonb(result.checks_json()),
                actor,
            ),
        )
        row = await cursor.fetchone()
    return int(row["id"])


def _aware(now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError("now must carry a timezone")


class _Issued:
    __slots__ = ("order", "audit_id", "issued_at", "expires_at")

    def __init__(
        self, *, _token: object, order: OrderRequest, audit_id: int, issued_at: datetime, ttl_s: int
    ) -> None:
        if _token is not _TOKEN:
            raise TypeError(f"{type(self).__name__} can only be issued by the gate")
        object.__setattr__(self, "order", order)
        object.__setattr__(self, "audit_id", audit_id)
        object.__setattr__(self, "issued_at", issued_at)
        object.__setattr__(self, "expires_at", issued_at + timedelta(seconds=ttl_s))

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def is_fresh(self, now: datetime) -> bool:
        _aware(now)
        return now < self.expires_at


class ApprovedOrder(_Issued):
    __slots__ = ("approval",)

    def __init__(
        self,
        *,
        _token: object,
        order: OrderRequest,
        audit_id: int,
        issued_at: datetime,
        ttl_s: int,
        approval: Approval | None,
    ) -> None:
        super().__init__(_token=_token, order=order, audit_id=audit_id, issued_at=issued_at, ttl_s=ttl_s)
        object.__setattr__(self, "approval", approval)


class ProtectiveOrder(_Issued):
    __slots__ = ("actor",)

    def __init__(
        self,
        *,
        _token: object,
        order: OrderRequest,
        audit_id: int,
        issued_at: datetime,
        ttl_s: int,
        actor: str,
    ) -> None:
        super().__init__(_token=_token, order=order, audit_id=audit_id, issued_at=issued_at, ttl_s=ttl_s)
        object.__setattr__(self, "actor", actor)

    @classmethod
    def build(
        cls,
        result: GateResult,
        order: OrderRequest,
        ctx: GateContext,
        audit_id: int,
        actor: str,
        now: datetime,
    ) -> "ProtectiveOrder":
        if order.order_class != "protective":
            raise ValueError("only protective orders are built here")
        if not actor.strip():
            raise ValueError("a protective order needs an actor")
        _verified(result, order, ctx, audit_id, now)
        violation = reduce_only_violation(order, ctx.position_base(order.symbol))
        if violation:
            raise GateRejected(("reduce_only_valid",))
        return cls(
            _token=_TOKEN,
            order=order,
            audit_id=audit_id,
            issued_at=now,
            ttl_s=ctx.limits.approved_order_ttl_s,
            actor=actor,
        )


def _verified(
    result: GateResult, order: OrderRequest, ctx: GateContext, audit_id: int, now: datetime
) -> None:
    _aware(now)
    if result.order != order:
        raise ValueError("the gate result belongs to another order")
    if audit_id <= 0:
        raise ValueError("audit_id must reference a recorded gate decision")
    fresh = check(order, ctx)
    if fresh != result:
        raise GateRejected(fresh.failed or ("result_mismatch",))
    if not fresh.passed:
        raise GateRejected(fresh.failed)


def validate_approval(approval: Approval, audit_id: int, ctx: GateContext, now: datetime) -> None:
    if approval.audit_id != audit_id:
        raise ApprovalInvalid("approval was given for another gate decision")
    if approval.approved_at > now:
        raise ApprovalInvalid("approval is dated in the future")
    if now - approval.approved_at > timedelta(seconds=ctx.approval_max_age_s):
        raise ApprovalInvalid(f"approval is stale: older than {ctx.approval_max_age_s}s")


def approve(
    result: GateResult,
    order: OrderRequest,
    ctx: GateContext,
    audit_id: int,
    now: datetime,
    approval: Approval | None = None,
) -> ApprovedOrder:
    if order.order_class == "protective":
        raise ValueError("protective orders are issued by ProtectiveOrder.build")
    _verified(result, order, ctx, audit_id, now)
    if result.requires_approval and approval is None:
        raise ApprovalRequired(f"{ctx.network} orders need a recorded approval")
    if approval is not None:
        validate_approval(approval, audit_id, ctx, now)
    return ApprovedOrder(
        _token=_TOKEN,
        order=order,
        audit_id=audit_id,
        issued_at=now,
        ttl_s=ctx.limits.approved_order_ttl_s,
        approval=approval,
    )
