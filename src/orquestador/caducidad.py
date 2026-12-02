"""Caducidad del plazo de reserva: CU-07 (D-86, D-107, D-121, D-122)."""

from orquestador.cierre import cerrar
from orquestador.rondas import Entorno
from orquestador.turnos import ultimas_ofertas

__all__ = ["cerrar", "ultimas_ofertas"]


async def aplicar_caducidad(
    entorno: Entorno, session_id: str, propia: bool = False
) -> None:
    """Pendiente de implementar."""
