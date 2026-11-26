"""Rellena los embeddings de las notas y de los ejercicios de entreno.

Uso (desde la raíz del proyecto):
    python -m scripts.backfill_embeddings          # solo filas sin embedding
    python -m scripts.backfill_embeddings --all    # recalcula todas (p. ej. al cambiar de modelo)
"""
import argparse
import asyncio

from sqlalchemy import select

from app.db.session import AsyncSessionLocal, engine
from app.api.routes.trainings import _exercise_text
from app.ia.client import embed_document
from app.models.entities import Note, TrainingExercise


async def _backfill(db, model, text_of, label: str, recompute_all: bool) -> None:
    stmt = select(model)
    if not recompute_all:
        stmt = stmt.where(model.embedding.is_(None))
    rows = (await db.execute(stmt)).scalars().all()
    print(f"{len(rows)} {label} a procesar")

    ok = failed = 0
    for row in rows:
        try:
            row.embedding = await embed_document(text_of(row))
            await db.commit()
            ok += 1
        except Exception as exc:
            await db.rollback()
            failed += 1
            print(f"  ✗ {label} {row.id}: {exc}")

    print(f"Hecho: {ok} correctas, {failed} fallidas")


async def main(recompute_all: bool) -> None:
    async with AsyncSessionLocal() as db:
        await _backfill(db, Note, lambda n: n.content, "notas", recompute_all)
        await _backfill(db, TrainingExercise, _exercise_text, "ejercicios", recompute_all)
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true", help="recalcular todos los embeddings")
    asyncio.run(main(parser.parse_args().all))
