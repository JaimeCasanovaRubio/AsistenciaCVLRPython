import enum
import uuid
from datetime import datetime
from typing import List
from sqlalchemy import String, Text, Integer, DateTime, ForeignKey, Table, Column, Enum, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from pgvector.sqlalchemy import Vector

from app.db.session import  Base

def gen_id() -> str:
    #genera un id y lo retorna
    return uuid.uuid4().hex[:10]

#1. dias de entreno
class TrainingDays(str, enum.Enum):
    martes_jueves = "martes_jueves"
    lunes_miercoles = "lunes_miercoles"
    
#2. estados de asistencia
class AttendanceStatus(str, enum.Enum):
    asistido = "asistido"
    falta_justificada = "falta_justificada"
    falta_injustificada = "falta_injustificada"
    retraso = "retraso"
    
#3. tabla entre entrenadores y equipos
team_coaches = Table(
    "team_coaches",
    Base.metadata,
    Column("user_id", String(36), ForeignKey("users.id", ondelete ="CASCADE"), primary_key = True),
    Column("team_id", String(36), ForeignKey("teams.id", ondelete ="CASCADE"), primary_key = True)
)

#4. entrenador/usuario
class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key = True, default = gen_id)
    name: Mapped[str] = mapped_column(String(100), nullable = False)
    email: Mapped[str] = mapped_column(String(255), unique = True, index = True, nullable = False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable = False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default = datetime.utcnow)
    
    teams: Mapped[List["Team"]] = relationship(
        "Team",
        secondary = team_coaches,
        back_populates = "coaches"
    )
    
#5. equipos
class Team(Base):
    __tablename__ = "teams"
    id: Mapped[str] = mapped_column(String(36), primary_key = True, default = gen_id)
    name: Mapped[str] = mapped_column(String(100), nullable = False)
    training_days: Mapped[TrainingDays] = mapped_column(
        Enum(TrainingDays, values_callable = lambda obj: [e.value for e in obj]),
        nullable = False,
        default = TrainingDays.martes_jueves
    )
    coaches: Mapped[List["User"]] = relationship(
        "User",
        secondary = team_coaches,
        back_populates = "teams"
    )
    players: Mapped[List["Player"]] = relationship(
        "Player",
        back_populates = "team",
        cascade = "all, delete-orphan"
    )
    
#6. jugador
class Player(Base):
    __tablename__ = "players"
    id: Mapped[str] = mapped_column(String(36), primary_key = True, default = gen_id)
    team_id: Mapped[str] = mapped_column(String(36), ForeignKey("teams.id", ondelete = "CASCADE"))
    name: Mapped[str] = mapped_column(String(100), nullable = False)
    
    notes: Mapped[List["Note"]] = relationship(
        "Note",
        back_populates="player",
        cascade = "all, delete-orphan"
    )
    
    team: Mapped["Team"] = relationship(
        "Team",
        back_populates = "players"
    )
    attendances: Mapped[List["Attendance"]] = relationship(
        "Attendance",
        back_populates = "player",
        cascade = "all, delete-orphan"
    )
    
    
#7. Asistencia
class Attendance(Base):
    __tablename__ = "attendances"
    id: Mapped[str] = mapped_column(String(36), primary_key = True, default = gen_id)
    player_id: Mapped[str] = mapped_column(String(36), ForeignKey("players.id", ondelete = "CASCADE"))
    date: Mapped[str] = mapped_column(String(10), nullable = False, index =  True)
    status: Mapped[AttendanceStatus] = mapped_column(
        Enum(AttendanceStatus, values_callable = lambda obj: [e.value for e in obj]),
        nullable = False,
        default = AttendanceStatus.asistido
    )
    
    player: Mapped["Player"] = relationship(
        "Player",
        back_populates = "attendances"
    )
    
    __table_args__ = (
        UniqueConstraint("player_id", "date", name = "uq_player_date_attendance"),
    )
    
class Note(Base):
    __tablename__ = "notes"
    id: Mapped[str] = mapped_column(String(36), primary_key = True, default = gen_id)
    player_id: Mapped[str] = mapped_column(String(36), ForeignKey("players.id", ondelete = "CASCADE"), nullable = False)
    content: Mapped[str] = mapped_column(String(500), nullable = False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default = datetime.utcnow, nullable = False)
    embedding: Mapped[List[float] | None] = mapped_column(Vector(3072), nullable = True)

    player: Mapped["Player"] = relationship(
        "Player",
        back_populates = "notes"
    )


#8. Manual del club: el PDF troceado para el RAG de entrenos (común a todos los equipos)
class ManualChunk(Base):
    __tablename__ = "manual_chunks"
    id: Mapped[str] = mapped_column(String(36), primary_key = True, default = gen_id)
    source: Mapped[str] = mapped_column(String(255), nullable = False, index = True)  # nombre del PDF
    position: Mapped[int] = mapped_column(Integer, nullable = False)  # orden dentro del PDF
    page: Mapped[int | None] = mapped_column(Integer, nullable = True)  # página donde empieza
    content: Mapped[str] = mapped_column(Text, nullable = False)
    embedding: Mapped[List[float] | None] = mapped_column(Vector(3072), nullable = True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default = datetime.utcnow, nullable = False)


#9. Ejercicios de entreno (biblioteca del club). Salen de fotos escaneadas o se escriben a mano;
#   de la foto solo se guarda lo que extrae la IA, nunca la imagen.
class TrainingExercise(Base):
    __tablename__ = "training_exercises"
    id: Mapped[str] = mapped_column(String(36), primary_key = True, default = gen_id)
    title: Mapped[str] = mapped_column(String(200), nullable = False)
    objective: Mapped[str | None] = mapped_column(String(500), nullable = True)
    duration_min: Mapped[int | None] = mapped_column(Integer, nullable = True)
    material: Mapped[str | None] = mapped_column(String(500), nullable = True)
    description: Mapped[str] = mapped_column(Text, nullable = False)
    source: Mapped[str] = mapped_column(String(20), nullable = False, default = "foto")  # foto | manual
    created_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id", ondelete = "SET NULL"), nullable = True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default = datetime.utcnow, nullable = False)
    embedding: Mapped[List[float] | None] = mapped_column(Vector(3072), nullable = True)
