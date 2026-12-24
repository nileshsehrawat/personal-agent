"""REST API for scripts. Only mounted when API_KEY is set; every request needs it in X-API-Key."""
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.config import API_KEY
from app.services import habit_service, memory_service, todo_service


def same_secret(given: Optional[str], expected: Optional[str]) -> bool:
    """Constant-time. False if either is missing."""
    return bool(given and expected) and secrets.compare_digest(given.strip().encode(), expected.encode())


def require_api_key(x_api_key: Optional[str] = Header(None)):
    if not same_secret(x_api_key, API_KEY):
        raise HTTPException(status_code=401, detail="Invalid API key")


api = APIRouter(dependencies=[Depends(require_api_key)])


class TodoCreate(BaseModel):
    user_id: int
    title: str = Field(max_length=300)
    area: Optional[str] = None
    project: Optional[str] = None
    priority: Optional[str] = None
    due_date: Optional[str] = None
    due_time: Optional[str] = None
    notes: Optional[str] = Field(None, max_length=4000)


class HabitCreate(BaseModel):
    user_id: int
    name: str = Field(max_length=100)
    frequency: Optional[str] = "daily"


class MemoryCreate(BaseModel):
    user_id: int
    content: str = Field(max_length=500)
    importance: Optional[int] = 1


def _found(value, what: str):
    if not value:
        raise HTTPException(status_code=404, detail=f"{what} not found")
    return value


@api.post("/todos")
def create_todo(todo: TodoCreate):
    data = todo.model_dump()
    try:
        return todo_service.to_public(todo_service.add_todo(data.pop("user_id"), **data))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@api.get("/todos/{user_id}")
def list_todos(user_id: int, status: str = "open", window: str = "all"):
    return [todo_service.to_public(t) for t in todo_service.find_todos(user_id, status=status, window=window)]


@api.put("/todos/{todo_id}/complete")
def complete_todo(todo_id: int, user_id: int):
    return todo_service.to_public(_found(todo_service.complete_todo(user_id, todo_id), "Todo"))


@api.delete("/todos/{todo_id}")
def delete_todo(todo_id: int, user_id: int):
    return {"deleted": _found(todo_service.delete_todo(user_id, todo_id), "Todo")}


@api.post("/habits")
def create_habit(habit: HabitCreate):
    return {"id": habit_service.create_habit(habit.user_id, habit.name, habit.frequency)}


@api.get("/habits/{user_id}")
def list_habits(user_id: int):
    return habit_service.list_habits(user_id)


@api.post("/habits/{habit_id}/log")
def log_habit(habit_id: int, user_id: int):
    return {"logged": habit_service.log_habit(user_id, habit_id)}


@api.post("/memories")
def create_memory(memory: MemoryCreate):
    return {"id": memory_service.add_memory(memory.user_id, memory.content, memory.importance)}


@api.get("/memories/{user_id}")
def list_memories(user_id: int):
    return memory_service.list_memories(user_id)


@api.delete("/memories/{memory_id}")
def delete_memory(memory_id: int, user_id: int):
    return {"deleted": bool(_found(memory_service.delete_memory(user_id, memory_id), "Memory"))}
