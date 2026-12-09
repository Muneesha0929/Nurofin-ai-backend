try:
    from pydantic_settings import BaseSettings, SettingsConfigDict
except ImportError:
    from pydantic import BaseSettings

class Settings(BaseSettings):
    PROJECT_NAME: str = "Nurofin Executive AI"
    API_V1_STR: str = "/api/v1"
    SECRET_KEY: str = "a-very-secret-key-change-me-in-production"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 8 # 8 days
    
    POSTGRES_SERVER: str = "localhost"
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "qwerty"
    POSTGRES_DB: str = "nurofin_db"
    POSTGRES_PORT: str = "5432"
    
    GOOGLE_CLIENT_ID: str = "YOUR_GOOGLE_CLIENT_ID"
    GOOGLE_CLIENT_SECRET: str = "YOUR_GOOGLE_CLIENT_SECRET"
    GOOGLE_PROJECT_ID: str = "YOUR_PROJECT_ID"
    
    OUTLOOK_CLIENT_ID: str = "YOUR_OUTLOOK_CLIENT_ID"
    OUTLOOK_CLIENT_SECRET: str = "YOUR_OUTLOOK_CLIENT_SECRET"
    
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_REGION: str = "us-east-1"
    AWS_S3_BUCKET_NAME: str = ""
    
    DATABASE_URL: str | None = None

    # Build-Track "Report a problem" integration. Empty secret = the intake endpoint answers 503.
    # Same value as COS_INTEGRATION_SECRET on the Build-Track backend.
    BUILDTRACK_INTEGRATION_SECRET: str = ""
    # CoS project that Build-Track issues land in. Empty = first project whose name looks like "Build-Track".
    BUILDTRACK_ISSUE_PROJECT_ID: str = ""

    # Runway (CEO-only cash forecast). Empty = every account with the "ceo" role.
    RUNWAY_ALLOWED_EMAILS: str = ""
    # Local testing only: pretend today is this date (YYYY-MM-DD). Never set in production.
    RUNWAY_TODAY: str = ""
    # Local testing only: pretend today is this date for priority pop-ups and shifted deadlines. Never set in production.
    COS_TODAY: str = ""

    # Chief of Staff 2.0
    # Everyone sees everyone's tasks (small team). Private tasks stay private. Editing rules don't change.
    COS_OPEN_TEAM: bool = True
    # Sign-ins from /api/v2/auth/login last this many days and can be ended (sign out, password change).
    COS_SESSION_DAYS: int = 30
    # Accept the old app's tokens (no session id, can't be revoked) on /api/v2 while both apps run.
    COS_ACCEPT_V1_TOKENS: bool = True

    @property
    def SQLALCHEMY_DATABASE_URI(self) -> str:
        import os
        from dotenv import dotenv_values

        # Priority 1: DATABASE_URL (Render, Heroku, managed databases)
        # Force read from .env file to override any lingering system environment variables
        env_dict = dotenv_values(".env")
        database_url = (env_dict.get("DATABASE_URL") or self.DATABASE_URL or "").strip()
        
        if database_url:
            if database_url.startswith("postgres://"):
                database_url = "postgresql+psycopg://" + database_url[len("postgres://"):]
            elif database_url.startswith("postgresql://"):
                database_url = "postgresql+psycopg://" + database_url[len("postgresql://"):]
            return database_url

        # Priority 2: USE_SQLITE (local development / demo mode)
        if os.getenv("USE_SQLITE", "").lower() in ("true", "1"):
            return "sqlite+aiosqlite:///./nurofin_db.db"

        # Priority 3: POSTGRES_* environment variables
        if self.POSTGRES_SERVER and self.POSTGRES_USER and self.POSTGRES_PASSWORD and self.POSTGRES_DB and self.POSTGRES_PORT:
            return f"postgresql+psycopg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

        # Priority 4: No database configuration found
        raise ValueError(
            "No database configuration found. Set one of: "
            "DATABASE_URL (preferred), USE_SQLITE=true, "
            "or POSTGRES_SERVER/POSTGRES_PORT/POSTGRES_USER/POSTGRES_PASSWORD/POSTGRES_DB."
        )

    try:
        model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")
    except NameError:
        class Config:
            env_file = ".env"
            case_sensitive = True
            extra = "ignore"

settings = Settings()

