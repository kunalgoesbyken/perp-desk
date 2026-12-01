from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

Network = Literal["paper", "testnet", "mainnet"]
SourceNetwork = Literal["mainnet", "testnet"]
LighterOutcome = Literal["accepted", "rejected", "invalid_nonce", "rate_limited", "expired", "unknown"]
TxState = Literal["unknown", "pending", "executed", "failed"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class VenueEndpoints(Strict):
    rest_url: str
    ws_url: str
    chain_id: int


class ChopCap(Strict):
    threshold: float
    multiplier: float


class Limits(Strict):
    symbol_allowlist: tuple[str, ...]
    max_order_notional_usd: float
    max_position_usd_per_symbol: float
    max_total_exposure_usd: float
    max_leverage: float
    max_daily_loss_usd: float
    price_band_bps: float
    trigger_band_bps: float
    rebase_max_bps: float
    ref_mark_max_age_s: float
    stale_mark_s: float
    min_notional_usd: float
    chop_size_cap: ChopCap
    approval_ttl_s: int
    approved_order_ttl_s: int


class NetworkConfig(Strict):
    venue: Literal["paper", "lighter"]
    price_source: SourceNetwork
    service_api_key_index: int
    cli_api_key_index: int
    force_approval: bool = False
    limits: Limits


class RestConfig(Strict):
    requests_per_min: int
    cooldown_s: float


class FeeBps(Strict):
    maker: Decimal
    taker: Decimal


class NetworksFile(Strict):
    symbols: tuple[str, ...]
    reference_network: SourceNetwork
    venues: dict[SourceNetwork, VenueEndpoints]
    fee_bps: FeeBps
    rest: RestConfig
    networks: dict[Network, NetworkConfig]

    @model_validator(mode="after")
    def allowlists_use_known_symbols(self) -> "NetworksFile":
        for name, net in self.networks.items():
            unknown = set(net.limits.symbol_allowlist) - set(self.symbols)
            if unknown:
                raise ValueError(f"{name}: unknown symbols in allowlist {sorted(unknown)}")
        return self


class Prices(Strict):
    input_per_m: float
    output_per_m: float


class Provider(Strict):
    base_url: str
    api_key_env: str
    schema_unsupported: tuple[str, ...] = ()


class ModelEntry(Strict):
    provider: str
    output_mode: Literal["json_schema", "json_object", "prompted"]
    tool_calling: Literal["native", "json"]
    rpm: int
    max_output_tokens: int
    max_tokens_param: Literal["max_completion_tokens", "max_tokens"] = "max_completion_tokens"
    prices: Prices
    extra_body: dict = {}


class ClientConfig(Strict):
    max_attempts: int
    backoff_base_s: float
    backoff_max_s: float
    max_repairs: int
    timeout_s: float


class Budget(Strict):
    max_tokens_per_run: int
    max_usd_per_run: float


class Profile(Strict):
    default: str
    fallbacks: tuple[str, ...]
    roles: dict[str, str]
    budget: Budget

    def chain(self, role: str) -> tuple[str, ...]:
        return (self.roles.get(role, self.default), *self.fallbacks)


class ModelsFile(Strict):
    client: ClientConfig
    providers: dict[str, Provider]
    models: dict[str, ModelEntry]
    profiles: dict[str, Profile]

    @model_validator(mode="after")
    def references_resolve(self) -> "ModelsFile":
        for name, model in self.models.items():
            if model.provider not in self.providers:
                raise ValueError(f"model {name}: unknown provider {model.provider}")
        for pname, profile in self.profiles.items():
            for model in {*profile.roles.values(), profile.default, *profile.fallbacks}:
                if model not in self.models:
                    raise ValueError(f"profile {pname}: model {model} has no entry or price")
        return self


class ChopConfig(Strict):
    window_days: int
    funding_extreme_floor: Decimal
    funding_extreme_span: Decimal
    oi_lookback_h: int
    oi_rise_full: Decimal
    min_coverage: Decimal
    max_lag_h: int


class ScoringConfig(Strict):
    every_s: int
    horizon_h: int
    fee_bps: FeeBps
    no_trade_threshold_bps: Decimal


class GateConfig(Strict):
    approval_max_age_s: int = Field(gt=0)


class AnchorsConfig(Strict):
    stop_atr_min: Decimal
    stop_atr_max: Decimal


class ExecutionConfig(Strict):
    watchdog_every_s: int = Field(gt=0)
    watchdog_max_failures: int = Field(gt=0)
    order_expiry_days: int = Field(gt=0)
    stop_rearm_before_h: int = Field(gt=0)
    signed_tx_ttl_s: int = Field(gt=0)
    resend_window_s: int = Field(gt=0)
    max_resends: int = Field(ge=0)
    coi_batch: int = Field(gt=0)
    cancel_all_max_rounds: int = Field(gt=0)
    flatten_max_rounds: int = Field(gt=0)
    partial_close_fraction: Decimal = Field(gt=0, le=1)
    market_slippage_bps: Decimal = Field(ge=0)
    fallback_stop_bps: Decimal = Field(gt=0)
    band_margin_bps: Decimal = Field(gt=0)

    @model_validator(mode="after")
    def resends_stop_before_expiry(self) -> "ExecutionConfig":
        if self.resend_window_s >= self.signed_tx_ttl_s:
            raise ValueError("resend_window_s must be shorter than signed_tx_ttl_s")
        return self

    def check_bands(self, network: str, limits: Limits) -> None:
        offsets = (
            ("market_slippage_bps", self.market_slippage_bps, "price_band_bps", limits.price_band_bps),
            ("fallback_stop_bps", self.fallback_stop_bps, "trigger_band_bps", limits.trigger_band_bps),
        )
        for name, offset, band_name, band in offsets:
            if offset + self.band_margin_bps > Decimal(str(band)):
                raise ValueError(
                    f"{name} {offset} plus band_margin_bps {self.band_margin_bps} "
                    f"exceeds {network} {band_name} {band}"
                )


class PaperMarket(Strict):
    market_index: int
    size_decimals: int = Field(ge=0)
    price_decimals: int = Field(ge=0)
    min_base_amount: Decimal = Field(gt=0)
    min_quote_amount: Decimal = Field(gt=0)
    maintenance_margin_fraction: Decimal = Field(gt=0, lt=1)


class PaperConfig(Strict):
    starting_collateral_usd: Decimal = Field(gt=0)
    slippage_bps: Decimal = Field(ge=0)
    markets: dict[str, PaperMarket]


class AlertsConfig(Strict):
    send_every_s: int
    max_attempts: int
    prefixes: dict[Network, str]


class ServeConfig(Strict):
    retention_every_s: int = Field(gt=0)
    backoff_min_s: float = Field(gt=0)
    backoff_max_s: float = Field(gt=0)
    shutdown_grace_s: float = Field(gt=0)

    @model_validator(mode="after")
    def backoff_grows(self) -> "ServeConfig":
        if self.backoff_min_s > self.backoff_max_s:
            raise ValueError("backoff_min_s must not exceed backoff_max_s")
        return self


class MainnetLockConfig(Strict):
    phrase: str = Field(min_length=8)


class LighterCode(Strict):
    outcome: LighterOutcome
    reason: str = Field(min_length=1)


class LighterCodesFile(Strict):
    ok_code: int
    throttled_http: frozenset[int]
    unlisted: LighterOutcome
    tx_status: dict[int, TxState]
    codes: dict[int, LighterCode]

    @model_validator(mode="after")
    def errors_never_read_as_success(self) -> "LighterCodesFile":
        if self.ok_code in self.codes:
            raise ValueError(f"ok_code {self.ok_code} must not be listed under codes")
        accepted = sorted(code for code, entry in self.codes.items() if entry.outcome == "accepted")
        if accepted or self.unlisted == "accepted":
            raise ValueError(f"only ok_code may map to accepted, got {accepted or 'unlisted'}")
        return self


def _read(name: str, config_dir: Path) -> dict:
    return yaml.safe_load((config_dir / name).read_text(encoding="utf-8"))


@cache
def networks(config_dir: Path = CONFIG_DIR) -> NetworksFile:
    return NetworksFile.model_validate(_read("networks.yaml", config_dir))


@cache
def models(config_dir: Path = CONFIG_DIR) -> ModelsFile:
    return ModelsFile.model_validate(_read("models.yaml", config_dir))


@cache
def desk(config_dir: Path = CONFIG_DIR) -> dict:
    return _read("desk.yaml", config_dir)


@cache
def lighter_codes(config_dir: Path = CONFIG_DIR) -> LighterCodesFile:
    return LighterCodesFile.model_validate(_read("lighter_codes.yaml", config_dir))


@cache
def chop(config_dir: Path = CONFIG_DIR) -> ChopConfig:
    return ChopConfig.model_validate(desk(config_dir)["chop"])


@cache
def scoring(config_dir: Path = CONFIG_DIR) -> ScoringConfig:
    return ScoringConfig.model_validate(
        {**desk(config_dir)["scoring"], "fee_bps": networks(config_dir).fee_bps}
    )


@cache
def anchors(config_dir: Path = CONFIG_DIR) -> AnchorsConfig:
    return AnchorsConfig.model_validate(desk(config_dir)["anchors"])


@cache
def gate(config_dir: Path = CONFIG_DIR) -> GateConfig:
    return GateConfig.model_validate(desk(config_dir)["gate"])


@cache
def execution(config_dir: Path = CONFIG_DIR) -> ExecutionConfig:
    cfg = ExecutionConfig.model_validate(desk(config_dir)["execution"])
    for name, net in networks(config_dir).networks.items():
        cfg.check_bands(name, net.limits)
    return cfg


@cache
def paper(config_dir: Path = CONFIG_DIR) -> PaperConfig:
    return PaperConfig.model_validate(desk(config_dir)["paper"])


@cache
def alerts(config_dir: Path = CONFIG_DIR) -> AlertsConfig:
    return AlertsConfig.model_validate(desk(config_dir)["alerts"])


@cache
def mainnet_lock(config_dir: Path = CONFIG_DIR) -> MainnetLockConfig:
    return MainnetLockConfig.model_validate(desk(config_dir)["mainnet_lock"])


@cache
def serve(config_dir: Path = CONFIG_DIR) -> ServeConfig:
    return ServeConfig.model_validate(desk(config_dir)["serve"])
