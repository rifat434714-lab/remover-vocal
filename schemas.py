from pydantic import BaseModel, EmailStr
from typing import Optional, List
from datetime import datetime

class UserBase(BaseModel):
    email: EmailStr

class UserCreate(UserBase):
    password: str

class UserResponse(UserBase):
    id: int
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True

class Token(BaseModel):
    access_token: str
    token_type: str

class TokenData(BaseModel):
    email: Optional[str] = None

class JobResponse(BaseModel):
    id: str
    status: str
    percentage: float
    eta_seconds: int
    processing_time: float
    logs: str
    original_filename: str
    file_size_bytes: int
    duration_seconds: Optional[float] = None
    vocals_url: Optional[str] = None
    instrumental_url: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True

class HealthResponse(BaseModel):
    status: str
    database: str
    redis: str
    timestamp: datetime

class ApiKeyCreate(BaseModel):
    name: Optional[str] = "Default Developer Key"

class ApiKeyResponse(BaseModel):
    id: int
    key: str
    name: str
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True

