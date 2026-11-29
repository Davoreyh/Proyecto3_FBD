import os
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError, OperationFailure, PyMongoError

app = FastAPI()
client = MongoClient(
    os.environ["MONGO_URI"], serverSelectionTimeoutMS=5000, tz_aware=True
)
db = client[os.environ["MONGO_DB"]]


@app.get("/")
def health():
    try:
        db.command("ping")
    except PyMongoError:
        raise HTTPException(status_code=503, detail="MongoDB no disponible")

    return {"estado": "API funcionando correctamente"}


# RF1: APEX valida el viaje y sus participantes en Oracle antes de llamar.
@app.post("/resenas", status_code=201)
def crear_resena(datos: dict):
    try:
        viaje = datos["viaje"]
        conductor = datos["conductor"]
        pasajero = datos["pasajero"]
        id_viaje = viaje["id_viaje"]
        id_conductor = conductor["id_est"]
        id_pasajero = pasajero["id_est"]
        fecha_inicio = datetime.fromisoformat(viaje["fecha_inicio"].replace("Z", "+00:00"))
        calificacion = datos["calificacion"]
        comentario = datos["comentario"]
    except (KeyError, TypeError, AttributeError, ValueError):
        raise HTTPException(status_code=422, detail="Datos de reseña incompletos o inválidos")

    for identificador in (id_viaje, id_conductor, id_pasajero):
        if type(identificador) is not int or not 0 < identificador < 2**63:
            raise HTTPException(status_code=422, detail="Identificador inválido")

    if id_pasajero == id_conductor:
        raise HTTPException(status_code=403, detail="El conductor y el pasajero deben ser distintos")
    if type(calificacion) is not int or not 1 <= calificacion <= 5:
        raise HTTPException(status_code=422, detail="La calificación debe ser un entero de 1 a 5")
    if not isinstance(comentario, str) or not 1 <= len(comentario.strip()) <= 1000:
        raise HTTPException(status_code=422, detail="El comentario debe tener de 1 a 1000 caracteres")
    if fecha_inicio.utcoffset() is None:
        raise HTTPException(status_code=422, detail="La fecha de inicio necesita zona horaria")

    viaje["fecha_inicio"] = fecha_inicio
    documento = {
        "viaje": viaje,
        "conductor": conductor,
        "pasajero": pasajero,
        "calificacion": calificacion,
        "comentario": comentario.strip(),
        "fecha_creacion": datetime.now(timezone.utc),
        "estado": "PUBLICADA",
        "destacada": False,
        "utilidad": 0,
    }

    try:
        viaje_valido = db.viajes.find_one(
            {
                "_id": id_viaje,
                "conductor.id_est": id_conductor,
                "pasajeros": id_pasajero,
                "fecha_fin": {"$type": "date"},
            },
            {"_id": 1},
        )
        if viaje_valido is None:
            raise HTTPException(status_code=403, detail="Viaje completado no disponible para el pasajero")
        resultado = db.resenas.insert_one(documento)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Ya existe una reseña para este viaje")
    except OperationFailure as error:
        if error.code == 121:
            raise HTTPException(status_code=422, detail="La reseña no cumple el esquema")
        raise HTTPException(status_code=503, detail="No se pudo guardar la reseña")
    except PyMongoError:
        raise HTTPException(status_code=503, detail="No se pudo guardar la reseña")

    return {"_id": str(resultado.inserted_id)}

# RF4: consulta pública de reseñas.
@app.get("/conductores/{id}/resenas")
def listar_resenas(id: int, pagina: int = 1, tamano: int = 10, orden: str = "fecha"):
    if not 0 < id < 2**63 or not 1 <= pagina < 2**31 or not 1 <= tamano <= 100:
        raise HTTPException(status_code=422, detail="ID o paginación inválidos")
    if orden not in ("fecha", "utilidad"):
        raise HTTPException(status_code=422, detail="Ordena por fecha o utilidad")

    filtro = {"conductor.id_est": id, "estado": "PUBLICADA"}
    ordenamiento = [("fecha_creacion", -1), ("_id", -1)]
    if orden == "utilidad":
        ordenamiento.insert(0, ("utilidad", -1))

    campos = {
        "fecha_creacion": 1,
        "calificacion": 1,
        "comentario": 1,
        "pasajero.nombre": 1,
        "respuesta": 1,
    }
    try:
        total = db.resenas.count_documents(filtro)
        items = list(
            db.resenas.find(filtro, campos)
            .sort(ordenamiento)
            .skip((pagina - 1) * tamano)
            .limit(tamano)
        )
    except PyMongoError:
        raise HTTPException(status_code=503, detail="No se pudieron consultar las reseñas")

    for item in items:
        item["_id"] = str(item["_id"])
        item.setdefault("respuesta", None)

    return {"items": items, "total": total, "pagina": pagina, "tamano": tamano}