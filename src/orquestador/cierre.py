"""Cierre de una sesión en `CLOSING`: CU-02 (D-49, D-55, D-64, D-70, D-71).

También el envío de control común con `AGREEMENT_HELD` (CU-05, D-85).

Envía `SESSION_CLOSE` a las partes pendientes a la vez, con un intento por parte y sin validar
la respuesta. Cada envío se marca en el registro de sesión y se anota en el registro de envíos
de control en una transacción; la que marca el último pendiente pasa la sesión a `CLOSED`.
"""

import asyncio
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import httpx

from orquestador.cliente_agentes import ErrorA2A, ErrorTransporte, llamar
from orquestador.rondas import FIN_ARRENDAMIENTO, Entorno
from orquestador.turnos import (
    PENDIENTE,
    conexion_exacta,
    envio_de_control,
    jsonb_exacto,
    texto_valido,
)

SESSION_CLOSE = "SESSION_CLOSE"
AGREEMENT_HELD = "AGREEMENT_HELD"
ENVIADO = "ENVIADO"
FALLIDO = "FALLIDO"
DESCARTADO = "DESCARTADO"  # D-95: sin enviar, porque la sesión salió de `HELD`
# AC-02-03: campos de `SESSION_CLOSE` según el `outcome`. El `reason` de un `WITHDRAW` no viaja.
CAMPOS = {
    "AGREEMENT": ("agreedOffer",),
    "WITHDRAWN": ("withdrawnBy", "lastOffers"),
    "NO_AGREEMENT": ("lastOffers",),
    "ABORTED": ("abortReason", "lastFailure", "lastOffers"),
    "RELEASED": ("releaseReason", "lastOffers"),
}


@dataclass
class _Envio:
    """Lo que se anota de un envío en el registro de envíos de control (D-70)."""

    resultado: str
    task_id: str | None = None
    estado_task: str | None = None
    con_message: bool = False
    code: str | None = None


@dataclass
class Lote:
    """Envíos de control de un tipo a las partes pendientes de una sesión
    (`maquina-estados.md` §4)."""

    tipo: str
    session_id: str
    version: int
    turn: int
    pendientes: set[str]
    descartado: bool = False


# Columna de las marcas y efecto de la que marca el último pendiente (`ultimo`), por tipo:
# `SESSION_CLOSE` pasa a `CLOSED` (paso 5 de CU-02); `AGREEMENT_HELD` libera el arrendamiento
# (D-108) y la sesión sigue en `HELD`.
MARCAS = {
    SESSION_CLOSE: (
        "envios_close",
        f"""estado = CASE WHEN %(ultimo)s THEN 'CLOSED' ELSE estado END,
            arrendamiento_hasta = {FIN_ARRENDAMIENTO}""",
    ),
    AGREEMENT_HELD: (
        "envios_agreement",
        f"""instancia = CASE WHEN %(ultimo)s THEN NULL ELSE instancia END,
            arrendamiento_hasta = CASE WHEN %(ultimo)s THEN NULL
                                       ELSE {FIN_ARRENDAMIENTO} END""",
    ),
}


async def cerrar(entorno: Entorno, session_id: str) -> None:
    """Pasos 1 a 5 de CU-02. No hace nada si la sesión no está en `CLOSING` con el
    arrendamiento de esta instancia (D-63)."""
    async with await conexion_exacta(entorno.dsn) as c:
        # Paso 3 y AC-02-14: renueva el arrendamiento antes de lanzar los envíos.
        cursor = await c.execute(
            f"""
            UPDATE sesiones
            SET version = version + 1, arrendamiento_hasta = {FIN_ARRENDAMIENTO}
            WHERE session_id = %s AND instancia = %s AND estado = 'CLOSING'
            RETURNING version, config, turn, resultado, urls_servicio, context_ids,
                      envios_close
            """,
            (session_id, entorno.instancia),
        )
        fila = await cursor.fetchone()
    if fila is None:
        return
    version, config, turn, resultado, urls, contextos, envios = fila
    cuerpo = {
        "outcome": resultado["outcome"],
        **{k: resultado[k] for k in CAMPOS[resultado["outcome"]] if k in resultado},
    }
    lote = Lote(SESSION_CLOSE, session_id, version, turn, pendientes_de(envios))
    await enviar_lote(
        entorno, lote, cuerpo, config["turnTimeoutSeconds"], urls, contextos
    )


def pendientes_de(envios: dict[str, str]) -> set[str]:
    return {p for p, estado in envios.items() if estado == PENDIENTE}


async def enviar_lote(
    entorno: Entorno,
    lote: Lote,
    cuerpo: dict[str, Any],
    plazo: float,
    urls: dict[str, str],
    contextos: dict[str, str],
) -> None:
    """Lanza a la vez un envío por parte pendiente y marca cada uno al responder (D-64, D-85)."""
    marcas = asyncio.Lock()  # D-63: las marcas se escriben una tras otra

    async def enviar(cliente: httpx.AsyncClient, parte: str) -> None:
        params = envio_de_control(
            lote.session_id,
            lote.turn,
            lote.tipo,
            cuerpo,
            str(uuid4()),  # nuevo en cada envío y sin persistir
            contextos.get(parte),
        )
        envio = await _enviar(cliente, urls[parte], params, plazo)
        async with marcas:
            await _marcar(entorno, lote, parte, envio)

    async with httpx.AsyncClient(follow_redirects=False, timeout=None) as cliente:
        # D-64: envíos independientes; un fallo al marcar uno no corta el otro.
        errores = await asyncio.gather(
            *[enviar(cliente, p) for p in sorted(lote.pendientes)],
            return_exceptions=True,
        )
    for error in errores:
        if isinstance(error, BaseException):
            raise error


async def _enviar(
    cliente: httpx.AsyncClient, url: str, params: dict[str, Any], plazo: float
) -> _Envio:
    """Un intento, sin sondeo ni `CancelTask` (D-49, D-64). La respuesta no se valida."""
    try:
        async with asyncio.timeout(plazo):
            respuesta = await llamar(cliente, url, "SendMessage", params)
    except TimeoutError:
        return _Envio(FALLIDO, code="TURN_TIMEOUT")
    except ErrorTransporte:
        return _Envio(FALLIDO, code="AGENT_UNREACHABLE")
    except ErrorA2A:
        return _Envio(FALLIDO, code="AGENT_ERROR")  # D-71
    task = respuesta.get("task") if isinstance(respuesta, dict) else None
    if isinstance(task, dict):
        status = task.get("status")
        estado = status.get("state") if isinstance(status, dict) else None
        return _Envio(
            ENVIADO,
            task.get("id") if texto_valido(task.get("id")) else None,
            estado if texto_valido(estado) else None,
        )
    if isinstance(respuesta, dict) and "message" in respuesta:
        return _Envio(ENVIADO, con_message=True)
    # shortcut: una respuesta que no es Task ni Message no está en la especificación; se
    # anota como error A2A hasta que se decida.
    return _Envio(FALLIDO, code="AGENT_ERROR")


async def _marcar(entorno: Entorno, lote: Lote, parte: str, envio: _Envio) -> None:
    """Marca y entrada del registro en una transacción (AC-02-11, AC-05-10), condicionada a
    versión e instancia (D-63). Si otra instancia escribió antes, se descarta todo (AC-02-13)."""
    if lote.descartado:
        return
    quedan = lote.pendientes - {parte}
    columna, final = MARCAS[lote.tipo]
    async with await conexion_exacta(entorno.dsn) as c:
        cursor = await c.execute(
            f"""
            UPDATE sesiones
            SET {columna} = {columna} || %(marca)s, version = version + 1, {final}
            WHERE session_id = %(sesion)s AND version = %(version)s
              AND instancia = %(instancia)s
            RETURNING clock_timestamp()
            """,
            {
                "marca": jsonb_exacto({parte: envio.resultado}),
                "ultimo": not quedan,
                "sesion": lote.session_id,
                "version": lote.version,
                "instancia": entorno.instancia,
            },
        )
        fila = await cursor.fetchone()
        if fila is None:
            lote.descartado = True
            return
        await c.execute(
            """
            INSERT INTO envios_control (session_id, tipo, parte, turn, instante, resultado,
                                        task_id, estado_task, con_message, code)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                lote.session_id,
                lote.tipo,
                parte,
                lote.turn,
                fila[0],  # D-69: el instante de la escritura de la marca
                envio.resultado,
                envio.task_id,
                envio.estado_task,
                envio.con_message,
                envio.code,
            ),
        )
    lote.version += 1
    lote.pendientes = quedan
