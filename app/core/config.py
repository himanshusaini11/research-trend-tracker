from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.params"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # -------------------------------------------------------------------------
    # App
    # -------------------------------------------------------------------------
    app_env: Literal["development", "staging", "production"] = "development"
    app_name: str = "Research Trend Tracker"
    debug: bool = False

    # -------------------------------------------------------------------------
    # PostgreSQL
    # -------------------------------------------------------------------------
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "rtt"
    postgres_password: str = Field(
        ..., min_length=1, description="PostgreSQL password — required, never blank"
    )
    postgres_db: str = "rtt"

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def postgres_dsn_sync(self) -> str:
        """Sync DSN for Alembic migrations."""
        return (
            f"postgresql+psycopg2://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    # -------------------------------------------------------------------------
    # Redis
    # -------------------------------------------------------------------------
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_password: str | None = None
    redis_db: int = 0

    @property
    def redis_dsn(self) -> str:
        auth = f":{self.redis_password}@" if self.redis_password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/{self.redis_db}"

    # -------------------------------------------------------------------------
    # JWT
    # -------------------------------------------------------------------------
    jwt_secret: str = Field(
        ..., min_length=1, description="JWT signing secret — required, never blank"
    )
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60

    # -------------------------------------------------------------------------
    # Passwords and failed logins
    # -------------------------------------------------------------------------
    password_min_length: int = 12  # characters, checked when registering only
    password_max_bytes: int = Field(default=72, le=72, description="bcrypt reads no more than 72")
    login_max_failures: int = 5       # per email, before the block
    login_window_seconds: int = 900   # from the first failure to the end of the block
    # A login calls Redis twice. Each call gets this long, and past it the login answers
    # 503. Two of them stay below the 2 s in which a Redis that is down must be reported.
    login_redis_timeout_seconds: float = 0.75

    # -------------------------------------------------------------------------
    # API keys (alternative auth)
    # -------------------------------------------------------------------------
    api_key_header: str = "X-API-Key"

    # -------------------------------------------------------------------------
    # Ollama / LLM
    # -------------------------------------------------------------------------
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = Field(..., description="Ollama model — set in .env.params")
    ollama_predict_model: str = Field(..., description="Ollama model for prediction endpoints — set in .env.params")
    ollama_simulation_model: str = Field(..., description="Ollama model for ARIS simulation agents — set in .env.params")
    ollama_extraction_model: str = Field(..., description="Ollama model for entity extraction (graph building) — set in .env.params")
    ollama_request_timeout_seconds: int = 120
    ollama_predict_timeout_seconds: int = 300  # prediction prompts are larger — need more time
    predict_top_signals: int = 20              # top N signals fed to prediction synthesizer

    # -------------------------------------------------------------------------
    # Embeddings / RAG
    # -------------------------------------------------------------------------
    embed_model: str = "mxbai-embed-large"
    embed_batch_size: int = 32
    rag_top_k: int = 5
    rag_min_score: float = 0.7

    # -------------------------------------------------------------------------
    # arXiv ingestion
    # -------------------------------------------------------------------------
    arxiv_categories: list[str] = Field(
        default=["cs.AI", "cs.LG", "cs.CL", "cs.CV", "cs.NE", "stat.ML", "cs.IR", "eess.SP", "eess.IV"],
        description="arXiv category filters for ingestion",
    )
    arxiv_max_results_per_fetch: int = 1000
    arxiv_fetch_delay_seconds: float = 3.0  # respect arXiv rate limits

    # -------------------------------------------------------------------------
    # Semantic Scholar API
    # -------------------------------------------------------------------------
    semantic_scholar_api_key: str | None = Field(
        default=None, description="Optional — raises rate limit from 100 to 1000 req/5 min"
    )
    semantic_scholar_base_url: str = "https://api.semanticscholar.org/graph/v1"
    semantic_scholar_fetch_delay_seconds: float = 3.0  # ~100 req/5 min = 1 req/3s

    # -------------------------------------------------------------------------
    # LLM extraction backend
    # -------------------------------------------------------------------------
    extraction_backend: str = "ollama"  # ollama | anthropic-haiku | anthropic-sonnet
    anthropic_api_key: str | None = None
    anthropic_batch_poll_interval_seconds: int = 30

    # -------------------------------------------------------------------------
    # Graph analysis
    # -------------------------------------------------------------------------
    graph_top_n_concepts: int = 200
    graph_centrality_k_samples: int = 200

    # -------------------------------------------------------------------------
    # Rate limiting (Token Bucket via Redis)
    # -------------------------------------------------------------------------
    rate_limit_requests: int = 60       # tokens per window
    rate_limit_window_seconds: int = 60  # refill window
    rate_limit_burst: int = 10          # max burst above steady rate

    # -------------------------------------------------------------------------
    # User paper uploads (Feature 4)
    # -------------------------------------------------------------------------
    upload_dir: str = "/app/uploads"
    max_upload_size_mb: int = 20
    max_user_storage_mb: int = 100
    max_user_files: int = 10
    max_user_lifetime_uploads: int = 30
    user_data_expiry_days: int = 30
    storage_backend: str = "local"  # 'local' | 's3' (future)


settings = Settings()  # type: ignore[call-arg]
