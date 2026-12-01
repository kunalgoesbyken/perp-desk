from functools import cache

from pydantic import BaseModel, ConfigDict, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from desk.config import Network


class VenueKeys(BaseModel):
    model_config = ConfigDict(frozen=True)

    account_index: int
    api_private_key: SecretStr


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    network: Network = "paper"
    model_profile: str = "free"
    database_url: str = "postgresql://postgres@localhost:5432/desk"
    log_json: bool = True
    log_level: str = "INFO"
    admin_user: str = "admin"
    admin_password_hash: SecretStr | None = None
    session_secret: SecretStr | None = None
    discord_webhook_url: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    deepseek_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    lighter_testnet_account_index: int | None = None
    lighter_testnet_service_api_private_key: SecretStr | None = None
    lighter_testnet_cli_api_private_key: SecretStr | None = None
    lighter_mainnet_account_index: int | None = None
    lighter_mainnet_service_api_private_key: SecretStr | None = None
    lighter_mainnet_cli_api_private_key: SecretStr | None = None
    host: str = "127.0.0.1"
    port: int = 8000

    def venue_keys(self, api_key_role: str = "service") -> VenueKeys | None:
        prefix = f"lighter_{self.network}_"
        account = getattr(self, f"{prefix}account_index", None)
        key = getattr(self, f"{prefix}{api_key_role}_api_private_key", None)
        if account is None or key is None:
            return None
        return VenueKeys(account_index=account, api_private_key=key)

    def secret_values(self) -> list[str]:
        values = [
            s.get_secret_value()
            for s in (
                self.admin_password_hash,
                self.session_secret,
                self.discord_webhook_url,
                self.gemini_api_key,
                self.openai_api_key,
                self.deepseek_api_key,
                self.anthropic_api_key,
            )
            if s is not None
        ]
        for role in ("service", "cli"):
            keys = self.venue_keys(role)
            if keys:
                values.append(keys.api_private_key.get_secret_value())
        return [v for v in values if len(v) >= 8]


@cache
def get() -> Settings:
    return Settings()
