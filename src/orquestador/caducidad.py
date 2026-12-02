"""Caducidad del plazo de reserva: CU-07 (D-86, D-107, D-121, D-122).

Una sesión en `HELD` con `heldUntil` vencido pasa a `CLOSING` con `RELEASED` y
`releaseReason = HOLD_EXPIRED` en una sola escritura condicional que toma también el
arrendamiento; después la misma instancia envía `SESSION_CLOSE` (CU-02).
"""

from typing import Any

from orquestador.cierre import DESCARTADO, cerrar
from orquestador.rondas import FIN_ARRENDAMIENTO, Entorno
from orquestador.turnos import (
    PENDIENTE,
    conexion_exacta,
    jsonb_exacto,
    ultimas_ofertas,
)


async def aplicar_caducidad(
    entorno: Entorno, session_id: str, propia: bool = False
) -> None:
    """Pasos 2 a 4 de CU-07. `propia`: se llega desde CU-05 2a con el arrendamiento de esta
    instancia (flujo 1a, D-107); si no, se exige libre o caducado.

    Si alguna condición falla, no escribe nada ni cierra (flujo 3a, D-121).
    """
    async with await conexion_exacta(entorno.dsn) as c:
        # Paso 2: el registro con su versión y `lastOffers` (D-82).
        cursor = await c.execute(
            "SELECT version, config, envios_agreement FROM sesiones"
            " WHERE session_id = %s AND estado = 'HELD'",
            (session_id,),
        )
        fila = await cursor.fetchone()
        if fila is None:
            return
        version, config, envios = fila
        resultado: dict[str, Any] = {
            "outcome": "RELEASED",
            "releaseReason": "HOLD_EXPIRED",
        }
        ofertas = await ultimas_ofertas(c, session_id)
        if ofertas:
            resultado["lastOffers"] = ofertas
        # D-95: los `AGREEMENT_HELD` pendientes ya no se envían.
        envios = {p: DESCARTADO if e == PENDIENTE else e for p, e in envios.items()}
        cierre = {p["partyId"]: PENDIENTE for p in config["parties"]}
        arrendamiento = (
            "instancia = %(instancia)s"
            if propia
            else "(instancia IS NULL OR arrendamiento_hasta <= clock_timestamp())"
        )
        # Paso 3, D-121: una escritura condicional por versión, con el reloj de la base de
        # datos (D-69), que toma el arrendamiento en la misma operación (D-65).
        cursor = await c.execute(
            f"""
            UPDATE sesiones
            SET version = version + 1, estado = 'CLOSING', resultado = %(resultado)s,
                envios_agreement = %(envios)s, envios_close = %(cierre)s,
                instancia = %(instancia)s, arrendamiento_hasta = {FIN_ARRENDAMIENTO}
            WHERE session_id = %(sid)s AND version = %(version)s AND estado = 'HELD'
              AND held_until <= clock_timestamp() AND {arrendamiento}
            """,
            {
                "resultado": jsonb_exacto(resultado),
                "envios": jsonb_exacto(envios),
                "cierre": jsonb_exacto(cierre),
                "instancia": entorno.instancia,
                "sid": session_id,
                "version": version,
            },
        )
        hecha = cursor.rowcount == 1
    # Paso 4, D-122: el cierre, sin soltar el arrendamiento.
    if hecha:
        await cerrar(entorno, session_id)
