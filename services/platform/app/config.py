from pydantic import Field
from pydantic_settings import BaseSettings

MICRO_INR = 1_000_000
DEFAULT_RPM = 60
DEFAULT_TOK_LIMIT = 1_000_000
DEFAULT_INR_LIMIT_MICRO = 500 * MICRO_INR
JWT_SECRET_MIN_LENGTH = 32


ALERT_THRESHOLDS = (80, 100)
ALERT_STREAM = "budget.alerts"
ALERT_CONSUMER_GROUP = "platform"
ALERT_CONSUMER_NAME = "alerts-0"

ANOMALY_STREAM = "budget.anomalies"
ANOMALY_CONSUMER_GROUP = "platform"
ANOMALY_CONSUMER_NAME = "anomaly-0"
ANOMALY_SPEND_KEY_PREFIX = "anomaly:spend:"
ANOMALY_WINDOW_HOURS = 24
ANOMALY_SPIKE_RATIO = 2.5


class Settings(BaseSettings):
    listen_port: int = 8001
    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql://tomato_platform:localdev@localhost:15432/tomato"
    internal_token: str = ""
    test_hooks: bool = False
    # Signs portal sessions. No default on purpose: platform must not start without it.
    jwt_secret: str = Field(min_length=JWT_SECRET_MIN_LENGTH)
    # Where the portal is served. Checked against Origin and used to build one-time links.
    portal_origin: str = "http://localhost:3000"
    # Only turn off for plain-HTTP local use.
    cookie_secure: bool = True
    gateway_url: str = "http://gateway:8080"
    provider_names: list[str] = ["openai", "gemini"]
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
