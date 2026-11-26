import logging

import httpx2

from google import genai
from google.genai import errors, types

from app.core.config import settings

logger = logging.getLogger(__name__)


client = genai.Client(api_key=settings.GOOGLE_GENAI_API_KEY)


async def _embed(text: str, task_type: str) -> list[float]:
    response = await client.aio.models.embed_content(
        model=settings.GENAI_EMBEDDING_MODEL,
        contents=text,
        config=types.EmbedContentConfig(task_type=task_type),
    )
    return response.embeddings[0].values


async def embed_document(text: str) -> list[float]:
    """Embedding para guardar una nota (lado documento del RAG)."""
    return await _embed(text, "RETRIEVAL_DOCUMENT")


async def embed_query(text: str) -> list[float]:
    """Embedding para la pregunta del entrenador (lado consulta del RAG)."""
    return await _embed(text, "RETRIEVAL_QUERY")


async def generate_answer(system_instruction: str, prompt: str) -> str:
    """Genera la respuesta final del RAG.

    Si el modelo principal está saturado o caído (errores 5xx), prueba con el de respaldo.
    """
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        temperature=0.2,
        # Por defecto el SDK reintenta 5 veces con esperas de hasta 60 s y sin timeout:
        # una petición HTTP no puede esperar tanto. Fallamos rápido y pasamos al respaldo.
        http_options=types.HttpOptions(
            timeout=30_000,  # ms por intento
            # Sin 429: reintentar una cuota agotada solo gasta más cuota.
            retry_options=types.HttpRetryOptions(
                attempts=2, initial_delay=1, max_delay=3,
                http_status_codes=[408, 500, 502, 503, 504],
            ),
        ),
    )
    models = [settings.GENAI_CHAT_MODEL] + [
        m.strip() for m in settings.GENAI_CHAT_FALLBACK_MODELS.split(",") if m.strip()
    ]

    for i, model in enumerate(models):
        try:
            response = await client.aio.models.generate_content(
                model=model, contents=prompt, config=config
            )
            return response.text or ""
        except (errors.ServerError, errors.ClientError, httpx2.TimeoutException) as exc:
            # 5xx = saturado, 429 = cuota agotada (suele ser por modelo),
            # 404 = modelo retirado o no disponible para esta clave, timeout.
            # Otros 4xx (petición mal formada, clave inválida...) no se arreglan cambiando de modelo.
            if isinstance(exc, errors.ClientError) and exc.code not in (404, 429):
                raise
            if i == len(models) - 1:
                raise
            logger.warning("Modelo %s no disponible, usando %s", model, models[i + 1])
    return ""
