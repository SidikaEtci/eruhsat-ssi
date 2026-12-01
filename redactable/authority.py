"""Trapdoor Authority servisi. Calistir: AUTH_ID=1 uvicorn authority:app --port 9001"""
import json, os, time
from pathlib import Path
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import tch
from consortium import NAMES

AUTH_ID = int(os.environ["AUTH_ID"])
DATA = Path(__file__).parent / "data"
pk = tch.PublicKey.from_dict(json.loads((DATA / "pub.json").read_text()))
s_i = int(json.loads((DATA / "shares" / f"share_{AUTH_ID}.json").read_text())["s"], 16)
LOG = DATA / f"authority_{AUTH_ID}.log"

app = FastAPI(title=f"Authority {AUTH_ID}: {NAMES[AUTH_ID]}")


class Req(BaseModel):
    m: str       # eski mesaj
    m_new: str   # yeni mesaj
    h: str       # hash (hex)
    r: str       # mevcut rastgelelik (hex)
    reason: str  # duzeltme gerekcesi


@app.get("/health")
def health():
    return {"id": AUTH_ID, "name": NAMES[AUTH_ID]}


@app.post("/partial")
def partial(q: Req):
    h, r = int(q.h, 16), int(q.r, 16)
    if not tch.verify(pk, q.m, h, r):
        raise HTTPException(400, "Kayıt zincirdeki hash ile uyuşmuyor")
    # Gercekte burada insan/kural motoru onayi olur. Prototipte: gerekce zorunlu.
    if len(q.reason.strip()) < 5:
        raise HTTPException(403, "Onay vermedi: gerekçe yetersiz (en az 5 karakter)")
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.time(), "reason": q.reason, "h": q.h[:16]}, ensure_ascii=False) + "\n")
    return tch.par_adapt(pk, AUTH_ID, s_i, h, q.m_new)
