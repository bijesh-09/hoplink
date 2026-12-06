from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent  


class DBSettings(BaseSettings):
    database_password: str
    database_username: str = "postgres"
    database_hostname: str = "localhost"
    database_name: str = "hoplink"
    test_database_name: str = "hoplink_test"

    REDIS_URL: str = "redis://localhost:6379/0"
    CACHE_ENABLED: bool = True            # flip off to record k6 "cache off"
    CACHE_TTL_SECONDS: int = 3600
    NEGATIVE_CACHE_TTL_SECONDS: int = 60

    #this is depricated
    # class Config:
    #     env_file = BASE_DIR/".env"

    model_config = SettingsConfigDict(
        env_file=BASE_DIR/".env",
        env_file_encoding="utf-8",
        extra="ignore")

class Settings(DBSettings):
    SECRET_KEY: str
    CURSOR_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    BASE_URL: str = "http://localhost:8000"

db_settings = DBSettings()
settings = Settings()