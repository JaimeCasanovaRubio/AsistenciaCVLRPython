# Asistencia CVLR — API

API REST para gestionar la asistencia, las notas y los entrenos de los equipos de un club de vóley. **Está en uso real**: los entrenadores del club la usan a diario a través de la app web ([asistencia-cvlr-front](https://github.com/JaimeCasanovaRubio/asistencia-cvlr-front)).

Además del CRUD clásico, incluye un **asistente con IA (RAG)** que responde preguntas sobre los jugadores usando las notas de los entrenadores y las estadísticas de asistencia del equipo.

## Tecnologías

| Área | Herramientas |
|---|---|
| API | Python · FastAPI · Pydantic |
| Base de datos | PostgreSQL · SQLAlchemy 2 (async, asyncpg) · Alembic |
| Seguridad | JWT · contraseñas con hash (argon2) |
| IA | pgvector · embeddings y modelos de Gemini (`google-genai`) |
| Despliegue | Render |

## Funcionalidades

- **Autenticación JWT** de entrenadores (registro, login y endpoint OAuth2 compatible con `/docs`).
- **Equipos, jugadores, asistencias y notas** como recursos separados, cada uno con su router y sus esquemas.
- **Permisos por equipo**: la dependencia `verify_team_coach` garantiza que un entrenador solo ve y modifica los datos de sus equipos (jugadores, asistencias, notas y preguntas al asistente).
- **Asistente IA (RAG)** por equipo: `POST /api/teams/{team_id}/ask`.
- **Módulo de entrenos**: subida del manual del club en PDF, escaneo de ejercicios desde una foto y generación de sesiones de entreno en streaming.
- **Esquema versionado** con migraciones de Alembic.

## Cómo funciona el asistente IA

1. Al guardar una nota se calcula su *embedding* y se guarda en PostgreSQL en una columna `vector` (pgvector).
2. Al preguntar, se comprueba que el usuario entrena ese equipo y se calcula el embedding de la pregunta.
3. Búsqueda semántica por **distancia coseno**, filtrada siempre por equipo (y por jugador si se indica). Con ese filtro quedan pocas notas, así que el recorrido es exacto y no necesita índice vectorial.
4. Las **estadísticas de asistencia se calculan con SQL** (`GROUP BY` por jugador y estado), no con embeddings, para que los números sean exactos.
5. Notas y estadísticas se pasan como contexto al modelo, con la instrucción de responder solo con esa información y citar jugador y fecha.
6. Si el modelo principal falla, se prueba con **modelos de respaldo** configurables. La respuesta incluye las notas usadas como fuentes.

## Estructura

```text
app/
  main.py              # creación de la app, CORS y routers
  core/                # configuración (pydantic-settings) y seguridad (JWT, hash)
  db/session.py        # sesión asíncrona de SQLAlchemy
  models/entities.py   # modelos: User, Team, Player, Attendance, Note, ManualChunk, TrainingExercise
  schemas/schemas.py   # esquemas Pydantic de entrada y salida
  api/
    deps.py            # usuario actual y verificación de permisos por equipo
    routes/            # auth, teams, players, attendances, notes, ask, trainings
  ia/client.py         # cliente de Gemini: embeddings, generación y modelos de respaldo
alembic/               # migraciones
scripts/               # backfill de embeddings para notas antiguas
```

## Endpoints principales

Todas las rutas cuelgan de `/api`. La documentación interactiva está en `/docs`.

| Recurso | Endpoints |
|---|---|
| Auth | `POST /auth/register` · `POST /auth/login` · `POST /auth/token` |
| Equipos | `POST /teams/create` · `POST /teams/add_coach` · `GET /teams` |
| Jugadores | `POST /player` · `GET /player/team/{team_id}` |
| Asistencias | `POST /attendance` · `GET /teams/{team_id}/attendances` |
| Notas | `POST /notes/player/{player_id}` · `GET /notes/player/{player_id}` |
| Asistente IA | `POST /teams/{team_id}/ask` |
| Entrenos | `POST/GET /trainings/manual` · `POST /trainings/scan` · `POST/GET /trainings/exercises` · `POST /teams/{team_id}/trainings/generate` |

Estados de asistencia: `asistido`, `falta_justificada`, `falta_injustificada`, `retraso`.

## Ejecutar en local

Requisitos: Python 3.11+ y PostgreSQL con la extensión `pgvector`.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Crea un archivo `.env` en la raíz:

```env
DATABASE_URL=postgresql+asyncpg://usuario:password@localhost:5432/asistenciacvlr
SECRET_KEY=una_clave_larga_y_aleatoria
GOOGLE_GENAI_API_KEY=tu_api_key_de_gemini
```

Arranca la API:

```bash
uvicorn app.main:app --reload
```

> Las tablas base (`users`, `teams`, `players`, `attendances`) se crearon antes de introducir Alembic; las migraciones cubren los cambios posteriores (notas, embeddings y entrenos). Con una base de datos ya creada, aplica los cambios con `alembic upgrade head`.

La API queda en `http://localhost:8000` y la documentación en `http://localhost:8000/docs`.

## Próximos pasos

- Migración inicial con las tablas base, para poder crear la base de datos desde cero solo con Alembic.
- Tests automáticos con pytest.
- Paginación en los listados.
- Edición y borrado de notas.
