"""Coordinador del comprador de pruebas (D-80, D-87) con un cliente A2A falso, sin red."""

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentes import comprador
from agentes.comprador import Coordinador


class ClienteFalso:
    """Solo `send_message`: no devuelve nada o falla, según `fallo`."""

    def __init__(self, fallo: Exception | None = None) -> None:
        self._fallo = fallo

    async def send_message(self, peticion: Any) -> AsyncIterator[Any]:
        if self._fallo is not None:
            raise self._fallo
        return
        yield


def test_pedir_sin_task_lanza_runtime_error() -> None:
    """Sin ninguna Task en la respuesta, error que nombra la petición."""
    coordinador = Coordinador(ClienteFalso(), "comprador-1")  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="OPEN_ROUND"):
        asyncio.run(coordinador._pedir("OPEN_ROUND", {"sessions": []}))


def test_confirmar_fallida_queda_registrada(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """D-64: la confirmación va aparte del aviso; si falla, el error queda registrado."""
    monkeypatch.setattr(comprador, "ESPERA_APROBACION", 0.0)
    # Se leen del entorno al importar; con otros valores `aviso` no confirma.
    monkeypatch.setattr(comprador, "PLAZO", None)
    monkeypatch.setattr(comprador, "PARTIDAS", 1)
    coordinador = Coordinador(ClienteFalso(ConnectionError("caído")), "comprador-1")  # type: ignore[arg-type]

    async def avisar_y_esperar() -> None:
        coordinador._abierta.set()
        await coordinador.aviso({"type": "AGREEMENT_HELD", "sessionId": "s-1"}, {})
        await asyncio.gather(*coordinador._confirmaciones, return_exceptions=True)

    with caplog.at_level(logging.ERROR, logger=comprador.__name__):
        asyncio.run(avisar_y_esperar())

    assert any(
        "s-1" in r.getMessage() and r.exc_info is not None for r in caplog.records
    )
