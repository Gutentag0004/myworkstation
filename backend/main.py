import asyncio
import fcntl
import json
import mimetypes
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

import httpx
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from starlette.background import BackgroundTask

from .comfy import Comfy

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.getenv("BATCH_DATA_DIR", ROOT / "data")).resolve()
COMFY_URL = os.getenv("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
FORMATS = {"PNG": (".png", "image/png"), "JPEG": (".jpg", "image/jpeg"), "WEBP": (".webp", "image/webp")}
MAX_FILES = 20
MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_DESCRIPTION = 4000


@contextmanager
def database():
    conn = sqlite3.connect(DATA / "studio.sqlite3")
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def initialize():
    with database() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS batches (
                id TEXT PRIMARY KEY, created REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches(id),
                position INTEGER NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL,
                input_file TEXT NOT NULL, mime TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued', started REAL, prompt_id TEXT,
                error TEXT, outputs TEXT NOT NULL DEFAULT '[]'
            );
            CREATE INDEX IF NOT EXISTS jobs_batch_position ON jobs(batch_id, position);
            CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
        """)
        conn.execute(
            "UPDATE jobs SET status = 'failed', error = ? WHERE status = 'submitting'",
            ("服务在提交时中断，提交结果未知。请先检查 ComfyUI 队列。",),
        )
        conn.execute("UPDATE jobs SET status = 'queued' WHERE status = 'uploading'")


def next_job():
    with database() as conn:
        job = conn.execute("""
            SELECT jobs.* FROM jobs JOIN batches ON batches.id = jobs.batch_id
            WHERE status IN ('queued', 'processing')
            ORDER BY (status = 'processing') DESC, batches.created, position
            LIMIT 1
        """).fetchone()
        if job and job["status"] == "queued":
            conn.execute("UPDATE jobs SET status = 'uploading' WHERE id = ?", (job["id"],))
        return job


async def save_outputs(comfy, job, images):
    artifacts = []
    folder = DATA / job["batch_id"] / job["id"]
    folder.mkdir(exist_ok=True)
    for index, image in enumerate(images, start=1):
        original = Path(image["filename"]).name
        name = f"{index:02d}-{original}"
        params = {
            "filename": image["filename"],
            "subfolder": image.get("subfolder", ""),
            "type": image.get("type", "output"),
        }
        target = folder / name
        temporary = folder / f".{index}.part"
        try:
            async with comfy.client.stream("GET", "/view", params=params) as response:
                response.raise_for_status()
                with temporary.open("wb") as output:
                    async for chunk in response.aiter_bytes():
                        output.write(chunk)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        artifacts.append(name)
    return artifacts


async def process_jobs(comfy):
    while True:
        job = next_job()
        if not job:
            await asyncio.sleep(0.5)
            continue
        job_id = job["id"]
        try:
            prompt_id, started = job["prompt_id"], job["started"]
            if not prompt_id:
                graph = await comfy.prepare(
                    DATA / job["batch_id"] / job["input_file"],
                    job["mime"], job["description"], job_id,
                )
                started = time.time()
                with database() as conn:
                    conn.execute("UPDATE jobs SET status = 'submitting' WHERE id = ?", (job_id,))
                prompt_id = await comfy.submit(graph)
                with database() as conn:
                    conn.execute(
                        "UPDATE jobs SET status = 'processing', prompt_id = ?, started = ? WHERE id = ?",
                        (prompt_id, started, job_id),
                    )
            images = await comfy.wait_for_images(prompt_id, started)
            artifacts = await save_outputs(comfy, job, images)
            with database() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'done', outputs = ? WHERE id = ?",
                    (json.dumps(artifacts), job_id),
                )
        except (httpx.HTTPError, OSError, RuntimeError, KeyError, TypeError, ValueError) as exc:
            message = str(exc).strip() or type(exc).__name__
            with database() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'failed', error = ? WHERE id = ?",
                    (message[:1200], job_id),
                )


@asynccontextmanager
async def lifespan(app):
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("此数据目录已由另一个工作台进程使用，请使用单个 Uvicorn worker") from exc
        initialize()
        async with httpx.AsyncClient(base_url=COMFY_URL, timeout=30, trust_env=False) as client:
            app.state.comfy = Comfy(client)
            worker = asyncio.create_task(process_jobs(app.state.comfy))
            try:
                yield
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker


app = FastAPI(title="图像工作台", lifespan=lifespan)


@app.get("/api/health")
async def health():
    try:
        response = await app.state.comfy.client.get("/system_stats", timeout=3)
        connected = response.is_success
    except httpx.HTTPError:
        connected = False
    return {"comfy_connected": connected}


def serialize_job(job):
    outputs = json.loads(job["outputs"])
    return {
        "id": job["id"],
        "name": job["name"],
        "description": job["description"],
        "status": "processing" if job["status"] in ("uploading", "submitting") else job["status"],
        "error": job["error"],
        "outputs": [
            {"name": name, "url": f"/api/batches/{job['batch_id']}/jobs/{job['id']}/files/{index}"}
            for index, name in enumerate(outputs)
        ],
    }


def serialize_batch(conn, batch):
    jobs = conn.execute(
        "SELECT * FROM jobs WHERE batch_id = ? ORDER BY position", (batch["id"],)
    ).fetchall()
    return {
        "id": batch["id"], "created": batch["created"],
        "jobs": [serialize_job(job) for job in jobs],
        "download_url": f"/api/batches/{batch['id']}/download",
    }


@app.get("/api/batches")
def list_batches():
    with database() as conn:
        batches = conn.execute("SELECT * FROM batches ORDER BY created DESC LIMIT 30").fetchall()
        return [serialize_batch(conn, batch) for batch in batches]


def store_image(upload, folder, job_id):
    temp = folder / f"{job_id}.upload"
    with temp.open("wb") as output:
        total = 0
        while chunk := upload.file.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_BYTES:
                raise HTTPException(413, f"{upload.filename} 超过 20 MB")
            output.write(chunk)
    try:
        with Image.open(temp) as image:
            if image.format not in FORMATS or image.width * image.height > MAX_PIXELS:
                raise ValueError
            suffix, mime = FORMATS[image.format]
            image.verify()
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError) as exc:
        raise HTTPException(422, f"{upload.filename} 不是有效的 PNG、JPG 或 WebP，或超过 4000 万像素") from exc
    filename = f"{job_id}{suffix}"
    temp.rename(folder / filename)
    return filename, mime


@app.post("/api/batches", status_code=201)
def create_batch(files: list[UploadFile] = File(), descriptions: str = Form()):
    try:
        texts = json.loads(descriptions)
    except ValueError as exc:
        raise HTTPException(422, "描述必须是 JSON 字符串数组") from exc
    if not 1 <= len(files) <= MAX_FILES:
        raise HTTPException(422, "每批支持 1 至 20 张图片")
    if (
        not isinstance(texts, list) or len(texts) != len(files)
        or any(not isinstance(value, str) or not 1 <= len(value.strip()) <= MAX_DESCRIPTION for value in texts)
    ):
        raise HTTPException(422, "请为每张图片提供 1 至 4000 字符的描述")
    batch_id = uuid4().hex
    folder = DATA / batch_id
    folder.mkdir()
    try:
        jobs = []
        for position, (upload, description) in enumerate(zip(files, texts), start=1):
            job_id = uuid4().hex
            filename, mime = store_image(upload, folder, job_id)
            name = Path((upload.filename or filename).replace("\\", "/")).name[:240] or filename
            jobs.append((job_id, batch_id, position, name, description.strip(), filename, mime))
        with database() as conn:
            conn.execute("INSERT INTO batches VALUES (?, ?)", (batch_id, time.time()))
            conn.executemany("""
                INSERT INTO jobs (id, batch_id, position, name, description, input_file, mime)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, jobs)
            batch = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
            return serialize_batch(conn, batch)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise


@app.get("/api/batches/{batch_id}/jobs/{job_id}/files/{index}")
def download_file(batch_id: str, job_id: str, index: int):
    with database() as conn:
        job = conn.execute(
            "SELECT * FROM jobs WHERE batch_id = ? AND id = ? AND status = 'done'", (batch_id, job_id)
        ).fetchone()
    outputs = json.loads(job["outputs"]) if job else []
    if not 0 <= index < len(outputs):
        raise HTTPException(404, "结果不存在")
    name = outputs[index]
    path = DATA / batch_id / job_id / name
    if not path.is_file():
        raise HTTPException(404, "结果文件不存在")
    return FileResponse(path, filename=name, media_type=mimetypes.guess_type(name)[0])


@app.get("/api/batches/{batch_id}/download")
def download_batch(batch_id: str):
    with database() as conn:
        jobs = conn.execute(
            "SELECT * FROM jobs WHERE batch_id = ? AND status = 'done' ORDER BY position", (batch_id,)
        ).fetchall()
    if not jobs:
        raise HTTPException(404, "这批任务暂时没有可下载的结果")
    with tempfile.NamedTemporaryFile(suffix=".zip", dir=DATA, delete=False) as temporary:
        archive = Path(temporary.name)
    try:
        with ZipFile(archive, "w", compression=ZIP_STORED) as bundle:
            for job in jobs:
                for name in json.loads(job["outputs"]):
                    path = DATA / batch_id / job["id"] / name
                    if not path.is_file():
                        raise HTTPException(404, "结果文件不存在")
                    source = Path(job["name"]).stem
                    bundle.write(path, f"{job['position']:02d}-{source}/{name}")
    except Exception:
        archive.unlink(missing_ok=True)
        raise
    return FileResponse(
        archive, media_type="application/zip", filename=f"comfy-batch-{batch_id[:8]}.zip",
        background=BackgroundTask(archive.unlink, missing_ok=True),
    )


if (frontend := ROOT / "frontend" / "dist").is_dir():
    app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
