"""Bellek içi yayın kanalı, yalnızca Besu'suz geliştirme için (DKG_BOARD=http).
Normalde kurumlar Besu'daki DkgBoard sözleşmesini kullanır (besu_dkg.py).
Calistir: uvicorn board:app --port 9000"""
import threading

from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="DKG Bulletin Board")
_d, _lock = {}, threading.Lock()


class Msg(BaseModel):
    session: str
    round: int
    sender: int
    payload: dict


@app.post("/post")
def post(m: Msg):
    with _lock:  # her göndericinin ilk mesajı geçerli (sonradan değiştirilemez)
        _d.setdefault((m.session, m.round), {}).setdefault(m.sender, m.payload)
    return {"ok": True}


@app.get("/get")
def get(session: str, round: int):
    with _lock:
        return {str(k): v for k, v in _d.get((session, round), {}).items()}
