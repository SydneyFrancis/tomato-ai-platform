from pydantic import Field
from pydantic_settings import BaseSettings

PROVIDER_OPENAI = "openai"
PROVIDER_GEMINI = "gemini"
PROVIDER_GROQ = "groq"
PROVIDER_LLAMACPP = "llamacpp"
PROVIDER_MOCK = "mock"

# Prefixes of the model names each provider serves.
MODEL_PREFIXES = {
    PROVIDER_OPENAI: ("gpt-4", "gpt-3.5-turbo"),
    PROVIDER_GEMINI: ("gemini-",),
    PROVIDER_GROQ: ("qwen/qwen3", "allam-2", "openai/gpt-oss"),
    PROVIDER_LLAMACPP: ("qwen3:1.7b", "qwen2.5",),
}
DEFAULT_MODEL = "gpt-4o-mini"
# What a cloud provider is asked for when it does not serve the requested model.
FALLBACK_MODELS = {
    PROVIDER_OPENAI: DEFAULT_MODEL,
    PROVIDER_GEMINI: "gemini-flash-lite-latest",
    PROVIDER_GROQ: "qwen/qwen3.8-27b",
}

# Added to earlier tool calls of a conversation when none has it. Gemini refuses tool calls without its own signature,
# which clients like LangChain drop and other providers never set. This value is Google's documented placeholder.
TOOL_CALL_FIELDS = {
    PROVIDER_GEMINI: {"extra_content": {"google": {"thought_signature": "skip_thought_signature_validator"}}},
}

# Under the default policy the model name picks the first provider. Cheapest: free tiers, our own small model, then paid.
POLICY_DEFAULT = "default"
POLICY_RANKS = {
    "cheapest": (PROVIDER_GROQ, PROVIDER_GEMINI, PROVIDER_LLAMACPP, PROVIDER_OPENAI),
    "fastest": (PROVIDER_GROQ, PROVIDER_GEMINI, PROVIDER_OPENAI, PROVIDER_LLAMACPP),
    "quality": (PROVIDER_OPENAI, PROVIDER_GEMINI, PROVIDER_GROQ, PROVIDER_LLAMACPP),
}

# Owns records of requests with no tenant. Same value as in platform and gateway.
PLATFORM_TENANT = 0
TOKENS_PER_PRICE = 1000  # prices are micro-INR per 1000 tokens
BREAKER_FAILURE_THRESHOLD = 5
BREAKER_RECOVERY_SECONDS = 30
PROVIDER_RPM_WINDOW = 60
RETRY_429_MAX = 1
RETRY_429_DEFAULT_WAIT = 2.0
RETRY_429_MAX_WAIT = 2.0  # when a provider asks for more, the next one answers sooner
PII_PLACEHOLDER = "[REDACTED]"
TRACE_PREVIEW_CHARS = 200


class Settings(BaseSettings):
    redis_url: str = "redis://localhost:6379/0"
    database_url: str = Field(min_length=1)
    internal_token: str = Field(min_length=1)
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    test_hooks: bool = False
    cache_enabled: bool = True
    # Applies after every meaningful word already matched exactly (see cache.py).
    cache_similarity_threshold: float = Field(0.6, ge=0, le=1)
    cache_ttl_seconds: int = Field(3600, gt=0)
    trace_retention_days: int = Field(90, gt=0)
    guardrails_enabled: bool = True
    default_provider: str = PROVIDER_OPENAI
    mock_provider_url: str = ""
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    openai_rpm_limit: int = 500
    gemini_rpm_limit: int = 360
    llamacpp_base_url: str = ""
    groq_rpm_limit: int = 30
    llamacpp_rpm_limit: int = 60
    otel_enabled: bool = False
    otel_endpoint: str = "http://localhost:4317"
    health_check_enabled: bool = True
    health_check_interval_seconds: int = 30

    model_config = {"env_prefix": "TOMATO_", "hide_input_in_errors": True}
