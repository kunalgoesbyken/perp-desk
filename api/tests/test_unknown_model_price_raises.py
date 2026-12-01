import pytest
from llm_support import models_file

from desk import config
from desk.agents.llm import UnknownModelPrice, price_for


def test_unknown_model_price_raises() -> None:
    with pytest.raises(UnknownModelPrice, match="mystery-model"):
        price_for(models_file(), "mystery-model")


def test_known_models_resolve_to_their_configured_prices() -> None:
    models = models_file()
    assert price_for(models, "deepseek-flash") == config.Prices(input_per_m=0.30, output_per_m=1.20)
    assert price_for(models, "gemini-3.5-flash-lite") == config.Prices(input_per_m=0, output_per_m=0)
