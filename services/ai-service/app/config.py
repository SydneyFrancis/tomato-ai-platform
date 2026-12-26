from pydantic_settings import BaseSettings

PROVIDER_OPENAI = "openai"
PROVIDER_GEMINI = "gemini"
PROVIDER_GROQ = "groq"
PROVIDER_LLAMACPP = "llamacpp"
PROVIDER_OLLAMA = "ollama"
OPENAI_MODELS = ("gpt-4", "gpt-4o", "gpt-4o-mini", "gpt-3.5-turbo", "gpt-4-turbo")
GEMINI_MODELS = ("gemini-1.5-flash", "gemini-1.5-pro", "gemini-2.0-flash", "gemini-pro")
GROQ_MODELS = ("llama-3.1-8b-instant", "llama-3.3-70b-versatile", "gemma2-9b-it", "mixtral-8x7b-32768")
OLLAMA_MODELS = ("qwen2", "qwen2.5", "llama3", "llama3.2", "phi3", "phi4", "tinyllama", "smollm2")
DEFAULT_MODEL = "gpt-4o-mini"

POLICY_DEFAULT = "default"
POLICY_CHEAPEST = "cheapest"
POLICY_FASTEST = "fastest"
POLICY_QUALITY = "quality"

PROVIDER_RANK_CHEAPEST = [PROVIDER_LLAMACPP, PROVIDER_OLLAMA, PROVIDER_GROQ, PROVIDER_GEMINI, PROVIDER_OPENAI]
PROVIDER_RANK_FASTEST = [PROVIDER_GROQ, PROVIDER_GEMINI, PROVIDER_OPENAI, PROVIDER_OLLAMA, PROVIDER_LLAMACPP]
PROVIDER_RANK_QUALITY = [PROVIDER_OPENAI, PROVIDER_GEMINI, PROVIDER_GROQ, PROVIDER_OLLAMA, PROVIDER_LLAMACPP]

CACHE_TTL_SECONDS = 3600
# Owns records of requests with no tenant. Same value as in platform and gateway.
PLATFORM_TENANT = 0
BREAKER_FAILURE_THRESHOLD = 5
BREAKER_RECOVERY_SECONDS = 30
PROVIDER_RPM_WINDOW = 60
RETRY_429_MAX = 1
RETRY_429_DEFAULT_WAIT = 2.0
RETRY_429_MAX_WAIT = 30.0
PII_PLACEHOLDER = "[REDACTED]"
TRACE_PREVIEW_CHARS = 200


class Settings(BaseSettings):
    listen_port: int = 8000
    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql://tomato_ai:localdev@localhost:15432/tomato"
    internal_token: str = ""
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    test_hooks: bool = False
    cache_enabled: bool = True
    cache_similarity_threshold: float = 0.85
    guardrails_enabled: bool = True
    default_provider: str = PROVIDER_OPENAI
    mock_provider_url: str = ""
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "llama-3.1-8b-instant"
    ollama_base_url: str = ""
    ollama_model: str = "qwen2.5:0.5b"
    openai_rpm_limit: int = 500
    gemini_rpm_limit: int = 360
    llamacpp_base_url: str = ""
    llamacpp_model: str = "qwen2.5-llamacpp"
    groq_rpm_limit: int = 30
    llamacpp_rpm_limit: int = 30
    ollama_rpm_limit: int = 60
    otel_enabled: bool = False
    otel_endpoint: str = "http://localhost:4317"
    health_check_enabled: bool = True
    health_check_interval_seconds: int = 30

    model_config = {"env_prefix": "TOMATO_"}
