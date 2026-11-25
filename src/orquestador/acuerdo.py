"""Aviso del acuerdo provisional en `HELD`: CU-05 (D-49, D-85, D-86, D-107, D-108)."""

from orquestador.rondas import Entorno


async def avisar_acuerdo(entorno: Entorno, session_id: str) -> None:
    """Pasos 1 a 6 de CU-05."""
