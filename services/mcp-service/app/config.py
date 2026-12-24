from pydantic_settings import BaseSettings

PLATFORM_TENANT = 0
TRACE_STREAM_PREFIX = "trace.events:"
MAX_SQL_ROWS = 100
SQL_BLOCKED_KEYWORDS = frozenset({
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE",
    "CREATE", "GRANT", "REVOKE", "EXECUTE", "COPY", "INTO",
})


class Settings(BaseSettings):
    listen_port: int = 8002
    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql://tomato_readonly:localdev@localhost:15433/tomato"
    internal_token: str = ""

    model_config = {"env_prefix": "TOMATO_", "hide_input_in_errors": True}
