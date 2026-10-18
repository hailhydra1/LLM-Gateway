from datetime import datetime

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.auth.deps import require_admin
from app.auth.keys import generate_key

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


class CreateKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class CreatedKey(BaseModel):
    id: int
    name: str
    prefix: str
    created_at: datetime
    key: str  # plaintext, returned only here


@router.post("/keys", response_model=CreatedKey, status_code=201)
async def create_key(body: CreateKeyRequest, request: Request):
    key = generate_key()
    record = await request.app.state.key_store.add(body.name, key)
    return CreatedKey(**vars(record), key=key)
