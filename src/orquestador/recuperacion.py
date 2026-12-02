"""Búsqueda de sesiones con trabajo pendiente: recuperación tras una caída (D-63, D-119, D-120).

Una sola búsqueda periódica toma, con una escritura condicional, las sesiones con trabajo
pendiente y arrendamiento libre o caducado (`maquina-estados.md` §3).
"""

from orquestador.rondas import Entorno

# D-120: constante fija, no es parámetro de la sesión ni del despliegue.
PERIODO_BUSQUEDA = 5


async def tomar_pendientes(entorno: Entorno) -> list[tuple[str, str]]:
    """Toma el arrendamiento de las sesiones con trabajo pendiente y devuelve `(sessionId,
    estado)` de cada una."""
    return []
