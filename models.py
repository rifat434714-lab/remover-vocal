import datetime
from sqlalchemy import Column, Integer, String, Float, DateTime, ForeignKey, Text, Boolean
from sqlalchemy.orm import relationship
from database import Base

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    jobs = relationship("Job", back_populates="owner")
    api_keys = relationship("ApiKey", back_populates="owner", cascade="all, delete-orphan")


class ApiKey(Base):
    __tablename__ = "api_keys"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String, unique=True, index=True, nullable=False)
    name = Column(String, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    owner = relationship("User", back_populates="api_keys")


class Job(Base):
    __tablename__ = "jobs"

    id = Column(String, primary_key=True, index=True) # Unique job ID
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    status = Column(String, default="PENDING") # PENDING, QUEUED, PROCESSING, SUCCESS, FAILED, CANCELLED
    percentage = Column(Float, default=0.0)
    eta_seconds = Column(Integer, default=0)
    processing_time = Column(Float, default=0.0)
    logs = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

    original_filename = Column(String, nullable=False)
    file_size_bytes = Column(Integer, nullable=False)
    duration_seconds = Column(Float, nullable=True)

    vocals_url = Column(String, nullable=True)
    instrumental_url = Column(String, nullable=True)

    owner = relationship("User", back_populates="jobs")
