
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
    # Generación de entrenos: prima la velocidad. Medido (nov 2026): 3.1-flash-lite sin
    # razonamiento da el primer texto en ~1 s y termina en ~4 s.
    GENAI_TRAINING_MODELS: str = "gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-3.7-flash,gemini-3.6-flash"
    # Si el modelo en curso no ha empezado a escribir en este tiempo, se lanza el siguiente en paralelo.
    GENAI_HEDGE_DELAY: float = 2.5
    # Un modelo que no da su primer texto en este tiempo se abandona del todo.
    GENAI_FIRST_TOKEN_TIMEOUT: float = 10.0
    ALGORITHM: str = "HS256"
    ACCES_TOKEN_EXPIRE_MINUTES: int = 60*24*365*10
    
    model_config = SettingsConfigDict(
        env_file = ".env",
        extra = "ignore"
    )
        
settings = Settings()