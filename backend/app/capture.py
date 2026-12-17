"""Bounded, in-memory transcription of instructor-authorized audio."""

import os
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

router = APIRouter()
capacity = BoundedSemaphore(1)
LIMIT = 48_000_000


@lru_cache(maxsize=1)
def model(path):
    from faster_whisper import WhisperModel

    return WhisperModel(path, device="cpu", compute_type="int8", local_files_only=True)


def stamp(seconds):
    mins, ms = divmod(round(seconds * 1000), 60000)
    hours, minutes = divmod(mins, 60)
    return f"{hours:02}:{minutes:02}:{ms // 1000:02}.{ms % 1000:03}"


def transcribe(audio):
    path = os.getenv("TF_WHISPER_MODEL", "")
    if not path or not Path(path).is_dir():
        raise HTTPException(
            503, "Install the local speech model and set TF_WHISPER_MODEL."
        )
    try:
        import av
        import numpy as np

        with av.open(audio, format="webm") as container:
            if not container.streams.audio or container.streams.video:
                raise HTTPException(422, "Expected an audio-only WebM recording.")
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            samples = BytesIO()
            for frame in container.decode(audio=0):
                frame.pts = None
                for part in resampler.resample(frame):
                    samples.write(part.to_ndarray().tobytes())
                if samples.tell() > 16000 * 2 * 7200:
                    raise HTTPException(413, "Capture is limited to two hours.")
            for part in resampler.resample(None):
                samples.write(part.to_ndarray().tobytes())
        if samples.tell() < 16000:
            raise HTTPException(422, "Record at least one second of speech.")
        speech = (
            np.frombuffer(samples.getbuffer(), dtype=np.int16).astype(np.float32)
            / 32768
        )
        segments, _ = model(path).transcribe(
            speech, vad_filter=True, beam_size=2, condition_on_previous_text=False
        )
        lines = [
            f"{stamp(s.start)} --> {stamp(s.end)}\n{s.text.strip()}"
            for s in segments
            if s.text.strip()
        ]
    except ImportError:
        raise HTTPException(
            503, "Install requirements-capture.txt on the server."
        ) from None
    except (OSError, RuntimeError, ValueError, EOFError):
        raise HTTPException(
            422,
            "Could not transcribe the audio. Check WebM input and local model files.",
        ) from None
    if not lines:
        raise HTTPException(422, "No speech detected. Check microphone and tab sound.")
    return {"text": "WEBVTT\n\n" + "\n\n".join(lines)}


@router.post("/api/v1/meetings/transcribe")
async def speech_to_text(request: Request):
    if (
        request.headers.get("content-type", "").split(";")[0] != "audio/webm"
        or request.headers.get("x-capture-consent") != "confirmed"
    ):
        raise HTTPException(422, "Confirm recording permission and send WebM audio.")
    if not capacity.acquire(blocking=False):
        raise HTTPException(
            429, "The transcription worker is busy. Keep this tab open and retry."
        )
    try:
        with BytesIO() as audio:
            async for block in request.stream():
                if audio.tell() + len(block) > LIMIT:
                    raise HTTPException(413, "Capture exceeds 48 MB.")
                audio.write(block)
            audio.seek(0)
            return await run_in_threadpool(transcribe, audio)
    finally:
        capacity.release()
