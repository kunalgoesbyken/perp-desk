import pytest
from pydantic import ValidationError

from desk.settings import Settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NETWORK", "LIGHTER_TESTNET_ACCOUNT_INDEX", "LIGHTER_MAINNET_ACCOUNT_INDEX"):
        monkeypatch.delenv(name, raising=False)


def test_network_defaults_to_paper() -> None:
    assert Settings(_env_file=None).network == "paper"


@pytest.mark.parametrize("value", ["MAINNET", "devnet", ""])
def test_unknown_network_spelling_is_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("NETWORK", value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_testnet_never_loads_mainnet_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETWORK", "testnet")
    monkeypatch.setenv("LIGHTER_MAINNET_ACCOUNT_INDEX", "7")
    monkeypatch.setenv("LIGHTER_MAINNET_SERVICE_API_PRIVATE_KEY", "mainnet-secret-key")
    s = Settings(_env_file=None)
    assert s.venue_keys() is None
    assert "mainnet-secret-key" not in s.secret_values()


def test_active_network_keys_load_as_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETWORK", "testnet")
    monkeypatch.setenv("LIGHTER_TESTNET_ACCOUNT_INDEX", "42")
    monkeypatch.setenv("LIGHTER_TESTNET_SERVICE_API_PRIVATE_KEY", "testnet-secret-key")
    s = Settings(_env_file=None)
    keys = s.venue_keys()
    assert keys is not None and keys.account_index == 42
    assert "testnet-secret-key" not in repr(keys)
    assert "testnet-secret-key" in s.secret_values()


def test_paper_has_no_venue_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIGHTER_PAPER_ACCOUNT_INDEX", "1")
    monkeypatch.setenv("LIGHTER_PAPER_SERVICE_API_PRIVATE_KEY", "whatever-key")
    assert Settings(_env_file=None).venue_keys() is None
