from fastapi import FastAPI
from app.db import pool

app = FastAPI(title="Payments Platform")

@app.get("/health")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}