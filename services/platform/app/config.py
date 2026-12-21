from pydantic_settings import BaseSettings

MICRO_INR = 1_000_000
DEFAULT_RPM = 60
DEFAULT_TOK_LIMIT = 1_000_000
DEFAULT_INR_LIMIT_MICRO = 500 * MICRO_INR


class Settings(BaseSettings):
    listen_port: int = 8001
    redis_url: str = "redis://localhost:6379/0"
    admin_token: str = ""
    internal_token: str = ""
    test_hooks: bool = False

    model_config = {"env_prefix": "TOMATO_"}
