"""Módulo de entrenos: manual del club, ejercicios escaneados con la cámara y generación de sesiones.

Todo el trabajo lento (leer fotos, trocear el PDF, calcular embeddings) se hace al subir.
Al generar solo hay una búsqueda vectorial y un modelo rápido en streaming.
"""
import asyncio
import io
import json
import logging
import re
from typing import List

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from google.genai import errors as genai_errors
from google.genai import types
from pypdf import PdfReader
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, verify_team_coach
from app.db.session import get_db
from app.ia.client import (
    embed_documents,
    embed_query,
    generate_structured,
    generate_text,
    open_fast_stream,
)
from app.models.entities import (
    Attendance,
    AttendanceStatus,
    ManualChunk,
    Note,
    Player,
    TrainingExercise,
    User,
)
from app.schemas.schemas import (
    ExerciseCreate,
    ExerciseResponse,
    ManualSource,
    ScanResponse,
    TrainingRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Entrenos"])

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}
CHUNK_CHARS = 2200  # una página de ejercicio del manual cabe entera

# Cuánto contexto entra en el prompt de generación: poco = respuesta más rápida.
TOP_EXERCISES = 6
TOP_MANUAL = 5
TOP_NOTES = 4


def ai_http_error(exc: Exception) -> HTTPException:
    """Traduce un fallo de Gemini a la respuesta HTTP adecuada."""
    if isinstance(exc, (genai_errors.ServerError, genai_errors.ClientError)) and exc.code in (429, 503):
        logger.warning("Servicio de IA saturado (%s): %s", exc.code, exc.message)
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="El servicio de IA está saturado. Inténtalo de nuevo en unos segundos.",
            headers={"Retry-After": "30"},
        )
    if isinstance(exc, TimeoutError):
        logger.warning("Ningún modelo de IA respondió a tiempo")
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="La IA está tardando demasiado. Inténtalo de nuevo en unos segundos.",
            headers={"Retry-After": "15"},
        )
    logger.error("Error del servicio de IA", exc_info=exc)
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="No se pudo contactar con el servicio de IA",
    )


def _exercise_text(e: TrainingExercise | ExerciseCreate) -> str:
    """Texto con el que se calcula el embedding de un ejercicio."""
    parts = [e.title, e.objective or "", e.description, f"Material: {e.material}" if e.material else ""]
    return "\n".join(p for p in parts if p)


# ================================================================ manual (PDF)

def _pdf_pages(data: bytes) -> list[str]:
    reader = PdfReader(io.BytesIO(data))
    return _strip_headers([(page.extract_text() or "").strip() for page in reader.pages])


def _strip_headers(pages: list[str]) -> list[str]:
    """Quita cabeceras y pies de página: líneas que se repiten en muchas páginas
    (ignorando los números, que suelen ser el número de página). Solo meten ruido en la búsqueda."""
    if len(pages) < 5:
        return pages

    def key(line: str) -> str:
        return re.sub(r"\d+", "", line).strip().lower()

    counts: dict[str, int] = {}
    for page in pages:
        for k in {key(line) for line in page.splitlines() if key(line)}:
            counts[k] = counts.get(k, 0) + 1
    repeated = {k for k, n in counts.items() if n >= len(pages) * 0.3}
    return [
        "\n".join(line for line in page.splitlines() if key(line) not in repeated).strip()
        for page in pages
    ]


TRANSCRIBE_INSTRUCTION = """\
Transcribe el documento completo, en español, sin resumir ni omitir nada.
Antes del texto de cada página escribe una línea exactamente así: [[PAGINA n]]
Describe brevemente en texto los esquemas o dibujos de ejercicios (posiciones, recorridos, material).
"""


async def _transcribe_scanned_pdf(data: bytes) -> list[str]:
    """PDF escaneado (sin texto seleccionable): lo lee Gemini."""
    text = await generate_text(
        TRANSCRIBE_INSTRUCTION,
        [types.Part.from_bytes(data=data, mime_type="application/pdf"), "Transcribe este manual."],
    )
    pages = re.split(r"^\[\[PAGINA \d+\]\]\s*$", text, flags=re.MULTILINE)
    return [p.strip() for p in pages if p.strip()] or [text.strip()]


def _is_index(text: str) -> bool:
    """Índice / tabla de contenidos: casi todas las líneas acaban en un número de página.
    Menciona todos los temas, así que siempre ganaría la búsqueda sin aportar contenido."""
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 5:
        return False
    numbered = sum(bool(re.search(r"(\.{2,}|\s)\d{1,3}\s*$", line)) for line in lines)
    return numbered / len(lines) > 0.6


def _chunk_pages(pages: list[str]) -> list[tuple[int, str]]:
    """Trozos de ~CHUNK_CHARS respetando párrafos. Devuelve (página inicial, texto).

    Cada página empieza trozo nuevo (salvo páginas casi vacías): en los manuales
    de ejercicios suele ser un ejercicio por página, y así no se mezclan dos en un trozo.
    """
    chunks: list[tuple[int, str]] = []
    current, current_page = "", 1
    for page_no, page in enumerate(pages, start=1):
        if len(current) >= 150:  # solo se juntan páginas casi vacías (portadillas)
            chunks.append((current_page, current))
            current = ""
        for para in re.split(r"\n\s*\n", page):
            para = re.sub(r"[ \t]+", " ", para).strip()
            if not para:
                continue
            # Párrafo gigante: se corta en seco.
            pieces = [para[i:i + CHUNK_CHARS] for i in range(0, len(para), CHUNK_CHARS)]
            for piece in pieces:
                if current and len(current) + len(piece) + 2 > CHUNK_CHARS:
                    chunks.append((current_page, current))
                    current = ""
                if not current:
                    current_page = page_no
                current = f"{current}\n\n{piece}" if current else piece
    if current:
        chunks.append((current_page, current))
    return [(page, text) for page, text in chunks if not _is_index(text)]


@router.post("/trainings/manual", response_model=ManualSource, status_code=status.HTTP_201_CREATED)
async def upload_manual(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Sube el manual del club (PDF). Si ya había uno con el mismo nombre, lo sustituye."""
    filename = (file.filename or "manual.pdf").strip()[:255]
    if not (file.content_type == "application/pdf" or filename.lower().endswith(".pdf")):
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "El manual debe ser un PDF")
    data = await file.read()
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "El PDF no puede pasar de 20 MB")

    try:
        pages = await asyncio.to_thread(_pdf_pages, data)
    except Exception:
        logger.exception("PDF ilegible")
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "No se ha podido leer el PDF")

    # Casi sin texto por página = PDF escaneado: que lo transcriba la IA.
    if sum(len(p) for p in pages) < 100 * max(len(pages), 1):
        try:
            pages = await _transcribe_scanned_pdf(data)
        except Exception as exc:
            raise ai_http_error(exc)

    chunks = _chunk_pages(pages)
    if not chunks:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "El PDF no contiene texto")

    try:
        embeddings = await embed_documents([text for _, text in chunks])
    except Exception as exc:
        raise ai_http_error(exc)

    await db.execute(delete(ManualChunk).where(ManualChunk.source == filename))
    db.add_all(
        ManualChunk(source=filename, position=i, page=page, content=text, embedding=emb)
        for i, ((page, text), emb) in enumerate(zip(chunks, embeddings, strict=True))
    )
    await db.commit()

    uploaded_at = (
        await db.execute(select(func.max(ManualChunk.created_at)).where(ManualChunk.source == filename))
    ).scalar_one()
    return ManualSource(source=filename, chunks=len(chunks), uploaded_at=uploaded_at)


@router.get("/trainings/manual", response_model=List[ManualSource])
async def list_manuals(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(ManualChunk.source, func.count(), func.max(ManualChunk.created_at))
            .group_by(ManualChunk.source)
            .order_by(ManualChunk.source)
        )
    ).all()
    return [ManualSource(source=s, chunks=n, uploaded_at=t) for s, n, t in rows]


@router.delete("/trainings/manual/{source}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_manual(
    source: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(delete(ManualChunk).where(ManualChunk.source == source))
    if result.rowcount == 0:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Manual no encontrado")
    await db.commit()


# ================================================================ fotos → ejercicios

SCAN_INSTRUCTION = """\
Eres un asistente para entrenadores de un club de vóley playa. Te pasan la foto de un entreno:
una hoja de planificación (impresa o a mano) o una pizarra con ejercicios dibujados.
Extrae CADA ejercicio que aparezca como un elemento de la lista, en español:
- title: nombre corto del ejercicio (invéntalo si no lo tiene, descriptivo).
- objective: qué trabaja (técnica, táctica, físico...), si se deduce.
- duration_min: minutos, solo si aparecen.
- material: balones, conos, red, cuerdas..., si aparece o se ve en el dibujo.
- description: cómo se hace, con detalle suficiente para repetirlo sin la foto. Si es un
  dibujo, describe posiciones, desplazamientos, rotaciones y reglas que se entiendan.
No inventes datos que no estén en la imagen. Si no hay ningún ejercicio, devuelve la lista vacía.
"""


@router.post("/trainings/scan", response_model=ScanResponse)
async def scan_training_photo(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    """Lee una foto y devuelve los ejercicios que contiene. NO guarda nada: el entrenador
    revisa y corrige lo extraído y después lo guarda con POST /trainings/exercises."""
    mime = (file.content_type or "").lower()
    if mime not in IMAGE_TYPES:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "La foto debe ser JPEG, PNG, WebP o HEIC")
    data = await file.read()
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "La foto no puede pasar de 10 MB")

    try:
        parsed = await generate_structured(
            SCAN_INSTRUCTION,
            [types.Part.from_bytes(data=data, mime_type=mime), "Extrae los ejercicios de esta foto."],
            ScanResponse,
        )
    except Exception as exc:
        raise ai_http_error(exc)

    if not parsed or not parsed.exercises:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "No se ha encontrado ningún ejercicio en la foto. Prueba con más luz o más cerca.",
        )
    return parsed


@router.post("/trainings/exercises", response_model=List[ExerciseResponse], status_code=status.HTTP_201_CREATED)
async def create_exercises(
    exercises: List[ExerciseCreate],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Guarda uno o varios ejercicios (normalmente los de una foto ya revisados)."""
    if not exercises:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "No hay ejercicios que guardar")
    if len(exercises) > 30:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Máximo 30 ejercicios por vez")

    # Si Gemini falla se guardan sin embedding; scripts/backfill_embeddings.py los completa.
    try:
        embeddings = await embed_documents([_exercise_text(e) for e in exercises])
    except Exception:
        logger.exception("No se pudieron generar los embeddings de los ejercicios")
        embeddings = [None] * len(exercises)

    rows = [
        TrainingExercise(**e.model_dump(), created_by=current_user.id, embedding=emb)
        for e, emb in zip(exercises, embeddings, strict=True)
    ]
    db.add_all(rows)
    await db.commit()
    return rows


@router.get("/trainings/exercises", response_model=List[ExerciseResponse])
async def list_exercises(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(TrainingExercise).order_by(TrainingExercise.created_at.desc()).limit(300)
    )
    return result.scalars().all()


@router.delete("/trainings/exercises/{exercise_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_exercise(
    exercise_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(delete(TrainingExercise).where(TrainingExercise.id == exercise_id))
    if result.rowcount == 0:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ejercicio no encontrado")
    await db.commit()


# ================================================================ generación de sesiones

GENERATE_INSTRUCTION = """\
Eres un entrenador experto de vóley playa que diseña sesiones para un club (equipos de 2 jugadores,
pista de arena de 8x8 m por lado). Ten en cuenta arena, viento y sol al plantear los ejercicios.
Responde en español, en Markdown, con este formato y nada más:

## <título de la sesión>
**Duración:** N min · **Objetivo:** ...

### 1. <nombre del bloque> (N min)
- Qué se hace, organización (grupos, espacio) y consignas clave, en 2-4 viñetas cortas.
- _Fuente: ..._

Reglas:
- Calentamiento al principio y vuelta a la calma al final. Las duraciones suman exactamente la duración pedida.
- Usa preferentemente los EJERCICIOS DEL CLUB y el MANUAL del contexto, adaptándolos a la petición.
  En "Fuente" indica «ejercicio del club: <título>» o «manual, p. N». Si un bloque es propuesta tuya, pon «propuesta».
- Ajusta parejas, grupos y rotaciones al número de jugadores que suele venir.
- Ten en cuenta las notas de los entrenadores si son relevantes (sin señalar a menores de forma negativa).
- Sé concreto y breve: nada de introducciones ni despedidas.
"""


async def _team_context(db: AsyncSession, team_id: str) -> str:
    """Plantilla y asistencia media de los últimos entrenos (para dimensionar grupos)."""
    n_players = (
        await db.execute(select(func.count()).select_from(Player).where(Player.team_id == team_id))
    ).scalar_one()

    present = (Attendance.status.in_([AttendanceStatus.asistido, AttendanceStatus.retraso]))
    per_date = (
        await db.execute(
            select(Attendance.date, func.count().filter(present))
            .join(Player, Attendance.player_id == Player.id)
            .where(Player.team_id == team_id)
            .group_by(Attendance.date)
            .order_by(Attendance.date.desc())
            .limit(6)
        )
    ).all()
    if per_date:
        avg = round(sum(c for _, c in per_date) / len(per_date))
        return f"Plantilla: {n_players} jugadores. En los últimos {len(per_date)} entrenos vinieron de media {avg}."
    return f"Plantilla: {n_players} jugadores. Sin datos de asistencia."


@router.post("/teams/{team_id}/trainings/generate")
async def generate_training(
    team_id: str,
    data: TrainingRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Genera una sesión de entreno en streaming (NDJSON, una línea JSON por evento):
    {"type":"sources",...} → {"type":"text","text":...}* → {"type":"done"} | {"type":"error",...}
    """
    # El embedding (llamada a Gemini) arranca ya y corre mientras se consulta la BD,
    # que no depende de él: ahorra ~350 ms. Si no hay permiso, se cancela.
    emb_task = asyncio.create_task(embed_query(data.request))
    try:
        team = await verify_team_coach(team_id, current_user.id, db)
        team_ctx = await _team_context(db, team_id)
    except BaseException:
        emb_task.cancel()
        raise
    try:
        q_emb = await emb_task
    except (genai_errors.APIError, TimeoutError) as exc:
        raise ai_http_error(exc)

    ex_dist = TrainingExercise.embedding.cosine_distance(q_emb)
    exercises = (
        await db.execute(
            select(TrainingExercise)
            .where(TrainingExercise.embedding.is_not(None))
            .order_by(ex_dist)
            .limit(TOP_EXERCISES)
        )
    ).scalars().all()

    man_dist = ManualChunk.embedding.cosine_distance(q_emb)
    manual = (
        await db.execute(
            select(ManualChunk)
            .where(ManualChunk.embedding.is_not(None))
            .order_by(man_dist)
            .limit(TOP_MANUAL)
        )
    ).scalars().all()

    note_dist = Note.embedding.cosine_distance(q_emb)
    notes = (
        await db.execute(
            select(Note, Player.name)
            .join(Player, Note.player_id == Player.id)
            .where(Player.team_id == team_id, Note.embedding.is_not(None))
            .order_by(note_dist)
            .limit(TOP_NOTES)
        )
    ).all()

    ex_ctx = "\n\n".join(
        f"- {e.title}"
        + (f" ({e.duration_min} min)" if e.duration_min else "")
        + (f"\n  Objetivo: {e.objective}" if e.objective else "")
        + (f"\n  Material: {e.material}" if e.material else "")
        + f"\n  {e.description[:800]}"
        for e in exercises
    ) or "No hay ejercicios guardados."
    man_ctx = "\n\n".join(
        f"[{c.source}, p. {c.page}]\n{c.content[:2200]}" for c in manual
    ) or "No hay manual subido."
    notes_ctx = "\n".join(
        f"- [{n.created_at:%Y-%m-%d}] {name}: {n.content}" for n, name in notes
    ) or "Sin notas."

    prompt = (
        f"EQUIPO: {team.name}. {team_ctx}\n\n"
        f"EJERCICIOS DEL CLUB:\n{ex_ctx}\n\n"
        f"MANUAL:\n{man_ctx}\n\n"
        f"NOTAS DE LOS ENTRENADORES:\n{notes_ctx}\n\n"
        f"PETICIÓN: sesión de {data.duration_min} minutos. {data.request}"
    )

    # Se espera al primer trozo de texto ANTES de responder: si ningún modelo contesta,
    # el cliente recibe un 503 normal en vez de un stream roto.
    try:
        stream = await open_fast_stream(GENERATE_INSTRUCTION, prompt)
    except Exception as exc:
        raise ai_http_error(exc)

    sources = {
        "type": "sources",
        "exercises": [{"id": e.id, "title": e.title} for e in exercises],
        "manual": [{"source": c.source, "page": c.page} for c in manual],
    }

    async def events():
        yield json.dumps(sources, ensure_ascii=False) + "\n"
        try:
            async for text in stream:
                yield json.dumps({"type": "text", "text": text}, ensure_ascii=False) + "\n"
            yield json.dumps({"type": "done"}) + "\n"
        except Exception:
            logger.exception("El stream de la IA se cortó")
            yield json.dumps(
                {"type": "error", "message": "La respuesta se ha cortado. Vuelve a intentarlo."},
                ensure_ascii=False,
            ) + "\n"

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
