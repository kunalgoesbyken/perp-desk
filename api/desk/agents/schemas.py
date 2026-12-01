import json
from collections.abc import Collection
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from desk import config

NONE_CONVICTION_CEILING = config.desk()["pipeline"]["none_max_conviction"]

Bias = Literal["bullish", "bearish", "neutral"]
Positioning = Literal["crowded_long", "crowded_short", "balanced"]
EventRisk = Literal["none", "low", "high"]
Stance = Literal["long", "short", "none"]

Conviction = Annotated[float, Field(ge=0, le=1)]
Multiplier = Annotated[float, Field(ge=0, le=1.5)]
Line = Annotated[str, Field(max_length=200)]
Paragraph = Annotated[str, Field(max_length=600)]


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarketReport(Output):
    bias: Bias
    confidence: Conviction
    summary: Paragraph
    evidence: Annotated[list[Line], Field(max_length=5)]
    risks: Annotated[list[Line], Field(max_length=3)]


class DerivReport(Output):
    positioning: Positioning
    bias: Bias
    confidence: Conviction
    summary: Paragraph
    evidence: Annotated[list[Line], Field(max_length=5)]


class NewsDigest(Output):
    sentiment: Bias
    event_risk: EventRisk
    themes: Annotated[list[Annotated[str, Field(max_length=80)]], Field(max_length=5)]
    summary: Annotated[str, Field(max_length=400)]


class DebateTurn(Output):
    side: Literal["bull", "bear"]
    argument: Paragraph
    conviction: Conviction
    concede: bool


class ResearchVerdict(Output):
    stance: Stance
    conviction: Conviction
    deciding_evidence: Annotated[list[Line], Field(max_length=5)]
    rationale: Paragraph

    @model_validator(mode="after")
    def none_needs_low_conviction_and_evidence(self) -> "ResearchVerdict":
        if self.stance == "none":
            if self.conviction >= NONE_CONVICTION_CEILING:
                raise ValueError(f"stance none requires conviction below {NONE_CONVICTION_CEILING}")
            if not self.deciding_evidence:
                raise ValueError("stance none requires non-empty deciding_evidence")
        return self


class RiskStance(Output):
    size_multiplier: Multiplier
    concerns: Annotated[list[Line], Field(max_length=4)]


class RiskStances(Output):
    aggressive: RiskStance
    neutral: RiskStance
    conservative: RiskStance


class PMDecision(Output):
    action: Literal["approve", "resize", "reject"]
    size_multiplier: Conviction
    rationale: Paragraph

    @model_validator(mode="after")
    def resize_shrinks(self) -> "PMDecision":
        if self.action == "resize" and not 0 < self.size_multiplier <= 1:
            raise ValueError("resize requires 0 < size_multiplier <= 1")
        return self


OUTPUTS: tuple[type[Output], ...] = (
    MarketReport,
    DerivReport,
    NewsDigest,
    DebateTurn,
    ResearchVerdict,
    RiskStance,
    RiskStances,
    PMDecision,
)

_DROPPED = {"title", "default"}
_UNSUPPORTED = {"anyOf", "oneOf", "allOf", "not"}


def strict_json_schema(model: type[BaseModel], into_description: Collection[str] = ()) -> dict:
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node: object) -> object:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            target = defs[node["$ref"].removeprefix("#/$defs/")]
            return walk({**target, **{k: v for k, v in node.items() if k != "$ref"}})
        unsupported = _UNSUPPORTED & node.keys()
        if unsupported:
            raise ValueError(f"{model.__name__}: {sorted(unsupported)} is not allowed in strict schemas")
        moved = {k: v for k, v in node.items() if k in into_description}
        out = {k: walk(v) for k, v in node.items() if k not in _DROPPED | {"properties"} | moved.keys()}
        if moved:
            out["description"] = " ".join(filter(None, (out.get("description"), json.dumps(moved))))
        if "properties" in node:
            out["properties"] = {name: walk(prop) for name, prop in node["properties"].items()}
        if out.get("type") == "object":
            out["additionalProperties"] = False
            out["required"] = list(out.get("properties", {}))
        return out

    return walk(raw)
