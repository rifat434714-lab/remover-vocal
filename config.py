import os
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    DATABASE_URL: str = os.getenv("DATABASE_URL", "postgresql://vocal_user:vocal_password_secure_2026@localhost/vocal_remover")
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    SECRET_KEY: str = os.getenv("SECRET_KEY", "")  # MUST be set via Railway env var in production
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7 # 1 week
    RETENTION_HOURS: int = 24
    UPLOAD_DIR: str = "media/uploads"
    OUTPUT_DIR: str = "media/outputs"
    MAX_UPLOAD_SIZE: int = 50 * 1024 * 1024 # 50 MB

    class Config:
        env_file = ".env"

settings = Settings()

# Ensure directories exist
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
os.makedirs(settings.OUTPUT_DIR, exist_ok=True)
