"""Búsqueda de sesiones con trabajo pendiente: recuperación tras una caída (D-63, D-119, D-120).

Una sola búsqueda periódica toma, con una escritura condicional, las sesiones con trabajo
pendiente y arrendamiento libre o caducado (`maquina-estados.md` §3).
"""

from orquestador.almacen import conectar
from orquestador.rondas import FIN_ARRENDAMIENTO, Entorno

# D-120: constante fija, no es parámetro de la sesión ni del despliegue.
PERIODO_BUSQUEDA = 5


async def tomar_pendientes(entorno: Entorno) -> list[tuple[str, str, bool]]:
    """Devuelve `(sessionId, estado, tomada)` de cada sesión con trabajo pendiente y
    arrendamiento libre o caducado, en una sola consulta (D-119, AC-07-01).

    Toma el arrendamiento con una escritura condicional: si dos instancias buscan a la vez, la
    segunda vuelve a evaluar la condición sobre la fila ya escrita y no la toma (D-63). Renueva
    el arrendamiento y sube la versión, como cualquier transición (D-65). Las sesiones en `HELD`
    con `heldUntil` vencido se devuelven sin tomarlas (`tomada = False`): la caducidad toma el
    arrendamiento en la misma escritura que la transición (D-121).
    """
    async with await conectar(entorno.dsn) as c:
        cursor = await c.execute(
            f"""
            WITH r AS (SELECT clock_timestamp() AS ahora),
            tomadas AS (
                UPDATE sesiones
                SET version = version + 1, instancia = %s,
                    arrendamiento_hasta = {FIN_ARRENDAMIENTO}
                FROM r
                WHERE (instancia IS NULL OR arrendamiento_hasta <= r.ahora)
                  AND (estado IN ('CREATED', 'NEGOTIATING', 'CLOSING')
                       OR (estado = 'HELD'
                           AND envios_agreement @? '$.* ? (@ == "PENDIENTE")'
                           AND held_until > r.ahora))
                RETURNING session_id, estado
            )
            SELECT session_id::text, estado, true FROM tomadas
            UNION ALL
            SELECT session_id::text, estado, false FROM sesiones, r
            WHERE (instancia IS NULL OR arrendamiento_hasta <= r.ahora)
              AND estado = 'HELD' AND held_until <= r.ahora
            """,
            (entorno.instancia,),
        )
        return await cursor.fetchall()
