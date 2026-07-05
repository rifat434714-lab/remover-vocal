import os
import uuid
import datetime
from typing import Optional, List
from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm, APIKeyHeader
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from passlib.context import CryptContext
from jose import JWTError, jwt

import models
import schemas
from database import engine, get_db, SessionLocal
from config import settings
from celery_worker import split_audio_task

# Initialize DB tables
models.Base.metadata.create_all(bind=engine)

app = FastAPI(
    title="AI Vocal Remover Pro API",
    description="Production-ready FastAPI backend for voice & instrumental isolation using Demucs AI",
    version="1.0.0"
)

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Ensure folders exist
os.makedirs("media", exist_ok=True)
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
os.makedirs(settings.OUTPUT_DIR, exist_ok=True)

# Serve static media outputs (e.g. vocals.mp3, instrumental.mp3)
app.mount("/media", StaticFiles(directory="media"), name="media")

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login", auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)

def create_access_token(data: dict, expires_delta: Optional[datetime.timedelta] = None):
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.datetime.utcnow() + expires_delta
    else:
        expire = datetime.datetime.utcnow() + datetime.timedelta(minutes=15)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt

async def get_current_user(
    token: Optional[str] = Depends(oauth2_scheme),
    api_key_val: Optional[str] = Depends(api_key_header),
    db: Session = Depends(get_db)
):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer or APIKey"},
    )
    
    # 1. Check for developer API Key first
    if api_key_val:
        db_api_key = db.query(models.ApiKey).filter(models.ApiKey.key == api_key_val, models.ApiKey.is_active == True).first()
        if db_api_key:
            return db_api_key.owner
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or inactive API Key"
        )
        
    # 2. Check for JWT Bearer Token
    if not token:
        raise credentials_exception
        
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception
    
    user = db.query(models.User).filter(models.User.email == email).first()
    if user is None:
        raise credentials_exception
    return user


def sanitize_email_for_firebase(email: str) -> str:
    return email.replace(".", "_").replace("@", "_").replace("#", "_").replace("$", "_").replace("[", "_").replace("]", "_")


def run_log_to_firebase_sync(email: str, event_type: str, status_str: str):
    try:
        import urllib.request
        import json
        import datetime
        
        sanitized_email = sanitize_email_for_firebase(email)
        now_str = datetime.datetime.utcnow().isoformat()
        
        # Log entry structure
        log_entry = {
            "email": email,
            "event": event_type,
            "status": status_str,
            "timestamp": now_str
        }
        
        # 1. Post to global login_logs list
        logs_url = "https://vocal-311ad-default-rtdb.firebaseio.com/login_logs.json"
        req_logs = urllib.request.Request(
            logs_url,
            data=json.dumps(log_entry).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req_logs, timeout=5) as response:
            pass
            
        # 2. Update/set last active timestamp for the user
        user_update = {
            "email": email,
            "last_active": now_str,
            "last_event": f"{event_type}_{status_str}"
        }
        user_url = f"https://vocal-311ad-default-rtdb.firebaseio.com/users/{sanitized_email}.json"
        req_user = urllib.request.Request(
            user_url,
            data=json.dumps(user_update).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PATCH"
        )
        with urllib.request.urlopen(req_user, timeout=5) as response:
            pass
            
    except Exception as e:
        print(f"Error logging to Firebase: {e}")


def log_to_firebase(email: str, event_type: str, status_str: str):
    import threading
    t = threading.Thread(target=run_log_to_firebase_sync, args=(email, event_type, status_str))
    t.daemon = True
    t.start()


# --- ENDPOINTS ---

@app.get("/health", response_model=schemas.HealthResponse)
def health_check(db: Session = Depends(get_db)):
    """
    Service health check monitoring status of API, database and redis.
    """
    db_ok = "OK"
    try:
        db.execute("SELECT 1")
    except Exception:
        db_ok = "ERROR"

    # Minimal redis health check
    redis_ok = "OK"
    try:
        import redis
        r = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=1)
        r.ping()
    except Exception:
        redis_ok = "ERROR"

    return {
        "status": "HEALTHY" if (db_ok == "OK" and redis_ok == "OK") else "DEGRADED",
        "database": db_ok,
        "redis": redis_ok,
        "timestamp": datetime.datetime.utcnow()
    }


@app.post("/auth/register", response_model=schemas.UserResponse, status_code=status.HTTP_201_CREATED)
def register(user_data: schemas.UserCreate, db: Session = Depends(get_db)):
    """
    Registers a new mobile app user.
    """
    db_user = db.query(models.User).filter(models.User.email == user_data.email).first()
    if db_user:
        log_to_firebase(user_data.email, "REGISTER", "FAILED_USER_EXISTS")
        raise HTTPException(status_code=400, detail="Email already registered")
    
    hashed_pass = get_password_hash(user_data.password)
    new_user = models.User(email=user_data.email, hashed_password=hashed_pass)
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    log_to_firebase(user_data.email, "REGISTER", "SUCCESS")
    return new_user


@app.post("/auth/login", response_model=schemas.Token)
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    """
    Logs in a user and returns an OAuth2 JWT access token.
    """
    user = db.query(models.User).filter(models.User.email == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
        log_to_firebase(form_data.username, "LOGIN", "FAILED_WRONG_CREDENTIALS")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    access_token_expires = datetime.timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": user.email}, expires_delta=access_token_expires
    )
    log_to_firebase(user.email, "LOGIN", "SUCCESS")
    return {"access_token": access_token, "token_type": "bearer"}


@app.post("/vocal-remover/upload", status_code=status.HTTP_202_ACCEPTED)
async def upload_audio(
    file: UploadFile = File(...),
    mode: str = Form("vocal_splitter"),  # vocal_splitter, voice_enhancer, noise_remover
    db: Session = Depends(get_db),
    current_user: Optional[models.User] = Depends(get_current_user)
):
    """
    Uploads an audio file and enqueues a Celery job for vocal separation or enhancement.
    """
    # File validation
    filename = file.filename
    ext = os.path.splitext(filename)[1].lower()
    allowed_exts = [".mp3", ".wav", ".aac", ".ogg", ".flac", ".m4a"]
    if ext not in allowed_exts:
        raise HTTPException(status_code=400, detail=f"Unsupported audio format: {ext}")

    # Generate job ID and file path
    job_id = str(uuid.uuid4())
    upload_path = os.path.join(settings.UPLOAD_DIR, f"{job_id}{ext}")

    # Save uploaded file
    file_size = 0
    try:
        with open(upload_path, "wb") as buffer:
            while chunk := await file.read(8192):
                file_size += len(chunk)
                if file_size > settings.MAX_UPLOAD_SIZE:
                    raise HTTPException(status_code=413, detail="File exceeds maximum size of 50MB")
                buffer.write(chunk)
    except HTTPException:
        # Re-raise size limit exception
        if os.path.exists(upload_path):
            os.remove(upload_path)
        raise
    except Exception as e:
        if os.path.exists(upload_path):
            os.remove(upload_path)
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded file: {str(e)}")

    # Prepend tag based on mode
    display_filename = filename
    if mode == "voice_enhancer":
        display_filename = f"[Voice Enhancer] {filename}"
    elif mode == "noise_remover":
        display_filename = f"[Noise Remover] {filename}"

    # Register job in PostgreSQL
    new_job = models.Job(
        id=job_id,
        user_id=current_user.id if current_user else None,
        status="QUEUED",
        percentage=0.0,
        original_filename=display_filename,
        file_size_bytes=file_size,
        duration_seconds=120.0, # Estimated default (updated by audio analysis if desired)
        logs=f"[INFO] File uploaded successfully for mode: {mode}. Enqueueing processing task.\n"
    )
    db.add(new_job)
    db.commit()

    # Launch Celery background task
    split_audio_task.delay(job_id, upload_path, filename, mode)

    return {
        "job_id": job_id,
        "estimated_time_seconds": 45,
        "queue_position": 1,
        "message": "Separation task successfully enqueued."
    }


@app.get("/vocal-remover/status/{job_id}", response_model=schemas.JobResponse)
def get_job_status(job_id: str, db: Session = Depends(get_db)):
    """
    Returns live processing status of a separation job.
    """
    job = db.query(models.Job).filter(models.Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.get("/vocal-remover/result/{job_id}", response_model=schemas.JobResponse)
def get_job_result(job_id: str, db: Session = Depends(get_db)):
    """
    Returns final separation links and metadata for a completed job.
    """
    job = db.query(models.Job).filter(models.Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status != "SUCCESS":
        raise HTTPException(status_code=400, detail=f"Job is not completed yet. Status: {job.status}")
    return job


@app.delete("/job/{job_id}", status_code=status.HTTP_200_OK)
def delete_job(job_id: str, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    """
    Deletes job metadata and static audio results from server storage.
    """
    job = db.query(models.Job).filter(models.Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    
    # Check ownership
    if job.user_id and job.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to delete this job")

    # Delete static folders
    output_subfolder = os.path.join(settings.OUTPUT_DIR, job_id)
    if os.path.exists(output_subfolder):
        import shutil
        shutil.rmtree(output_subfolder, ignore_errors=True)

    db.delete(job)
    db.commit()
    return {"message": f"Job {job_id} deleted successfully."}


@app.get("/developer/keys", response_model=List[schemas.ApiKeyResponse])
def list_api_keys(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    """
    Lists the current developer API keys for the authenticated user.
    """
    return db.query(models.ApiKey).filter(models.ApiKey.user_id == current_user.id).all()


@app.post("/developer/keys", response_model=schemas.ApiKeyResponse, status_code=status.HTTP_201_CREATED)
def create_api_key(
    key_data: schemas.ApiKeyCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user)
):
    """
    Generates a new secure developer API key for the authenticated user.
    """
    import secrets
    random_hex = secrets.token_hex(16)
    new_key_str = f"sk_live_{random_hex}"
    
    new_key = models.ApiKey(
        key=new_key_str,
        name=key_data.name or "Developer Key",
        user_id=current_user.id,
        is_active=True
    )
    db.add(new_key)
    db.commit()
    db.refresh(new_key)
    return new_key


@app.delete("/developer/keys/{key_id}", status_code=status.HTTP_200_OK)
def revoke_api_key(
    key_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user)
):
    """
    Revokes (deletes) a specific developer API key.
    """
    key_entry = db.query(models.ApiKey).filter(
        models.ApiKey.id == key_id,
        models.ApiKey.user_id == current_user.id
    ).first()
    
    if not key_entry:
        raise HTTPException(status_code=404, detail="API Key not found or unauthorized")
        
    db.delete(key_entry)
    db.commit()
    return {"message": "API Key successfully revoked."}


@app.get("/developer/firebase-logs")
def get_firebase_logs(current_user: models.User = Depends(get_current_user)):
    """
    Fetches login and register logs from Firebase Realtime Database.
    """
    try:
        import urllib.request
        import json
        
        # Pull all login logs
        logs_url = "https://vocal-311ad-default-rtdb.firebaseio.com/login_logs.json"
        req = urllib.request.Request(logs_url, method="GET")
        with urllib.request.urlopen(req, timeout=5) as response:
            data = json.loads(response.read().decode("utf-8"))
            
        if not data:
            return []
            
        # Convert dict of push-keys to a list, sort by timestamp descending
        logs_list = []
        for key, value in data.items():
            if isinstance(value, dict):
                # Filter logs belonging to the current user
                if value.get("email") == current_user.email:
                    logs_list.append({
                        "id": key,
                        "email": value.get("email", ""),
                        "event": value.get("event", ""),
                        "status": value.get("status", ""),
                        "timestamp": value.get("timestamp", "")
                    })
                    
        logs_list.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
        return logs_list[:50] # return top 50 recent logs
    except Exception as e:
        print(f"Error fetching logs from Firebase: {e}")
        return []


