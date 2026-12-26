from pydantic import Field
from pydantic_settings import BaseSettings

MICRO_INR = 1_000_000
TOKENS_PER_PRICE = 1000  # prices are micro-INR per 1000 tokens
DEFAULT_RPM = 60
DEFAULT_TOK_LIMIT = 1_000_000
DEFAULT_INR_LIMIT = 500
JWT_SECRET_MIN_LENGTH = 32

USAGE_STREAM = "usage.events"
ALERT_STREAM = "budget.alerts"
ANOMALY_STREAM = "budget.anomalies"
ANOMALY_SPEND_KEY_PREFIX = "anomaly:spend:"
ANOMALY_WINDOW_HOURS = 24
ANOMALY_SPIKE_RATIO = 2.5


class Settings(BaseSettings):
    redis_url: str = "redis://localhost:6379/0"
    database_url: str = Field(min_length=1)
    internal_token: str = Field(min_length=1)
    test_hooks: bool = False
    # Signs portal sessions.
    jwt_secret: str = Field(min_length=JWT_SECRET_MIN_LENGTH)
    # Where the portal is served. Checked against Origin and used to build one-time links.
    portal_origin: str = "http://localhost:3000"
    # Only turn off for plain-HTTP local use.
    cookie_secure: bool = True
    gateway_url: str = "http://gateway:8080"
    ai_service_url: str = "http://ai-service:8000"
    agent_api_key: str = ""
    agent_model: str = "gpt-4o-mini"
    # SMTP for budget alerts. Leave smtp_host empty to disable email sending.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_tls: bool = True
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "noreply@tomato.local"

    model_config = {"env_prefix": "TOMATO_", "hide_input_in_errors": True}
