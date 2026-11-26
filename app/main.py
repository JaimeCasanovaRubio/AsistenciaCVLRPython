import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Los logs de la app (qué modelo de IA responde, cuáles fallan) salen en la consola de Render.
logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("google_genai").setLevel(logging.WARNING)

from app.api.routes import auth, teams, players, attendances, notes, ask, trainings

app = FastAPI(
    title = "Asistencia CVLR API",
    description = "API para la gestion de asistencia de equipos deportivos",
    version = "1.0.1",
)


app.add_middleware(
    CORSMiddleware,
    allow_origins = ["*"],
    allow_credentials = True,
    allow_methods = ["*"],
    allow_headers = ["*"],
)

app.include_router(auth.router, prefix = "/api")
app.include_router(teams.router, prefix = "/api")
app.include_router(players.router, prefix = "/api")
app.include_router(attendances.router, prefix = "/api")
app.include_router(notes.router, prefix = "/api")
app.include_router(ask.router, prefix = "/api")
app.include_router(trainings.router, prefix = "/api")


@app.get("/", tags = ["Health"])
async def root():
    return {"message": "API funcionando"}