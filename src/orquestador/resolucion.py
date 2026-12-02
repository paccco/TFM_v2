"""Aplicar `RESOLVE_HOLDS`: pasos 4 a 8 de CU-06 (D-88, D-95, D-96, D-110 a D-118).

El Message ya llega validado (`validar_peticion`, pasos 1 y 3, y las comprobaciones de
`INVALID_REQUEST`). Aquí se comprueba la petición contra la base de datos y se escribe el
rechazo, o las sesiones resueltas, la Task y la entrada en una sola transacción (D-77, D-110).
"""

from dataclasses import replace
from typing import Any
from uuid import uuid4

import psycopg
from a2a.types.a2a_pb2 import Artifact, Message, Task, TaskState, TaskStatus
from google.protobuf.json_format import ParseDict

from orquestador.almacen import conectar
from orquestador.cierre import DESCARTADO, cerrar
from orquestador.peticiones import (
    RESOLVE_HOLDS,
    URI_EXTENSION,
    Fallo,
    PeticionValidada,
    clave_de_ruta,
)
from orquestador.rondas import (
    FIN_ARRENDAMIENTO,
    Entorno,
    Recepcion,
    anotar_entrada,
    insertar_task,
    parte_resultado,
    recepcion_original,
    rechazar,
    sobre,
)
from orquestador.turnos import (
    PENDIENTE,
    conexion_exacta,
    jsonb_exacto,
    ultimas_ofertas,
)


class _VersionCambiada(Exception):
    """Otra transacción escribió una sesión entre la lectura y la escritura (D-96)."""


async def resolver(
    entorno: Entorno, mensaje: Message, validada: PeticionValidada, identidad: str
) -> Recepcion:
    """Pasos 4 a 7 y flujos 3a a 5a, 6a y 6b. Las sesiones de `cerrar` las cierra
    `cerrar_resuelta` (paso 8). El flujo 2a lo resuelve el servidor."""
    try:
        while True:
            try:
                return await _intentar(entorno, mensaje, validada, identidad)
            except _VersionCambiada:
                pass  # Flujo 6a: se descarta la transacción entera, se relee y se vuelve al paso 5.
    except psycopg.errors.UniqueViolation as error:
        return await recepcion_original(entorno, error, validada, mensaje)


async def _intentar(
    entorno: Entorno, mensaje: Message, validada: PeticionValidada, identidad: str
) -> Recepcion:
    fallos = list(validada.fallos)
    request_id = validada.request_id
    ronda: int | None = None
    async with await conexion_exacta(entorno.dsn) as c:
        if request_id is not None:
            ronda = await _ultima_ronda(c, request_id, identidad)
            if ronda is None:
                fallos.append(Fallo("UNKNOWN_REQUEST", "body.requestId"))
                request_id = None
        # D-117: sin `requestId` válido no se comprueba ninguna sesión.
        sesiones: dict[str, tuple[Any, ...]] = {}
        if request_id is not None:
            sesiones = await _sesiones_en_held(c, request_id, validada)
            # D-135: una aparición con `INVALID_REQUEST` no lleva además `NOT_HELD`.
            marcadas = {f.field for f in fallos if f.code == "INVALID_REQUEST"}
            for nombre, lista in (
                ("confirm", validada.confirm),
                ("release", validada.release),
            ):
                for i, sid in enumerate(lista):
                    ruta = f"body.{nombre}.{i}"
                    if sid is not None and sid not in sesiones and ruta not in marcadas:
                        # D-112: solo la ruta, sin el estado de la sesión.
                        fallos.append(Fallo("NOT_HELD", ruta))
        if not fallos:
            assert request_id is not None and ronda is not None
            task = await _aplicar(
                c, validada, identidad, mensaje, sesiones, request_id, ronda
            )
            resueltas = [s for s in (*validada.confirm, *validada.release) if s]
            return Recepcion(task, [], resueltas)

    # Pasos 3a a 5a: un rechazo no modifica ninguna sesión (D-89, D-111).
    ordenados = sorted(fallos, key=clave_de_ruta)
    task = await rechazar(
        entorno,
        mensaje,
        replace(validada, fallos=ordenados),
        identidad,
        request_id,
        ronda,
    )
    return Recepcion(task, [])


async def _ultima_ronda(
    c: psycopg.AsyncConnection[Any], request_id: str, comprador: str
) -> int | None:
    """D-113, D-118: la última ronda abierta, o None si la petición no existe o es de otro
    comprador. Se compara como texto: un `requestId` que no es un UUID no existe."""
    cursor = await c.execute(
        "SELECT (rondas->-1->>'numero')::int FROM peticiones"
        " WHERE request_id::text = %s AND comprador = %s",
        (request_id, comprador),
    )
    fila = await cursor.fetchone()
    return None if fila is None else fila[0]


async def _sesiones_en_held(
    c: psycopg.AsyncConnection[Any], request_id: str, validada: PeticionValidada
) -> dict[str, tuple[Any, ...]]:
    """Paso 5: las sesiones de las listas que son de la petición, están en `HELD` y tienen
    `heldUntil` sin vencer según el reloj de la base de datos (D-69, D-111)."""
    pedidas = [s for s in (*validada.confirm, *validada.release) if s is not None]
    cursor = await c.execute(
        """
        SELECT session_id::text, version, config, oferta_acordada, envios_agreement
        FROM sesiones
        WHERE request_id::text = %s AND session_id::text = ANY(%s)
          AND estado = 'HELD' AND held_until > clock_timestamp()
        """,
        (request_id, pedidas),
    )
    return {f[0]: f[1:] for f in await cursor.fetchall()}


async def _aplicar(
    c: psycopg.AsyncConnection[Any],
    validada: PeticionValidada,
    identidad: str,
    mensaje: Message,
    sesiones: dict[str, tuple[Any, ...]],
    request_id: str,
    ronda: int,
) -> Task:
    """Paso 6: sesiones, Task y entrada en la transacción de `c` (D-77, D-110, AC-06-03)."""
    # Siempre en el mismo orden, para que dos peticiones no se bloqueen entre sí.
    for sid, (version, config, oferta, envios) in sorted(sesiones.items()):
        if sid in validada.confirm:
            resultado: dict[str, Any] = {"outcome": "AGREEMENT", "agreedOffer": oferta}
        else:
            resultado = {"outcome": "RELEASED", "releaseReason": "BUYER_DECISION"}
            ofertas = await ultimas_ofertas(c, sid)
            if ofertas:
                resultado["lastOffers"] = ofertas
        # D-95: los `AGREEMENT_HELD` pendientes ya no se envían.
        envios = {p: DESCARTADO if e == PENDIENTE else e for p, e in envios.items()}
        cierre = {p["partyId"]: PENDIENTE for p in config["parties"]}
        # D-96: escritura condicional por versión; libera el arrendamiento, sea de quien sea.
        cursor = await c.execute(
            """
            UPDATE sesiones
            SET version = version + 1, estado = 'CLOSING', resultado = %s,
                envios_agreement = %s, envios_close = %s,
                instancia = NULL, arrendamiento_hasta = NULL
            WHERE session_id = %s AND version = %s
              AND estado = 'HELD' AND held_until > clock_timestamp()
            """,
            (
                jsonb_exacto(resultado),
                jsonb_exacto(envios),
                jsonb_exacto(cierre),
                sid,
                version,
            ),
        )
        if cursor.rowcount != 1:
            raise _VersionCambiada

    # D-104: el Artifact lleva la URI y el sobre del orquestador.
    artefacto = Artifact(
        artifact_id=str(uuid4()),
        extensions=[URI_EXTENSION],
        parts=[
            parte_resultado(
                {
                    "requestId": request_id,
                    "confirmed": validada.confirm,
                    "released": validada.release,
                }
            )
        ],
    )
    ParseDict({URI_EXTENSION: sobre(RESOLVE_HOLDS)}, artefacto.metadata)
    task = Task(
        id=str(uuid4()),
        context_id=str(uuid4()),
        status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED),
        artifacts=[artefacto],
    )
    await insertar_task(c, task, identidad)
    await anotar_entrada(
        c,
        validada,
        identidad,
        mensaje.message_id,
        task.id,
        "ACEPTADA",
        [],
        request_id,
        ronda,
    )
    return task


async def cerrar_resuelta(entorno: Entorno, session_id: str) -> None:
    """Paso 8, D-115: toma el arrendamiento que dejó libre `RESOLVE_HOLDS` y lanza CU-02.

    Si otra instancia se adelantó, no hace nada (8a).
    """
    async with await conectar(entorno.dsn) as c:
        cursor = await c.execute(
            f"""
            UPDATE sesiones
            SET version = version + 1, instancia = %s,
                arrendamiento_hasta = {FIN_ARRENDAMIENTO}
            WHERE session_id = %s AND estado = 'CLOSING' AND instancia IS NULL
            """,
            (entorno.instancia, session_id),
        )
        tomada = cursor.rowcount == 1
    if tomada:
        await cerrar(entorno, session_id)
