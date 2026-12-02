"""Vendedor con estrategia fija: contraoferta siempre a 12.5 (`roadmap.md`, H1).

Arranque: `uv run python -m agentes.vendedor`, con `VENDEDOR_ID`, `VENDEDOR_URL` y
`VENDEDOR_PUERTO`. Con `VENDEDOR_RETIRADA_TURNO`, se retira en ese turno
(`feature/fin-sin-acuerdo`).
"""

import asyncio
import os
from typing import Any

from agentes import Ejecutor, oferta, servidor

PRECIO = 12.5
RETIRADA_TURNO = int(os.environ.get("VENDEDOR_RETIRADA_TURNO", "0"))


def estrategia(
    sobre: dict[str, Any], datos: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """El vendedor nunca abre (D-41): responde con `COUNTEROFFER` (D-47) o se retira."""
    if sobre["turn"] == RETIRADA_TURNO:
        return "WITHDRAW", {"reason": "retirada fija"}
    return "COUNTEROFFER", {"offer": oferta(datos["fixedTerms"], PRECIO)}


async def ignorar(sobre: dict[str, Any], datos: dict[str, Any]) -> None:
    return None


def main() -> None:
    ejecutor = Ejecutor(os.environ["VENDEDOR_ID"], estrategia, ignorar)
    asyncio.run(servidor("VENDEDOR", ejecutor).serve())


if __name__ == "__main__":
    main()
