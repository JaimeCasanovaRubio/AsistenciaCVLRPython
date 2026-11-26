import logging

from fastapi import APIRouter, Depends, HTTPException, status
from google.genai import errors as genai_errors
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, verify_team_coach
from app.core.config import settings
from app.db.session import get_db
from app.ia.client import embed_query, generate_answer
from app.models.entities import Attendance, Note, Player, User
from app.schemas.schemas import AskRequest, AskResponse, AskSource

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Asistente IA"])

SYSTEM_INSTRUCTION = """\
Eres un asistente para entrenadores de un club deportivo.
Responde en español, de forma breve y concreta, usando ÚNICAMENTE la
información del CONTEXTO (notas de los entrenadores y estadísticas de asistencia).
- Si el contexto no contiene la información, di claramente que no tienes
  notas o datos sobre eso. No inventes nada.
- Cuando cites una nota, menciona el jugador y la fecha.
- Los jugadores pueden ser menores: sé respetuoso y objetivo.
"""


async def _attendance_stats(db: AsyncSession, team_id: str, player_id: str | None) -> str:
    """Resumen de asistencia por jugador calculado con SQL (no con embeddings)."""
    stmt = (
        select(Player.name, Attendance.status, func.count())
        .join(Attendance, Attendance.player_id == Player.id)
        .where(Player.team_id == team_id)
        .group_by(Player.id, Player.name, Attendance.status)
        .order_by(Player.name)
    )
    if player_id:
        stmt = stmt.where(Player.id == player_id)

    rows = (await db.execute(stmt)).all()
    if not rows:
        return "Sin registros de asistencia."

    per_player: dict[str, dict[str, int]] = {}
    for name, att_status, count in rows:
        per_player.setdefault(name, {})[att_status.value] = count

    lines = []
    for name, counts in per_player.items():
        total = sum(counts.values())
        detail = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
        lines.append(f"- {name}: {total} registros ({detail})")
    return "\n".join(lines)


@router.post("/teams/{team_id}/ask", response_model=AskResponse)
async def ask_team_assistant(
    team_id: str,
    data: AskRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # 1. Permisos: el usuario debe entrenar este equipo
    await verify_team_coach(team_id, current_user.id, db)

    # 2. Si se pide un jugador concreto, debe pertenecer al equipo
    if data.player_id:
        player = (
            await db.execute(
                select(Player).where(Player.id == data.player_id, Player.team_id == team_id)
            )
        ).scalar_one_or_none()
        if not player:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Jugador no encontrado en este equipo",
            )

    # 3. Embedding de la pregunta
    try:
        q_emb = await embed_query(data.question)
    except Exception:
        logger.exception("Error generando el embedding de la pregunta")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="No se pudo contactar con el servicio de IA",
        )

    # 4. Búsqueda semántica filtrada SIEMPRE por equipo (y jugador si se indica).
    #    Sin índice vectorial: con el filtro quedan pocas notas y el recorrido es exacto.
    distance = Note.embedding.cosine_distance(q_emb).label("distance")
    stmt = (
        select(Note, Player.name, distance)
        .join(Player, Note.player_id == Player.id)
        .where(Player.team_id == team_id, Note.embedding.is_not(None))
        .order_by(distance)
        .limit(settings.RAG_TOP_K)
    )
    if data.player_id:
        stmt = stmt.where(Player.id == data.player_id)

    rows = (await db.execute(stmt)).all()
    sources = [
        AskSource(
            note_id=note.id,
            player_id=note.player_id,
            player_name=player_name,
            created_at=note.created_at,
            content=note.content,
            distance=float(dist),
        )
        for note, player_name, dist in rows
    ]

    # 5. Contexto: notas en orden cronológico + estadísticas de asistencia
    notes_ctx = "\n".join(
        f"[{s.created_at:%Y-%m-%d}] Jugador: {s.player_name} — \"{s.content}\""
        for s in sorted(sources, key=lambda s: s.created_at)
    ) or "Sin notas relevantes."
    stats_ctx = await _attendance_stats(db, team_id, data.player_id)

    prompt = (
        "CONTEXTO\n"
        f"Notas de los entrenadores:\n{notes_ctx}\n\n"
        f"Estadísticas de asistencia:\n{stats_ctx}\n\n"
        f"PREGUNTA\n{data.question}"
    )

    # 6. Generación
    try:
        answer = await generate_answer(SYSTEM_INSTRUCTION, prompt)
    except (genai_errors.ServerError, genai_errors.ClientError) as exc:
        # 503 (modelo saturado) o 429 (cuota): es temporal, el cliente puede reintentar.
        if exc.code in (429, 503):
            logger.warning("Servicio de IA saturado (%s): %s", exc.code, exc.message)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="El servicio de IA está saturado. Inténtalo de nuevo en unos segundos.",
                headers={"Retry-After": "30"},
            )
        logger.exception("Error generando la respuesta")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="No se pudo contactar con el servicio de IA",
        )
    except Exception:
        logger.exception("Error generando la respuesta")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="No se pudo contactar con el servicio de IA",
        )

    return AskResponse(answer=answer, sources=sources)
