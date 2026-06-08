import os
import sqlite3
import httpx
from datetime import datetime
from contextlib import contextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import Response

app = FastAPI(title="Telegram Notes Backend")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
DB_PATH = os.environ.get("DB_PATH", "messages.db")


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                date INTEGER NOT NULL,
                text TEXT,
                voice_file_id TEXT,
                fetched INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(chat_id, message_id)
            )
        """)


@app.on_event("startup")
async def startup():
    init_db()


@app.get("/")
@app.get("/health")
async def health():
    return {"status": "ok", "service": "telegram-notes"}


@app.post("/webhook")
async def webhook(request: Request):
    data = await request.json()
    message = data.get("message") or data.get("edited_message")
    if not message:
        return {"ok": True}

    sender = message.get("from", {})
    if sender.get("is_bot"):
        return {"ok": True}

    message_id = message.get("message_id")
    chat_id = message.get("chat", {}).get("id")
    date = message.get("date")
    text = message.get("text") or message.get("caption")
    voice_file_id = None

    if voice := message.get("voice"):
        voice_file_id = voice.get("file_id")
    elif audio := message.get("audio"):
        voice_file_id = audio.get("file_id")

    with get_db() as db:
        db.execute(
            """INSERT OR IGNORE INTO messages
               (message_id, chat_id, date, text, voice_file_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (message_id, chat_id, date, text, voice_file_id, datetime.utcnow().isoformat()),
        )

    return {"ok": True}


@app.get("/messages")
async def get_messages():
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM messages WHERE fetched = 0 ORDER BY date ASC"
        ).fetchall()
        if rows:
            ids = [r["id"] for r in rows]
            db.execute(
                f"UPDATE messages SET fetched = 1 WHERE id IN ({','.join('?' * len(ids))})",
                ids,
            )

    domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "localhost:8000")
    messages = []
    for r in rows:
        msg = dict(r)
        if msg.get("voice_file_id"):
            msg["voice_url"] = f"https://{domain}/voice/{msg['voice_file_id']}"
        messages.append(msg)

    return {"messages": messages, "count": len(messages)}


@app.get("/voice/{file_id}")
async def get_voice(file_id: str):
    if not TELEGRAM_TOKEN:
        raise HTTPException(503, "TELEGRAM_TOKEN not configured")

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getFile",
            params={"file_id": file_id},
        )
        resp.raise_for_status()
        file_path = resp.json()["result"]["file_path"]

        file_resp = await client.get(
            f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}/{file_path}"
        )
        file_resp.raise_for_status()

    content_type = file_resp.headers.get("content-type", "audio/ogg")
    return Response(content=file_resp.content, media_type=content_type)


@app.post("/setup")
async def setup_webhook():
    """Подключает бота к Telegram через webhook. Вызвать один раз после деплоя."""
    if not TELEGRAM_TOKEN:
        raise HTTPException(503, "TELEGRAM_TOKEN not configured")

    domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN")
    if not domain:
        raise HTTPException(400, "RAILWAY_PUBLIC_DOMAIN not set — запусти на Railway")

    webhook_url = f"https://{domain}/webhook"
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/setWebhook",
            json={"url": webhook_url},
        )
    return resp.json()
