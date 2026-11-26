
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):   
    PROJECT_NAME: str = "AsistenciaCVLR"
    DATABASE_URL: str
    SECRET_KEY: str
    GOOGLE_GENAI_API_KEY: str
    GENAI_EMBEDDING_MODEL: str = "gemini-embedding-2"
    GENAI_CHAT_MODEL: str = "gemini-3.8-flash"
    # Modelos de respaldo, separados por comas, en orden de preferencia.
    GENAI_CHAT_FALLBACK_MODELS: str = "gemini-3.7-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite"
    RAG_TOP_K: int = 8
    ALGORITHM: str = "HS256"
    ACCES_TOKEN_EXPIRE_MINUTES: int = 60*24*365*10
    
    model_config = SettingsConfigDict(
        env_file = ".env",
        extra = "ignore"
    )
        
settings = Settings()