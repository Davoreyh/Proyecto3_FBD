#importaciones
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pymongo import MongoClient
from datetime import datetime
import os

from pymongo.errors import PyMongoError

app = FastAPI()
client = MongoClient(os.environ["MONGO_URI"], serverSelectionTimeoutMS=5000)
db = client[os.environ["MONGO_DB"]]


@app.get("/")
def health():
    try:
        db.command("ping")
    except PyMongoError:
        raise HTTPException(
            status_code=503, detail="MongoDB no disponible"
        ) from None

    return {"estado": "API funcionando correctamente"}