"""Comprador con estrategia fija: coordinador mínimo y negociador (D-80, D-87; `roadmap.md`, H1).

El negociador abre a 10 €/kg con `PROPOSE` y acepta la contraoferta con `ACCEPT`. El
coordinador es cliente A2A del orquestador: al arrancar envía `OPEN_ROUND` con una sesión
(`STRICT` salvo con `COMPRADOR_MODO`, y `maxRetries = 0`) y, al recibir `AGREEMENT_HELD`, confirma la
sesión con `RESOLVE_HOLDS`.

Arranque: `uv run python -m agentes.comprador`, con `COMPRADOR_ID`, `COMPRADOR_URL`,
`COMPRADOR_PUERTO`, `COMPRADOR_TOKEN` (D-128), `COMPRADOR_VENDEDOR_ID`,
`COMPRADOR_VENDEDOR_TARJETA` y `ORQUESTADOR_URL`. Opcionales (`feature/fin-sin-acuerdo`):
`COMPRADOR_RETIRADA_TURNO`, turno en que se retira, y `COMPRADOR_MAX_TURNOS`, `maxTurns` de la
sesión. `COMPRADOR_MODO`, `validationMode` de la sesión (`feature/autocorreccion`).
`COMPRADOR_PLAZO`, `holdTimeoutSeconds` de la sesión; con él, el coordinador no confirma y deja
vencer el plazo (`feature/caducidad-plazo`, CU-07). `COMPRADOR_PARTIDAS=2`, guion de dos
rondas (`feature/varias-sesiones`, D-79): ronda 1 con dos partidas, la segunda con `maxTurns = 2`
para que acabe sin acuerdo; con la primera en `HELD`, ronda 2 solo con la segunda, y un
`RESOLVE_HOLDS` que confirma las dos.
"""

import asyncio
import logging
import os
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import httpx
from a2a.client import Client, ClientConfig, create_client
from a2a.types.a2a_pb2 import Message, Part, SendMessageRequest, TaskState
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value

from agentes import Ejecutor, oferta, servidor
from orquestador.peticiones import MEDIA_PETICION, URI_EXTENSION

logger = logging.getLogger(__name__)

PRECIO_APERTURA = 10.0
RETIRADA_TURNO = int(os.environ.get("COMPRADOR_RETIRADA_TURNO", "0"))
PLAZO = os.environ.get("COMPRADOR_PLAZO")
PARTIDAS = int(os.environ.get("COMPRADOR_PARTIDAS", "1"))
# shortcut: el usuario aprueba siempre tras una pausa fija (D-78); H3 pide la aprobación real.
ESPERA_APROBACION = 1.0


def estrategia(
    sobre: dict[str, Any], datos: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Turno 1: `PROPOSE` (D-47). Después acepta la última oferta del vendedor (D-42).
    En `RETIRADA_TURNO`, `WITHDRAW` en lugar de lo anterior."""
    if sobre["turn"] == RETIRADA_TURNO:
        return "WITHDRAW", {"reason": "retirada fija"}
    if sobre["turn"] == 1:
        return "PROPOSE", {"offer": oferta(datos["fixedTerms"], PRECIO_APERTURA)}
    return "ACCEPT", {}


class Coordinador:
    """Guarda su propio estado de la petición (D-80): el `requestId` y qué sesiones ha
    visto en `HELD` o cerradas por los avisos."""

    def __init__(self, cliente: Client, party_id: str) -> None:
        self._cliente = cliente
        self._party_id = party_id
        self._request_id: str | None = None
        self._abierta = asyncio.Event()
        self._confirmaciones: set[asyncio.Task[None]] = set()
        self._retenidas: set[str] = set()
        self._cerradas: set[str] = set()
        self._cambio = asyncio.Event()

    async def abrir_ronda(self, config: dict[str, Any]) -> None:
        resultado = await self._pedir(
            "OPEN_ROUND", {"sessions": [{"itemId": "partida-1", "config": config}]}
        )
        self._request_id = resultado["requestId"]
        self._abierta.set()

    async def dos_rondas(self, config: dict[str, Any]) -> None:
        """Guion de `COMPRADOR_PARTIDAS=2` (D-79): renegocia la partida fallida y mantiene la
        otra en `HELD`; al final confirma las dos de una vez (D-88)."""
        primera = await self._pedir(
            "OPEN_ROUND",
            {
                "sessions": [
                    {"itemId": "partida-1", "config": config},
                    {"itemId": "partida-2", "config": {**config, "maxTurns": 2}},
                ]
            },
        )
        self._request_id = primera["requestId"]
        ids = {s["itemId"]: s["sessionId"] for s in primera["sessions"]}
        # D-100: la ronda 2 espera a que ninguna sesión siga negociando.
        await self._esperar(
            lambda: (
                ids["partida-1"] in self._retenidas
                and ids["partida-2"] in self._cerradas
            )
        )
        segunda = await self._pedir(
            "OPEN_ROUND",
            {
                "requestId": self._request_id,
                "sessions": [{"itemId": "partida-2", "config": config}],
            },
        )
        [nueva] = [s["sessionId"] for s in segunda["sessions"]]
        await self._esperar(lambda: nueva in self._retenidas)
        await asyncio.sleep(ESPERA_APROBACION)
        await self._pedir(
            "RESOLVE_HOLDS",
            {
                "requestId": self._request_id,
                "confirm": [ids["partida-1"], nueva],
                "release": [],
            },
        )

    async def _esperar(self, condicion: Callable[[], bool]) -> None:
        while not condicion():
            self._cambio.clear()
            await self._cambio.wait()

    async def aviso(self, sobre: dict[str, Any], datos: dict[str, Any]) -> None:
        """`AGREEMENT_HELD` se responde enseguida; la confirmación va aparte (D-64)."""
        vistas = (
            self._retenidas if sobre["type"] == "AGREEMENT_HELD" else self._cerradas
        )
        vistas.add(sobre["sessionId"])
        self._cambio.set()
        if sobre["type"] == "AGREEMENT_HELD" and PLAZO is None and PARTIDAS == 1:
            tarea = asyncio.create_task(self._confirmar(sobre["sessionId"]))
            self._confirmaciones.add(tarea)
            tarea.add_done_callback(self._confirmaciones.discard)

    async def _confirmar(self, session_id: str) -> None:
        """Nadie espera esta tarea: si falla, el error se registra para que no se pierda."""
        try:
            await asyncio.sleep(ESPERA_APROBACION)
            await self._abierta.wait()
            await self._pedir(
                "RESOLVE_HOLDS",
                {"requestId": self._request_id, "confirm": [session_id], "release": []},
            )
        except Exception:
            logger.exception("Fallo al confirmar la sesión %s", session_id)

    async def _pedir(self, tipo: str, cuerpo: dict[str, Any]) -> dict[str, Any]:
        """Petición del comprador (D-103): sobre sin `sessionId` ni `turn` (D-93)."""
        mensaje = Message(message_id=str(uuid4()), extensions=[URI_EXTENSION])
        ParseDict(
            {URI_EXTENSION: {"type": tipo, "sender": self._party_id}}, mensaje.metadata
        )
        valor = Value()
        ParseDict(cuerpo, valor)
        mensaje.parts.append(Part(data=valor, media_type=MEDIA_PETICION))
        task = None
        async for respuesta in self._cliente.send_message(
            SendMessageRequest(message=mensaje)
        ):
            task = respuesta.task
        if task is None:
            raise RuntimeError(f"{tipo} sin Task en la respuesta")
        if task.status.state != TaskState.TASK_STATE_COMPLETED:
            raise RuntimeError(f"{tipo} no completado: {MessageToDict(task.status)}")
        return MessageToDict(task.artifacts[0].parts[0].data)


async def _main() -> None:
    party_id = os.environ["COMPRADOR_ID"]
    config = {
        "fixedTerms": {"productId": "p1", "unit": "kg", "currency": "EUR"},
        "parties": [
            {
                "partyId": party_id,
                "role": "BUYER",
                "agentCardUrl": f"{os.environ['COMPRADOR_URL']}/.well-known/agent-card.json",
            },
            {
                "partyId": os.environ["COMPRADOR_VENDEDOR_ID"],
                "role": "SELLER",
                "agentCardUrl": os.environ["COMPRADOR_VENDEDOR_TARJETA"],
            },
        ],
        "openingPartyId": party_id,
        "validationMode": os.environ.get("COMPRADOR_MODO", "STRICT"),
        "maxRetries": 0,
    }
    if PLAZO is not None:
        config["holdTimeoutSeconds"] = int(PLAZO)
    if "COMPRADOR_MAX_TURNOS" in os.environ:
        config["maxTurns"] = int(os.environ["COMPRADOR_MAX_TURNOS"])
    cabeceras = {
        "Authorization": f"Bearer {os.environ['COMPRADOR_TOKEN']}",  # D-128
        "A2A-Extensions": URI_EXTENSION,  # D-103
    }
    # El `OPEN_ROUND` espera a las AgentCards: hasta `turnTimeoutSeconds` (60 s por defecto).
    async with httpx.AsyncClient(headers=cabeceras, timeout=90) as http:
        cliente = await create_client(
            os.environ["ORQUESTADOR_URL"],
            ClientConfig(streaming=False, httpx_client=http),
        )
        coordinador = Coordinador(cliente, party_id)
        negociador = servidor(
            "COMPRADOR", Ejecutor(party_id, estrategia, coordinador.aviso)
        )
        sirviendo = asyncio.create_task(negociador.serve())
        while not negociador.started:
            await asyncio.sleep(0.05)
        if PARTIDAS == 2:
            await coordinador.dos_rondas(config)
        else:
            await coordinador.abrir_ronda(config)
        await sirviendo


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
