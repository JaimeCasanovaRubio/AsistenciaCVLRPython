"""Rellena los embeddings de las notas.

Uso (desde la raíz del proyecto):
    python -m scripts.backfill_embeddings          # solo notas sin embedding
    python -m scripts.backfill_embeddings --all    # recalcula todas (p. ej. al cambiar de modelo)
"""
import argparse
import asyncio

from sqlalchemy import select

from app.db.session import AsyncSessionLocal, engine
from app.ia.client import embed_document
from app.models.entities import Note


async def main(recompute_all: bool) -> None:
    async with AsyncSessionLocal() as db:
        stmt = select(Note)
        if not recompute_all:
            stmt = stmt.where(Note.embedding.is_(None))
        notes = (await db.execute(stmt)).scalars().all()
        print(f"{len(notes)} notas a procesar")

        ok = failed = 0
        for note in notes:
            try:
                note.embedding = await embed_document(note.content)
                await db.commit()
                ok += 1
            except Exception as exc:
                await db.rollback()
                failed += 1
                print(f"  ✗ nota {note.id}: {exc}")

        print(f"Hecho: {ok} correctas, {failed} fallidas")
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true", help="recalcular todos los embeddings")
    asyncio.run(main(parser.parse_args().all))
