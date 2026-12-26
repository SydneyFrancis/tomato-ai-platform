from pydantic_settings import BaseSettings

PLATFORM_TENANT = 0
TRACE_STREAM_PREFIX = "trace.events:"
MAX_SQL_ROWS = 100
POOL_SIZE = 5
SQL_BLOCKED_KEYWORDS = frozenset({
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE",
    "CREATE", "GRANT", "REVOKE", "EXECUTE", "COPY", "INTO",
})


class Settings(BaseSettings):
    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql://tomato_readonly:localdev@localhost:15433/tomato"
    internal_token: str = ""
    ai_service_url: str = "http://ai-service:8000"

    model_config = {"env_prefix": "TOMATO_", "hide_input_in_errors": True}
