from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from desk import config


def _copy_config(tmp_path: Path, edit: callable, name: str) -> Path:
    for f in config.CONFIG_DIR.glob("*.yaml"):
        (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    data = yaml.safe_load((tmp_path / name).read_text(encoding="utf-8"))
    edit(data)
    (tmp_path / name).write_text(yaml.safe_dump(data), encoding="utf-8")
    return tmp_path


def test_shipped_config_loads() -> None:
    assert config.networks().symbols == ("BTC", "ETH", "SOL")
    assert config.models().profiles["free"].chain("trader")[0] == "gemini-3.5-flash-lite"


def test_allowlist_with_unknown_symbol_fails(tmp_path: Path) -> None:
    def edit(d: dict) -> None:
        d["networks"]["mainnet"]["limits"]["symbol_allowlist"] = ["BTC", "DOGE"]

    with pytest.raises(ValidationError, match="DOGE"):
        config.NetworksFile.model_validate(
            yaml.safe_load((_copy_config(tmp_path, edit, "networks.yaml") / "networks.yaml").read_text())
        )


def test_profile_model_without_price_entry_fails(tmp_path: Path) -> None:
    def edit(d: dict) -> None:
        d["profiles"]["paid"]["fallbacks"] = ["gpt-unpriced"]

    with pytest.raises(ValidationError, match="gpt-unpriced"):
        config.ModelsFile.model_validate(
            yaml.safe_load((_copy_config(tmp_path, edit, "models.yaml") / "models.yaml").read_text())
        )


def test_model_entry_without_prices_fails(tmp_path: Path) -> None:
    def edit(d: dict) -> None:
        del d["models"]["deepseek-flash"]["prices"]

    with pytest.raises(ValidationError, match="prices"):
        config.ModelsFile.model_validate(
            yaml.safe_load((_copy_config(tmp_path, edit, "models.yaml") / "models.yaml").read_text())
        )
