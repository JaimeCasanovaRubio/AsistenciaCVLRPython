import asyncio
import logging
import time
from collections.abc import AsyncIterator

import httpx2

from google import genai
from google.genai import errors, types

from app.core.config import settings

logger = logging.getLogger(__name__)


client = genai.Client(api_key=settings.GOOGLE_GENAI_API_KEY)

# Errores por los que tiene sentido probar con otro modelo.
_RECOVERABLE = (errors.ServerError, errors.ClientError, httpx2.TimeoutException, asyncio.TimeoutError)

# Cada modelo acepta una configuración de razonamiento distinta (las demás dan 400).
# Menos razonamiento = la respuesta empieza antes.
_FAST_THINKING: dict[str, types.ThinkingConfig] = {
    "gemini-3.1-flash-lite": types.ThinkingConfig(thinking_budget=0),
    "gemini-3.5-flash-lite": types.ThinkingConfig(thinking_level="LOW"),
    "gemini-3.7-flash": types.ThinkingConfig(thinking_level="LOW"),
    "gemini-3.8-flash": types.ThinkingConfig(thinking_level="LOW"),
}


def _split_models(value: str) -> list[str]:
    return [m.strip() for m in value.split(",") if m.strip()]


def chat_models() -> list[str]:
    return [settings.GENAI_CHAT_MODEL] + _split_models(settings.GENAI_CHAT_FALLBACK_MODELS)


def training_models() -> list[str]:
    return _split_models(settings.GENAI_TRAINING_MODELS)


def _http_options(timeout_ms: int, attempts: int) -> types.HttpOptions:
    # Por defecto el SDK reintenta 5 veces con esperas de hasta 60 s y sin timeout:
    # una petición HTTP no puede esperar tanto. Fallamos rápido y pasamos al respaldo.
    return types.HttpOptions(
        timeout=timeout_ms,
        # Sin 429: reintentar una cuota agotada solo gasta más cuota.
        retry_options=types.HttpRetryOptions(
            attempts=attempts, initial_delay=1, max_delay=3,
            http_status_codes=[408, 500, 502, 503, 504],
        ),
    )


# Modelos apartados temporalmente (cuota agotada o retirados): modelo -> instante en que vuelven.
# Así no se pierde una petición entera preguntando a un modelo que ya sabemos que dirá que no.
_cooldown: dict[str, float] = {}
_MAX_COOLDOWN = 3600.0  # aunque Google diga "vuelve en 17 h", se reintenta cada hora


def _retry_delay(exc: errors.APIError) -> float:
    """Segundos que pide esperar Google en un 429 (RetryInfo.retryDelay), o 60 por defecto."""
    details = (exc.details or {}).get("error", {}).get("details", []) if isinstance(exc.details, dict) else []
    for d in details:
        if d.get("@type", "").endswith("RetryInfo"):
            try:
                return float(str(d.get("retryDelay", "60s")).rstrip("s"))
            except ValueError:
                break
    return 60.0


def _available(models: list[str]) -> list[str]:
    """Modelos que no están en cooldown. Si lo están todos, se prueban todos igualmente."""
    now = time.monotonic()
    ready = [m for m in models if _cooldown.get(m, 0) <= now]
    return ready or models


def _check_recoverable(exc: Exception, model: str, models: list[str], i: int) -> None:
    """Relanza el error si no merece la pena probar el siguiente modelo."""
    # 5xx = saturado, 429 = cuota agotada (suele ser por modelo),
    # 404 = modelo retirado o no disponible para esta clave, timeout.
    # Otros 4xx (petición mal formada, clave inválida...) no se arreglan cambiando de modelo.
    if isinstance(exc, errors.ClientError):
        if exc.code not in (404, 429):
            raise exc
        delay = _MAX_COOLDOWN if exc.code == 404 else min(_retry_delay(exc), _MAX_COOLDOWN)
        _cooldown[model] = time.monotonic() + delay
        logger.warning("Modelo %s apartado %.0f s (%s)", model, delay, exc.code)
    if i == len(models) - 1:
        raise exc
    reason = getattr(exc, "code", None) or type(exc).__name__
    logger.warning("Modelo %s no disponible (%s), usando %s", model, reason, models[i + 1])


# ---------------------------------------------------------------- embeddings

async def _embed(text: str, task_type: str) -> list[float]:
    response = await client.aio.models.embed_content(
        model=settings.GENAI_EMBEDDING_MODEL,
        contents=text,
        config=types.EmbedContentConfig(task_type=task_type),
    )
    return response.embeddings[0].values


async def embed_document(text: str) -> list[float]:
    """Embedding para guardar un texto (lado documento del RAG)."""
    return await _embed(text, "RETRIEVAL_DOCUMENT")


# El plan gratuito limita los embeddings a 30.000 tokens/minuto. Lotes de ~10.000 tokens
# (≈ 3,5 caracteres por token en español) y, si aun así salta el 429, se espera lo que diga Google.
_EMBED_BATCH_CHARS = 35_000
_EMBED_MAX_WAITS = 8


def _embed_batches(texts: list[str]) -> list[list[str]]:
    batches: list[list[str]] = [[]]
    size = 0
    for text in texts:
        if batches[-1] and (size + len(text) > _EMBED_BATCH_CHARS or len(batches[-1]) >= 100):
            batches.append([])
            size = 0
        batches[-1].append(text)
        size += len(text)
    return batches if batches[0] else []


async def embed_documents(texts: list[str]) -> list[list[float]]:
    """Embeddings de muchos textos (trozos del manual) respetando el límite por minuto.

    Puede tardar minutos con un documento grande: úsese solo al subir, nunca al generar.
    """
    out: list[list[float]] = []
    for batch in _embed_batches(texts):
        for attempt in range(_EMBED_MAX_WAITS + 1):
            try:
                response = await client.aio.models.embed_content(
                    model=settings.GENAI_EMBEDDING_MODEL,
                    # Cada texto en su propio Content: con una lista de str, gemini-embedding-2
                    # los junta y devuelve UN solo embedding para todo el lote.
                    contents=[types.Content(parts=[types.Part(text=t)]) for t in batch],
                    config=types.EmbedContentConfig(task_type="RETRIEVAL_DOCUMENT"),
                )
                break
            except errors.ClientError as exc:
                if exc.code != 429 or attempt == _EMBED_MAX_WAITS:
                    raise
                delay = min(_retry_delay(exc), 65.0) + 1
                logger.info("Límite de embeddings por minuto: espero %.0f s", delay)
                await asyncio.sleep(delay)
        if len(response.embeddings) != len(batch):
            raise RuntimeError(f"Se pidieron {len(batch)} embeddings y llegaron {len(response.embeddings)}")
        out.extend(e.values for e in response.embeddings)
    return out


async def embed_query(text: str) -> list[float]:
    """Embedding para la pregunta del entrenador (lado consulta del RAG)."""
    return await _embed(text, "RETRIEVAL_QUERY")


# ---------------------------------------------------------------- generación

async def _generate(contents, config: types.GenerateContentConfig, models: list[str]):
    """generate_content probando los modelos en orden hasta que uno responda."""
    models = _available(models)
    for i, model in enumerate(models):
        try:
            return await client.aio.models.generate_content(
                model=model, contents=contents, config=config
            )
        except _RECOVERABLE as exc:
            _check_recoverable(exc, model, models, i)
    raise RuntimeError("Sin modelos configurados")


async def generate_answer(system_instruction: str, prompt: str) -> str:
    """Genera la respuesta final del RAG de notas."""
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        temperature=0.2,
        http_options=_http_options(timeout_ms=30_000, attempts=2),
    )
    response = await _generate(prompt, config, chat_models())
    return response.text or ""


async def generate_structured(system_instruction: str, contents, schema, max_output_tokens: int = 8192):
    """Genera una respuesta JSON validada contra `schema` (lectura de fotos)."""
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        temperature=0.1,
        max_output_tokens=max_output_tokens,
        response_mime_type="application/json",
        response_schema=schema,
        http_options=_http_options(timeout_ms=60_000, attempts=2),
    )
    response = await _generate(contents, config, chat_models())
    return response.parsed


async def generate_text(system_instruction: str, contents, max_output_tokens: int = 32_000) -> str:
    """Texto largo sin prisa (transcribir un PDF escaneado)."""
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        temperature=0.0,
        max_output_tokens=max_output_tokens,
        http_options=_http_options(timeout_ms=180_000, attempts=2),
    )
    response = await _generate(contents, config, chat_models())
    return response.text or ""


async def _first_chunk(model: str, system_instruction: str, prompt: str, max_output_tokens: int):
    """Abre el stream de `model` y espera a su primer trozo de texto (con límite de tiempo)."""
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        temperature=0.4,
        max_output_tokens=max_output_tokens,
        thinking_config=_FAST_THINKING.get(model),
        # Sin reintentos dentro del mismo modelo: es más rápido saltar al siguiente.
        http_options=_http_options(timeout_ms=60_000, attempts=1),
    )
    stream = None
    try:
        async with asyncio.timeout(settings.GENAI_FIRST_TOKEN_TIMEOUT):
            stream = await client.aio.models.generate_content_stream(
                model=model, contents=prompt, config=config
            )
            first = ""
            try:
                while not first:  # algunos trozos iniciales vienen vacíos
                    first = (await anext(stream)).text or ""
            except StopAsyncIteration:
                pass
        return stream, first
    except BaseException:  # también si se cancela porque otro modelo ganó la carrera
        if stream is not None:
            await stream.aclose()
        raise


def _note_failure(model: str, exc: BaseException) -> None:
    """Registra el fallo de un modelo y lo aparta un tiempo si no tiene cuota o no existe."""
    if isinstance(exc, errors.ClientError) and exc.code in (404, 429):
        delay = _MAX_COOLDOWN if exc.code == 404 else min(_retry_delay(exc), _MAX_COOLDOWN)
        _cooldown[model] = time.monotonic() + delay
        logger.warning("Modelo %s apartado %.0f s (%s)", model, delay, exc.code)
    else:
        reason = getattr(exc, "code", None) or type(exc).__name__
        logger.warning("Modelo %s no disponible (%s)", model, reason)


async def open_fast_stream(
    system_instruction: str, prompt: str, max_output_tokens: int = 2000
) -> AsyncIterator[str]:
    """Abre un stream de texto con el modelo que antes empiece a responder.

    Petición escalonada: se lanza el primer modelo y, si en GENAI_HEDGE_DELAY segundos no
    ha empezado a escribir (o falla), se lanza el siguiente EN PARALELO. Gana el primero que
    dé texto y el resto se cancela. Así un modelo saturado o en cola no suma su espera a la
    del siguiente; la cuota extra solo se gasta cuando el principal va lento.

    No devuelve el iterador hasta tener el primer trozo de texto: si ningún modelo responde,
    el error salta aquí (y la ruta puede devolver un 503 limpio) en vez de a mitad del stream.
    """
    queue = _available(training_models())
    if not queue:
        raise RuntimeError("Sin modelos configurados")
    tasks: dict[asyncio.Task, str] = {}
    pending: set[asyncio.Task] = set()
    winner: asyncio.Task | None = None
    last_exc: BaseException | None = None

    def launch() -> None:
        model = queue.pop(0)
        task = asyncio.create_task(_first_chunk(model, system_instruction, prompt, max_output_tokens))
        tasks[task] = model
        pending.add(task)

    launch()
    try:
        while pending:
            done, _ = await asyncio.wait(
                pending,
                timeout=settings.GENAI_HEDGE_DELAY if queue else None,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                logger.info("Ningún modelo ha empezado aún; lanzo también %s", queue[0])
                launch()
                continue
            for task in done:
                pending.discard(task)
                if task.exception() is None:
                    winner = task
                    break
                last_exc = task.exception()
                _note_failure(tasks[task], last_exc)
                if queue:  # el hueco que deja el que ha fallado lo ocupa el siguiente
                    launch()
            if winner:
                break
    finally:
        for task in pending:
            task.cancel()
        # Espera a que los cancelados cierren su conexión; y cierra los que terminaron
        # bien a la vez que el ganador pero llegaron tarde.
        await asyncio.gather(*pending, return_exceptions=True)
        for task in tasks:
            if task is not winner and task.done() and not task.cancelled() and task.exception() is None:
                await task.result()[0].aclose()

    if winner is None:
        raise last_exc or RuntimeError("Ningún modelo respondió")
    if tasks[winner] != training_models()[0]:
        logger.info("Ha respondido %s", tasks[winner])
    stream, first = winner.result()

    async def _rest() -> AsyncIterator[str]:
        if first:
            yield first
        async for chunk in stream:
            if chunk.text:
                yield chunk.text

    return _rest()
