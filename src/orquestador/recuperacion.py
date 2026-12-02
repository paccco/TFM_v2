"""Búsqueda de sesiones con trabajo pendiente: recuperación tras una caída (D-63, D-119, D-120).

Una sola búsqueda periódica toma, con una escritura condicional, las sesiones con trabajo
pendiente y arrendamiento libre o caducado (`maquina-estados.md` §3).
"""

from orquestador.almacen import conectar
from orquestador.rondas import FIN_ARRENDAMIENTO, Entorno

# D-120: constante fija, no es parámetro de la sesión ni del despliegue.
PERIODO_BUSQUEDA = 5


async def tomar_pendientes(entorno: Entorno) -> list[tuple[str, str]]:
    """Toma el arrendamiento de las sesiones con trabajo pendiente y devuelve `(sessionId,
    estado)` de cada una.

    Una sola escritura condicional: si dos instancias buscan a la vez, la segunda vuelve a
    evaluar la condición sobre la fila ya escrita y no la toma (D-63). Renueva el
    arrendamiento y sube la versión, como cualquier transición (D-65).
    """
    async with await conectar(entorno.dsn) as c:
        cursor = await c.execute(
            f"""
            UPDATE sesiones
            SET version = version + 1, instancia = %s,
                arrendamiento_hasta = {FIN_ARRENDAMIENTO}
            WHERE (instancia IS NULL OR arrendamiento_hasta <= clock_timestamp())
              AND (estado IN ('CREATED', 'NEGOTIATING', 'CLOSING')
                   OR (estado = 'HELD'
                       AND envios_agreement @? '$.* ? (@ == "PENDIENTE")'
                       -- shortcut: `HELD` con `heldUntil` vencido queda fuera hasta CU-07;
                       -- `feature/caducidad-plazo` lo añade a esta búsqueda (D-119).
                       AND held_until > clock_timestamp()))
            RETURNING session_id::text, estado
            """,
            (entorno.instancia,),
        )
        return await cursor.fetchall()
