import os
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError, OperationFailure, PyMongoError
from bson import ObjectId
from datetime import date, datetime, timezone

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

# RF2: editar texto y calificación de una reseña

@app.patch("/resenas/{id}")
def editar_resena(id: str, datos: dict, id_pasajero: int):
    validar_id_estudiante(id_pasajero)
    calificacion = datos.get("calificacion")
    validar_calificacion(calificacion)
    comentario = validar_texto(datos.get("comentario"), 1000)

    actualizar_resena(
        id,
        {
            "pasajero.id_est": id_pasajero,
            "estado": {"$ne": "ELIMINADA_CONDUCTOR"},
        },
        {
            "$set": {
                "calificacion": calificacion,
                "comentario": comentario,
                "fecha_actualizacion": datetime.now(timezone.utc),
            }
        },
    )
    return {"_id": id, "mensaje": "Reseña actualizada"}


# RF3: eliminar una reseña propia

@app.delete("/resenas/{id}")
def eliminar_resena_pasajero(id: str, id_pasajero: int):
    validar_id_estudiante(id_pasajero)
    actualizar_resena(
        id,
        {"pasajero.id_est": id_pasajero, "estado": "PUBLICADA"},
        {
            "$set": {
                "estado": "ELIMINADA_PASAJERO",
                "eliminacion": {
                    "eliminada_por": "PASAJERO",
                    "fecha": datetime.now(timezone.utc),
                },
            }
        },
    )
    return {"_id": id, "estado": "ELIMINADA_PASAJERO"}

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

# RF5: historial de reseñas escritas por el pasajero

@app.get("/pasajeros/{id}/historial-resenas")
def historial_pasajero(id: int):
    return consultar_historial("pasajero.id_est", id, "fecha")


# RF6: calificar a un pasajero de un viaje completado

@app.post("/calificaciones-pasajeros", status_code=201)
def calificar_pasajero(datos: dict):
    id_viaje = datos.get("id_viaje")
    id_conductor = datos.get("id_conductor")
    id_pasajero = datos.get("id_pasajero")
    calificacion = datos.get("calificacion")
    comentario = datos.get("comentario")

    for identificador in (id_viaje, id_conductor, id_pasajero):
        validar_id_estudiante(identificador)
    validar_calificacion(calificacion)

    if id_conductor == id_pasajero:
        raise HTTPException(
            status_code=422,
            detail="El conductor y el pasajero deben ser distintos",
        )
    if comentario is not None:
        comentario = validar_texto(comentario, 300)

    try:
        viaje = db.viajes.find_one({
            "_id": id_viaje,
            "conductor.id_est": id_conductor,
            "pasajeros": id_pasajero,
            "fecha_fin": {"$type": "date"},
        })
        if viaje is None:
            raise HTTPException(
                status_code=403,
                detail="Viaje completado no disponible para estos participantes",
            )

        pasajero = db.usuarios.find_one(
            {"_id": id_pasajero},
            {"nombre": 1, "apellido": 1},
        )
        if pasajero is None:
            raise HTTPException(status_code=404, detail="Pasajero no encontrado")

        nombre_pasajero = pasajero["nombre"] + " " + pasajero["apellido"]
        resultado = db.calificaciones_pasajeros.insert_one({
            "viaje": {
                "id_viaje": id_viaje,
                "fecha_inicio": viaje["fecha_inicio"],
            },
            "conductor": viaje["conductor"],
            "pasajero": {
                "id_est": id_pasajero,
                "nombre": nombre_pasajero,
            },
            "calificacion": calificacion,
            "comentario": comentario,
            "fecha_creacion": datetime.now(timezone.utc),
        })
    except DuplicateKeyError:
        raise HTTPException(
            status_code=409,
            detail="Este pasajero ya fue calificado en ese viaje",
        )
    except PyMongoError:
        raise HTTPException(status_code=503, detail="No se pudo guardar la calificación")

    return {"_id": str(resultado.inserted_id)}


@app.get("/pasajeros/{id}/calificaciones")
def listar_calificaciones_pasajero(id: int):
    validar_id_estudiante(id)
    try:
        calificaciones = list(
            db.calificaciones_pasajeros.find(
                {"pasajero.id_est": id},
                {
                    "conductor.nombre": 1,
                    "calificacion": 1,
                    "comentario": 1,
                    "fecha_creacion": 1,
                },
            ).sort([("fecha_creacion", -1), ("_id", -1)])
        )
    except PyMongoError:
        raise HTTPException(
            status_code=503,
            detail="No se pudieron consultar las calificaciones",
        )

    for calificacion in calificaciones:
        calificacion["_id"] = str(calificacion["_id"])

    return calificaciones


# RF7: agregar o editar la respuesta del conductor

@app.put("/resenas/{id}/respuesta")
def responder_resena(id: str, datos: dict, id_conductor: int):
    validar_id_estudiante(id_conductor)
    texto = validar_texto(datos.get("texto"), 1000)
    ahora = datetime.now(timezone.utc)

    actualizar_resena(
        id,
        {"conductor.id_est": id_conductor, "estado": "PUBLICADA"},
        [
            {
                "$set": {
                    "respuesta": {
                        "texto": {"$literal": texto},
                        "fecha_creacion": {
                            "$ifNull": ["$respuesta.fecha_creacion", ahora]
                        },
                        "fecha_actualizacion": {
                            "$cond": [
                                {"$eq": [{"$type": "$respuesta"}, "object"]},
                                ahora,
                                None,
                            ]
                        },
                    }
                }
            }
        ],
    )
    return {"_id": id, "mensaje": "Respuesta guardada"}


# RF8: retirar una reseña del perfil del conductor

@app.delete("/resenas/{id}/moderacion")
def eliminar_resena_conductor(id: str, id_conductor: int):
    validar_id_estudiante(id_conductor)
    actualizar_resena(
        id,
        {"conductor.id_est": id_conductor, "estado": "PUBLICADA"},
        {
            "$set": {
                "estado": "ELIMINADA_CONDUCTOR",
                "eliminacion": {
                    "eliminada_por": "CONDUCTOR",
                    "fecha": datetime.now(timezone.utc),
                },
            }
        },
    )
    return {"_id": id, "estado": "ELIMINADA_CONDUCTOR"}


# RF9: historial de reseñas recibidas por el conductor

@app.get("/conductores/{id}/historial-resenas")
def historial_conductor(id: int, orden: str = "fecha"):
    if orden not in ("fecha", "calificacion"):
        raise HTTPException(
            status_code=422,
            detail="El orden debe ser fecha o calificacion",
        )

    resenas = consultar_historial("conductor.id_est", id, orden)
    for resena in resenas:
        if resena["estado"] == "PUBLICADA" and resena.get("destacada"):
            resena["estado_mostrado"] = "DESTACADA"
        else:
            resena["estado_mostrado"] = resena["estado"]

    return resenas

# Funciones compartidas por las operaciones de reseñas

def validar_id_estudiante(id_est):
    if type(id_est) is not int or not 0 < id_est < 2**63:
        raise HTTPException(status_code=422, detail="ID inválido")


def validar_calificacion(calificacion):
    if type(calificacion) is not int or not 1 <= calificacion <= 5:
        raise HTTPException(
            status_code=422,
            detail="La calificación debe ser un entero de 1 a 5",
        )


def validar_texto(texto, limite):
    if not isinstance(texto, str) or not 1 <= len(texto.strip()) <= limite:
        raise HTTPException(
            status_code=422,
            detail=f"El texto debe tener entre 1 y {limite} caracteres",
        )
    return texto.strip()


def actualizar_resena(id, filtro, cambios):
    if not ObjectId.is_valid(id):
        raise HTTPException(status_code=422, detail="ID de reseña inválido")

    filtro["_id"] = ObjectId(id)
    try:
        resultado = db.resenas.update_one(filtro, cambios)
    except PyMongoError:
        raise HTTPException(status_code=503, detail="No se pudo actualizar la reseña")

    if resultado.matched_count == 0:
        raise HTTPException(
            status_code=404,
            detail="No hay una reseña disponible para esta operación",
        )


def consultar_historial(campo, id, orden):
    validar_id_estudiante(id)
    ordenamiento = [("fecha_creacion", -1), ("_id", -1)]
    if orden == "calificacion":
        ordenamiento.insert(0, ("calificacion", -1))

    try:
        resenas = list(db.resenas.find({campo: id}).sort(ordenamiento))
    except PyMongoError:
        raise HTTPException(status_code=503, detail="No se pudo consultar el historial")

    for resena in resenas:
        resena["_id"] = str(resena["_id"])
        resena["respondida"] = isinstance(resena.get("respuesta"), dict)

    return resenas

#------------------------------------------REQUERIMIENTOS FUNCIONALES DE CONSULTA----------------------------------------------

# RFC1: top 10 de conductores por calificación
@app.get("/reportes/top-conductores")
def top_conductores(desde: date, hasta: date, zona: str = ""):
    if hasta <= desde:
        raise HTTPException(
            status_code=422,
            detail="La fecha hasta debe ser posterior a desde",
        )

    inicio = datetime(desde.year, desde.month, desde.day, tzinfo=timezone.utc)
    fin = datetime(hasta.year, hasta.month, hasta.day, tzinfo=timezone.utc)

    pipeline = [
        {
            "$match": {
                "estado": "PUBLICADA",
                "fecha_creacion": {"$gte": inicio, "$lt": fin},
            }
        },
        {
            "$group": {
                "_id": "$conductor.id_est",
                "nombre": {"$first": "$conductor.nombre"},
                "promedio": {"$avg": "$calificacion"},
                "total_resenas": {"$sum": 1},
            }
        },
        {
            "$lookup": {
                "from": "usuarios",
                "localField": "_id",
                "foreignField": "_id",
                "as": "u",
            }
        },
        {"$unwind": "$u"},
    ]

    if zona.strip():
        pipeline.append({"$match": {"u.zona_tarifaria": zona.strip()}})

    pipeline.extend([
        {"$sort": {"promedio": -1, "total_resenas": -1, "_id": 1}},
        {"$limit": 10},
        {
            "$lookup": {
                "from": "viajes",
                "let": {"idConductor": "$_id"},
                "pipeline": [
                    {
                        "$match": {
                            "$expr": {
                                "$and": [
                                    {"$eq": ["$conductor.id_est", "$$idConductor"]},
                                    {"$gte": ["$fecha_fin", inicio]},
                                    {"$lt": ["$fecha_fin", fin]},
                                ]
                            }
                        }
                    },
                    {"$count": "n"},
                ],
                "as": "v",
            }
        },
        {
            "$project": {
                "_id": 0,
                "id_conductor": "$_id",
                "nombre": 1,
                "zona": "$u.zona_tarifaria",
                "promedio": {"$round": ["$promedio", 2]},
                "total_resenas": 1,
                "viajes_completados": {
                    "$ifNull": [{"$arrayElemAt": ["$v.n", 0]}, 0]
                },
            }
        },
    ])

    try:
        return list(db.resenas.aggregate(pipeline))
    except PyMongoError:
        raise HTTPException(
            status_code=503,
            detail="No se pudo consultar el top de conductores",
        )
        
# RFC2: evolución mensual de la reputación de un conductor
@app.get("/conductores/{id}/evolucion")
def evolucion_conductor(id: int, anio: int):
    if id <= 0 or not 1 <= anio <= 9998:
        raise HTTPException(status_code=422, detail="ID o año inválido")

    # Las 05:00 UTC corresponden a la medianoche en Bogotá para este rango.
    desde = datetime(anio, 1, 1, 5, tzinfo=timezone.utc)
    hasta = datetime(anio + 1, 1, 1, 5, tzinfo=timezone.utc)

    pipeline = [
        {
            "$match": {
                "conductor.id_est": id,
                "estado": "PUBLICADA",
                "fecha_creacion": {"$gte": desde, "$lt": hasta},
            }
        },
        {
            "$group": {
                "_id": {
                    "$month": {
                        "date": "$fecha_creacion",
                        "timezone": "America/Bogota",
                    }
                },
                "promedio": {"$avg": "$calificacion"},
                "total_resenas": {"$sum": 1},
            }
        },
        {"$sort": {"_id": 1}},
        {
            "$project": {
                "_id": 0,
                "mes": "$_id",
                "promedio": {"$round": ["$promedio", 2]},
                "total_resenas": 1,
            }
        },
    ]

    try:
        return list(db.resenas.aggregate(pipeline))
    except PyMongoError:
        raise HTTPException(
            status_code=503,
            detail="No se pudo consultar la evolución del conductor",
        )
        
# RFC3: perfil comparativo de conductores por universidad
@app.get("/reportes/conductores-por-universidad")
def conductores_por_universidad(universidad: str):
    universidad = universidad.strip()
    if not universidad:
        raise HTTPException(status_code=422, detail="Indica una universidad")

    pipeline = [
        {"$match": {"roles": "CONDUCTOR"}},
        {
            "$lookup": {
                "from": "resenas",
                "let": {"idConductor": "$_id"},
                "pipeline": [
                    {
                        "$match": {
                            "estado": "PUBLICADA",
                            "$expr": {"$eq": ["$conductor.id_est", "$$idConductor"]},
                        }
                    },
                    {
                        "$group": {
                            "_id": None,
                            "suma_calificaciones": {"$sum": "$calificacion"},
                            "total_resenas": {"$sum": 1},
                            "total_respondidas": {
                                "$sum": {
                                    "$cond": [
                                        {"$eq": [{"$type": "$respuesta"}, "object"]},
                                        1,
                                        0,
                                    ]
                                }
                            },
                        }
                    },
                ],
                "as": "resumen",
            }
        },
        {
            "$set": {
                "resumen": {
                    "$ifNull": [
                        {"$arrayElemAt": ["$resumen", 0]},
                        {
                            "suma_calificaciones": 0,
                            "total_resenas": 0,
                            "total_respondidas": 0,
                        },
                    ]
                }
            }
        },
        {
            "$group": {
                "_id": {"$ifNull": ["$zona_tarifaria", None]},
                "suma_zonal": {"$sum": "$resumen.suma_calificaciones"},
                "total_zonal": {"$sum": "$resumen.total_resenas"},
                "conductores": {
                    "$push": {
                        "id_conductor": "$_id",
                        "nombre": {"$concat": ["$nombre", " ", "$apellido"]},
                        "universidad": "$universidad",
                        "resumen": "$resumen",
                    }
                },
            }
        },
        {"$unwind": "$conductores"},
        {"$match": {"conductores.universidad": universidad}},
        {
            "$set": {
                "promedio_conductor": {
                    "$cond": [
                        {"$gt": ["$conductores.resumen.total_resenas", 0]},
                        {
                            "$divide": [
                                "$conductores.resumen.suma_calificaciones",
                                "$conductores.resumen.total_resenas",
                            ]
                        },
                        None,
                    ]
                },
                "promedio_zonal": {
                    "$cond": [
                        {"$and": [
                            {"$ne": ["$_id", None]},
                            {"$gt": ["$total_zonal", 0]},
                        ]},
                        {"$divide": ["$suma_zonal", "$total_zonal"]},
                        None,
                    ]
                },
            }
        },
        {
            "$project": {
                "_id": 0,
                "id_conductor": "$conductores.id_conductor",
                "nombre": "$conductores.nombre",
                "universidad": "$conductores.universidad",
                "zona": "$_id",
                "promedio": {"$round": ["$promedio_conductor", 2]},
                "total_resenas": "$conductores.resumen.total_resenas",
                "porcentaje_respondidas": {
                    "$cond": [
                        {"$gt": ["$conductores.resumen.total_resenas", 0]},
                        {
                            "$round": [
                                {
                                    "$multiply": [
                                        {
                                            "$divide": [
                                                "$conductores.resumen.total_respondidas",
                                                "$conductores.resumen.total_resenas",
                                            ]
                                        },
                                        100,
                                    ]
                                },
                                2,
                            ]
                        },
                        None,
                    ]
                },
                "promedio_zonal": {"$round": ["$promedio_zonal", 2]},
                "debajo_del_promedio_zonal": {
                    "$cond": [
                        {"$and": [
                            {"$ne": ["$promedio_conductor", None]},
                            {"$ne": ["$promedio_zonal", None]},
                        ]},
                        {"$lt": ["$promedio_conductor", "$promedio_zonal"]},
                        None,
                    ]
                },
            }
        },
        {"$sort": {"promedio": -1, "nombre": 1, "id_conductor": 1}},
    ]

    try:
        return list(db.usuarios.aggregate(pipeline))
    except PyMongoError:
        raise HTTPException(
            status_code=503,
            detail="No se pudo consultar el comparativo por universidad",
        )


#------------------------------------------REQUERIMIENTOS FUNCIONALES DE ANALITICA----------------------------------------------

# RFA1: tablero de reputación del conductor
@app.get("/conductores/{id}/tablero")
def tablero_conductor(id: int, desde: date, hasta: date):
    if id <= 0 or hasta <= desde:
        raise HTTPException(status_code=422, detail="ID o rango de fechas inválido")

    # Medianoche de Bogotá expresada en UTC
    inicio = datetime(desde.year, desde.month, desde.day, 5, tzinfo=timezone.utc)
    fin = datetime(hasta.year, hasta.month, hasta.day, 5, tzinfo=timezone.utc)

    pipeline = [
        {
            "$match": {
                "conductor.id_est": id,
                "fecha_creacion": {"$gte": inicio, "$lt": fin},
            }
        },
        {
            "$facet": {
                "resumen": [
                    {
                        "$group": {
                            "_id": None,
                            "promedio_general": {
                                "$avg": {
                                    "$cond": [
                                        {"$eq": ["$estado", "PUBLICADA"]},
                                        "$calificacion",
                                        None,
                                    ]
                                }
                            },
                            "total_resenas": {"$sum": 1},
                            "total_respondidas": {
                                "$sum": {
                                    "$cond": [
                                        {"$eq": [{"$type": "$respuesta"}, "object"]},
                                        1,
                                        0,
                                    ]
                                }
                            },
                            "total_eliminadas": {
                                "$sum": {
                                    "$cond": [
                                        {
                                            "$in": [
                                                "$estado",
                                                ["ELIMINADA_PASAJERO", "ELIMINADA_CONDUCTOR"],
                                            ]
                                        },
                                        1,
                                        0,
                                    ]
                                }
                            },
                        }
                    },
                    {
                        "$project": {
                            "_id": 0,
                            "promedio_general": {"$round": ["$promedio_general", 2]},
                            "total_resenas": 1,
                            "total_eliminadas": 1,
                            "porcentaje_respondidas": {
                                "$round": [
                                    {
                                        "$multiply": [
                                            {"$divide": ["$total_respondidas", "$total_resenas"]},
                                            100,
                                        ]
                                    },
                                    2,
                                ]
                            },
                        }
                    },
                ],
                "evolucion": [
                    {"$match": {"estado": "PUBLICADA"}},
                    {
                        "$group": {
                            "_id": {
                                "$dateToString": {
                                    "format": "%Y-%m",
                                    "date": "$fecha_creacion",
                                    "timezone": "America/Bogota",
                                }
                            },
                            "promedio": {"$avg": "$calificacion"},
                            "total_resenas": {"$sum": 1},
                        }
                    },
                    {"$sort": {"_id": 1}},
                    {
                        "$project": {
                            "_id": 0,
                            "mes": "$_id",
                            "promedio": {"$round": ["$promedio", 2]},
                            "total_resenas": 1,
                        }
                    },
                ],
            }
        },
        {
            "$project": {
                "resumen": {
                    "$ifNull": [
                        {"$arrayElemAt": ["$resumen", 0]},
                        {
                            "promedio_general": None,
                            "total_resenas": 0,
                            "total_eliminadas": 0,
                            "porcentaje_respondidas": 0,
                        },
                    ]
                },
                "evolucion": 1,
            }
        },
    ]

    try:
        return next(db.resenas.aggregate(pipeline))
    except PyMongoError:
        raise HTTPException(
            status_code=503,
            detail="No se pudo consultar el tablero del conductor",
        )
        
# RFA2: tablero de reputación del pasajero
@app.get("/pasajeros/{id}/tablero")
def tablero_pasajero(id: int, desde: date, hasta: date):
    if not 0 < id < 2**63 or hasta <= desde:
        raise HTTPException(status_code=422, detail="ID o rango de fechas inválido")

    inicio = datetime(desde.year, desde.month, desde.day, 5, tzinfo=timezone.utc)
    fin = datetime(hasta.year, hasta.month, hasta.day, 5, tzinfo=timezone.utc)

    pipeline = [
        {"$match": {"_id": id}},
        {
            "$lookup": {
                "from": "resenas",
                "let": {"pasajero": "$_id"},
                "pipeline": [
                    {
                        "$match": {
                            "fecha_creacion": {"$gte": inicio, "$lt": fin},
                            "$expr": {"$eq": ["$pasajero.id_est", "$$pasajero"]},
                        }
                    },
                    {
                        "$group": {
                            "_id": None,
                            "total_resenas_escritas": {"$sum": 1},
                            "promedio_otorgado": {"$avg": "$calificacion"},
                            "total_resenas_respondidas": {
                                "$sum": {
                                    "$cond": [
                                        {"$eq": [{"$type": "$respuesta"}, "object"]},
                                        1,
                                        0,
                                    ]
                                }
                            },
                        }
                    },
                ],
                "as": "escritas",
            }
        },
        {
            "$lookup": {
                "from": "calificaciones_pasajeros",
                "let": {"pasajero": "$_id"},
                "pipeline": [
                    {
                        "$match": {
                            "fecha_creacion": {"$gte": inicio, "$lt": fin},
                            "$expr": {"$eq": ["$pasajero.id_est", "$$pasajero"]},
                        }
                    },
                    {
                        "$group": {
                            "_id": None,
                            "promedio_recibido": {"$avg": "$calificacion"},
                        }
                    },
                ],
                "as": "recibidas",
            }
        },
        {
            "$project": {
                "_id": 0,
                "id_pasajero": "$_id",
                "total_resenas_escritas": {
                    "$ifNull": [
                        {"$arrayElemAt": ["$escritas.total_resenas_escritas", 0]},
                        0,
                    ]
                },
                "promedio_otorgado": {
                    "$round": [
                        {"$ifNull": [{"$arrayElemAt": ["$escritas.promedio_otorgado", 0]}, None]},
                        2,
                    ]
                },
                "total_resenas_respondidas": {
                    "$ifNull": [
                        {"$arrayElemAt": ["$escritas.total_resenas_respondidas", 0]},
                        0,
                    ]
                },
                "promedio_recibido": {
                    "$round": [
                        {"$ifNull": [{"$arrayElemAt": ["$recibidas.promedio_recibido", 0]}, None]},
                        2,
                    ]
                },
            }
        },
    ]

    try:
        tablero = next(db.usuarios.aggregate(pipeline), None)
    except PyMongoError:
        raise HTTPException(
            status_code=503,
            detail="No se pudo consultar el tablero del pasajero",
        )

    if tablero is None:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    return tablero