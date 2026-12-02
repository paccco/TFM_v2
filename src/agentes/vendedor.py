"""Vendedor con estrategia fija: contraoferta siempre a 12.5 (`roadmap.md`, H1).

Arranque: `uv run python -m agentes.vendedor`, con `VENDEDOR_ID`, `VENDEDOR_URL` y
`VENDEDOR_PUERTO`. Con `VENDEDOR_RETIRADA_TURNO`, se retira en ese turno
(`feature/fin-sin-acuerdo`). Con `VENDEDOR_FORMATO_LIBRE`, escribe el tipo en minúsculas y el
precio como texto («12,50 €»), para probar la autocorrección (`feature/autocorreccion`).
"""

import asyncio
import os
from typing import Any

from agentes import Ejecutor, oferta, servidor

PRECIO = 12.5
RETIRADA_TURNO = int(os.environ.get("VENDEDOR_RETIRADA_TURNO", "0"))
FORMATO_LIBRE = "VENDEDOR_FORMATO_LIBRE" in os.environ


def estrategia(
    sobre: dict[str, Any], datos: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """El vendedor nunca abre (D-41): responde con `COUNTEROFFER` (D-47) o se retira."""
    if sobre["turn"] == RETIRADA_TURNO:
        return "WITHDRAW", {"reason": "retirada fija"}
    if FORMATO_LIBRE:  # R-03 y R-10
        return "counteroffer", {
            "offer": {**oferta(datos["fixedTerms"], PRECIO), "unitPrice": "12,50 €"}
        }
    return "COUNTEROFFER", {"offer": oferta(datos["fixedTerms"], PRECIO)}


async def ignorar(sobre: dict[str, Any], datos: dict[str, Any]) -> None:
    return None


def main() -> None:
    ejecutor = Ejecutor(os.environ["VENDEDOR_ID"], estrategia, ignorar)
    asyncio.run(servidor("VENDEDOR", ejecutor).serve())


if __name__ == "__main__":
    main()
