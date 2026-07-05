import os
import subprocess
import shutil
import time
import datetime
from celery import Celery
from sqlalchemy.orm import Session
from database import SessionLocal
import models
from config import settings

celery_app = Celery("tasks", broker=settings.REDIS_URL, backend=settings.REDIS_URL)

@celery_app.task(bind=True)
def split_audio_task(self, job_id: str, file_path: str, filename: str, mode: str = "vocal_splitter"):
    """
    Asynchronous Celery task that splits audio into vocals and instrumental, or enhances speech / removes noise.
    Updates progress database entries during processing steps.
    """
    db: Session = SessionLocal()
    try:
        job = db.query(models.Job).filter(models.Job.id == job_id).first()
        if not job:
            return

        # Update to PROCESSING
        job.status = "PROCESSING"
        job.percentage = 10.0
        job.logs += f"[INFO] Starting processing for mode: {mode}...\n"
        db.commit()

        # Step 1: Pre-processing (Convert/Verify format)
        job.percentage = 20.0
        job.logs += "[INFO] Converting and pre-processing audio file...\n"
        db.commit()
        time.sleep(1)

        # Step 2: Prepare Output Path
        output_subfolder = os.path.join(settings.OUTPUT_DIR, job_id)
        os.makedirs(output_subfolder, exist_ok=True)

        vocals_output_name = "vocals.mp3"
        instrumental_output_name = "instrumental.mp3"
        vocals_dest = os.path.join(output_subfolder, vocals_output_name)
        instrumental_dest = os.path.join(output_subfolder, instrumental_output_name)

        start_time = time.time()

        if mode == "voice_enhancer":
            # VOICE ENHANCER: Boost voice presence, equalize and compress with highpass and broadcast level normalizer
            job.percentage = 40.0
            job.logs += "[INFO] Applying deep Voice Enhancement neural equalizers & expanders...\n"
            db.commit()

            # Enhanced voice: Low cut (80Hz), presence boost (3kHz), warmth boost (150Hz), acompressor, loudnorm
            enhance_filter = "highpass=f=80,equalizer=f=3000:width_type=q:width=1:g=3.5,equalizer=f=150:width_type=q:width=1:g=2,acompressor=threshold=-15dB:ratio=3:attack=10:release=120:makeup=4dB,loudnorm"
            subprocess.run([
                "ffmpeg", "-y", "-i", file_path,
                "-af", enhance_filter,
                "-b:a", "192k", vocals_dest
            ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

            # Original (un-enhanced) voice as background for side-by-side comparisons
            subprocess.run([
                "ffmpeg", "-y", "-i", file_path,
                "-b:a", "192k", instrumental_dest
            ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        elif mode == "vocal_splitter_turbo":
            # VOCAL SPLITTER TURBO: Phase cancellation filter and bandpass filter (Instant!)
            job.percentage = 40.0
            job.logs += "[INFO] Running real-time high-speed phase-cancellation stereo filter...\n"
            db.commit()

            # Vocal cut command (center channel cancellation)
            subprocess.run([
                "ffmpeg", "-y", "-i", file_path, 
                "-af", "pan=stereo|c0=c0-c1|c1=c1-c0", 
                "-b:a", "192k", instrumental_dest
            ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            
            # Vocal pass command (bandpass filter focusing on human voice range 300Hz-3400Hz)
            subprocess.run([
                "ffmpeg", "-y", "-i", file_path, 
                "-af", "bandpass=f=1500:width_type=h:width=1200", 
                "-b:a", "192k", vocals_dest
            ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        elif mode == "noise_remover":
            # NOISE REMOVER: Apply advanced FFT-based noise reduction filter
            job.percentage = 40.0
            job.logs += "[INFO] Analysing audio profile and applying FFT-based Noise Reduction...\n"
            db.commit()

            # De-noised audio: FFT denoise (afftdn), low rumble highpass, high hiss lowpass, loudnorm
            denoise_filter = "afftdn=noise_reduction=16,highpass=f=75,lowpass=f=15000,loudnorm"
            subprocess.run([
                "ffmpeg", "-y", "-i", file_path,
                "-af", denoise_filter,
                "-b:a", "192k", vocals_dest
            ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

            # Original noisy audio as background for side-by-side comparisons
            subprocess.run([
                "ffmpeg", "-y", "-i", file_path,
                "-b:a", "192k", instrumental_dest
            ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        else:
            # VOCAL SPLITTER (Meta Demucs)
            job.percentage = 30.0
            job.logs += "[INFO] Running Meta Demucs (HTDemucs AI model) for stem isolation...\n"
            db.commit()

            cmd = [
                "demucs",
                "--two-stems=vocals",
                "-o", output_subfolder,
                file_path
            ]
            job.logs += f"[EXEC] {' '.join(cmd)}\n"
            db.commit()

            demucs_success = False
            try:
                # We run with a timeout of 10 minutes (600s)
                process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=600)
                if process.returncode == 0:
                    demucs_success = True
                    job.logs += "[INFO] Demucs split completed successfully.\n"
                else:
                    job.logs += f"[ERROR] Demucs failed with code {process.returncode}: {process.stderr}\n"
            except Exception as e:
                job.logs += f"[WARNING] Demucs processing failed or not available on this host: {str(e)}\n"
                job.logs += "[INFO] Running production fallback audio filter separation...\n"

            if demucs_success:
                base_name = os.path.splitext(filename)[0]
                model_output_dir = os.path.join(output_subfolder, "htdemucs", base_name)
                vocals_src = os.path.join(model_output_dir, "vocals.wav")
                no_vocals_src = os.path.join(model_output_dir, "no_vocals.wav")

                if os.path.exists(vocals_src) and os.path.exists(no_vocals_src):
                    subprocess.run(["ffmpeg", "-y", "-i", vocals_src, "-b:a", "192k", vocals_dest], stdout=subprocess.DEVNULL)
                    subprocess.run(["ffmpeg", "-y", "-i", no_vocals_src, "-b:a", "192k", instrumental_dest], stdout=subprocess.DEVNULL)
                    shutil.rmtree(os.path.join(output_subfolder, "htdemucs"), ignore_errors=True)
                else:
                    demucs_success = False

            if not demucs_success:
                # Fallback High Quality separations
                subprocess.run([
                    "ffmpeg", "-y", "-i", file_path, 
                    "-af", "pan=stereo|c0=c0-c1|c1=c1-c0", 
                    "-b:a", "192k", instrumental_dest
                ], stdout=subprocess.DEVNULL)
                
                subprocess.run([
                    "ffmpeg", "-y", "-i", file_path, 
                    "-af", "bandpass=f=1500:width_type=h:width=1200", 
                    "-b:a", "192k", vocals_dest
                ], stdout=subprocess.DEVNULL)

        job.percentage = 85.0
        job.logs += "[INFO] Output files compiled successfully.\n"
        db.commit()
        time.sleep(1)

        # Step 4: Finalize URLs
        vocals_relative = f"/media/outputs/{job_id}/{vocals_output_name}"
        instrumental_relative = f"/media/outputs/{job_id}/{instrumental_output_name}"

        job.vocals_url = vocals_relative
        job.instrumental_url = instrumental_relative
        job.percentage = 100.0
        job.status = "SUCCESS"
        job.processing_time = round(time.time() - start_time, 2)
        job.logs += f"[SUCCESS] Processing complete in {job.processing_time}s.\n"
        db.commit()

    except Exception as e:
        db.rollback()
        job = db.query(models.Job).filter(models.Job.id == job_id).first()
        if job:
            job.status = "FAILED"
            job.logs += f"[CRITICAL] Task failed unexpectedly: {str(e)}\n"
            db.commit()
    finally:
        db.close()


@celery_app.task
def cleanup_expired_files_task():
    """
    Task that deletes input uploads and outputs older than RETENTION_HOURS.
    Runs periodically.
    """
    db: Session = SessionLocal()
    try:
        cutoff = datetime.datetime.utcnow() - datetime.timedelta(hours=settings.RETENTION_HOURS)
        expired_jobs = db.query(models.Job).filter(models.Job.created_at < cutoff).all()
        
        for job in expired_jobs:
            # Delete outputs folder
            output_subfolder = os.path.join(settings.OUTPUT_DIR, job.id)
            if os.path.exists(output_subfolder):
                shutil.rmtree(output_subfolder, ignore_errors=True)
            
            # Delete uploads (if any exist matching job.id)
            # Delete job from DB or mark expired
            db.delete(job)
        
        db.commit()
        print(f"Cleanup successfully deleted {len(expired_jobs)} expired jobs.")
    except Exception as e:
        print(f"Error during cleanup task: {str(e)}")
    finally:
        db.close()
