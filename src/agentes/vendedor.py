"""Vendedor con estrategia fija: contraoferta siempre a 12.5 (`roadmap.md`, H1).

Arranque: `uv run python -m agentes.vendedor`, con `VENDEDOR_ID`, `VENDEDOR_URL` y
`VENDEDOR_PUERTO`.
"""

import asyncio
import os
from typing import Any

from agentes import Ejecutor, oferta, servidor

PRECIO = 12.5


def estrategia(
    sobre: dict[str, Any], datos: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """El vendedor nunca abre (D-41): siempre responde con `COUNTEROFFER` (D-47)."""
    return "COUNTEROFFER", {"offer": oferta(datos["fixedTerms"], PRECIO)}


async def ignorar(sobre: dict[str, Any], datos: dict[str, Any]) -> None:
    return None


def main() -> None:
    ejecutor = Ejecutor(os.environ["VENDEDOR_ID"], estrategia, ignorar)
    asyncio.run(servidor("VENDEDOR", ejecutor).serve())


if __name__ == "__main__":
    main()
