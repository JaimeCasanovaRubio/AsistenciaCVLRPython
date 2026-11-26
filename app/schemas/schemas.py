from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, EmailStr, ConfigDict, Field

from app.models.entities import TrainingDays, AttendanceStatus

#1. usuarios y autenticación

class UserCreate(BaseModel):
    name: str
    email: EmailStr
    password: str
    
class UserResponse(BaseModel):
    id: str
    name: str
    email: EmailStr
    created_at: datetime
    
    model_config = ConfigDict(from_attributes = True)
    
class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    
class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    
    
#2 equipos

class TeamBase(BaseModel):
    name: str
    training_days: TrainingDays = TrainingDays.martes_jueves

class TeamCreate(TeamBase):
    pass

class TeamResponse(TeamBase):
    id: str
    
    model_config = ConfigDict(from_attributes = True)


#3. Jugadores

class PlayerBase(BaseModel):
    name: str
    
class PlayerCreate(PlayerBase):
    team_id: str
    
class PlayerResponse(PlayerBase):
    id: str
    team_id: str
    
    model_config = ConfigDict(from_attributes = True)
    
#4. Asistencia

class AttendanceBase(BaseModel):
    player_id: str
    date: str
    status: AttendanceStatus
    
class AttendanceCreate(AttendanceBase):
    pass

class AttendanceResponse(AttendanceBase):
    id:str
    
    model_config = ConfigDict(from_attributes = True)
    
#5. Estado completo

class DataStateResponse(AttendanceBase):
    teams:  List[TeamResponse]
    player: List[PlayerResponse]
    attendances: List[AttendanceResponse]
    
    model_config = ConfigDict(from_attributes = True)
    
class AddCoachRequest(BaseModel):
    team_id: str
    coach_email: str

class NoteBase(BaseModel):
    content: str

class NoteCreate(NoteBase):
    pass

class NoteResponse(NoteBase):
    id: str
    player_id: str
    created_at: datetime

    model_config = ConfigDict(from_attributes = True)

class AddNoteRequest(BaseModel):
    player_id: str
    team_id: str
    note: str

class NotesResponse(NoteResponse):
    pass


#6. RAG

class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    player_id: Optional[str] = None


class AskSource(BaseModel):
    note_id: str
    player_id: str
    player_name: str
    created_at: datetime
    content: str
    distance: float


class AskResponse(BaseModel):
    answer: str
    sources: List[AskSource]

#7. Entrenos

class ExerciseBase(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    objective: Optional[str] = Field(default=None, max_length=500)
    duration_min: Optional[int] = Field(default=None, ge=1, le=240)
    material: Optional[str] = Field(default=None, max_length=500)
    description: str = Field(min_length=1, max_length=5000)


class ScannedExercise(ExerciseBase):
    """Lo que la IA extrae de una foto. Se devuelve para revisarlo; aún no se guarda."""
    pass


class ScanResponse(BaseModel):
    exercises: List[ScannedExercise]


class ExerciseCreate(ExerciseBase):
    source: str = Field(default="foto", pattern="^(foto|manual)$")


class ExerciseResponse(ExerciseBase):
    id: str
    source: str
    created_at: datetime

    model_config = ConfigDict(from_attributes = True)


class ManualSource(BaseModel):
    source: str
    chunks: int
    uploaded_at: datetime


class TrainingRequest(BaseModel):
    request: str = Field(min_length=3, max_length=1000)
    duration_min: int = Field(default=90, ge=15, le=240)
