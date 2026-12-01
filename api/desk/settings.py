import os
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
    host: str = "127.0.0.1"
    port: int = 8000

    def venue_keys(self, api_key_role: str = "service") -> VenueKeys | None:
        prefix = f"LIGHTER_{self.network.upper()}_"
        account = os.environ.get(f"{prefix}ACCOUNT_INDEX")
        key = os.environ.get(f"{prefix}{api_key_role.upper()}_API_PRIVATE_KEY")
        if self.network == "paper" or not account or not key:
            return None
        return VenueKeys(account_index=int(account), api_private_key=SecretStr(key))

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
