"""Agentes de las partes con estrategias fijas y sin LangGraph (`roadmap.md`, H1; D-75, D-80).

Cada agente es un servidor A2A hecho con `a2a-sdk` que declara `urn:tfm:negociacion:v1` con
`required = true` (D-18). A cada `TURN_REQUEST` responde con una Task completada que lleva su
acto en un Artifact, con el eco de `sessionId` y `turn` (D-28). `AGREEMENT_HELD` y
`SESSION_CLOSE` no esperan acto: se completa la Task sin Artifact (D-64, D-85). En H3 los
sustituyen agentes LangGraph.
"""

import os
from collections.abc import Awaitable, Callable
from typing import Any

import uvicorn
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types.a2a_pb2 import (
    AgentCapabilities,
    AgentCard,
    AgentExtension,
    AgentInterface,
    Part,
    Task,
    TaskState,
    TaskStatus,
)
from a2a.utils.constants import TransportProtocol
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value
from starlette.applications import Starlette

from orquestador.actos import MEDIA_ACTO
from orquestador.peticiones import URI_EXTENSION

RUTA_RPC = "/a2a"

# (sobre, datos del TURN_REQUEST) → (tipo de acto, cuerpo del acto).
Estrategia = Callable[[dict[str, Any], dict[str, Any]], tuple[str, dict[str, Any]]]
# (sobre, datos) de un AGREEMENT_HELD o un SESSION_CLOSE.
Aviso = Callable[[dict[str, Any], dict[str, Any]], Awaitable[None]]


def oferta(fijos: dict[str, Any], precio: float) -> dict[str, Any]:
    """Oferta completa (D-10) con los términos fijados de la sesión (D-36). 10 llega como
    10.0 por los tipos del SDK, y el orquestador lo acepta como entero (D-132)."""
    return {
        **fijos,
        "quantity": 10,
        "unitPrice": precio,
        "deliveryDays": 30,
        "paymentDays": 60,
    }


class Ejecutor(AgentExecutor):
    """Ejecutor A2A de un agente de prueba (D-75, D-80): la estrategia responde a los
    `TURN_REQUEST` y el aviso recibe `AGREEMENT_HELD` y `SESSION_CLOSE`."""

    def __init__(self, party_id: str, estrategia: Estrategia, aviso: Aviso) -> None:
        """`party_id` va como `sender` en el eco de cada acto; `estrategia` elige el acto
        de cada turno; `aviso` recibe los mensajes que no piden acto."""
        self._party_id = party_id
        self._estrategia = estrategia
        self._aviso = aviso

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        """`TURN_REQUEST`: Task completada con el acto en un Artifact y el eco de
        `sessionId` y `turn` (D-28). Otro tipo: se pasa al aviso y la Task se completa sin
        Artifact (D-64, D-85)."""
        assert context.message is not None and context.task_id and context.context_id
        sobre = MessageToDict(context.message.metadata)[URI_EXTENSION]
        datos = MessageToDict(context.message.parts[0].data)
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        await event_queue.enqueue_event(  # el manejador exige la Task antes que sus eventos
            Task(
                id=context.task_id,
                context_id=context.context_id,
                status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED),
            )
        )
        if sobre["type"] == "TURN_REQUEST":
            tipo, cuerpo = self._estrategia(sobre, datos)
            valor = Value()
            ParseDict(cuerpo, valor)
            eco = {
                "sessionId": sobre["sessionId"],
                "turn": sobre["turn"],
                "type": tipo,
                "sender": self._party_id,
            }
            await updater.add_artifact(
                [Part(data=valor, media_type=MEDIA_ACTO)],
                metadata={URI_EXTENSION: eco},
                extensions=[URI_EXTENSION],
            )
        else:
            await self._aviso(sobre, datos)
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        """No hace nada: `execute` responde enseguida y no queda trabajo que cortar. El
        orquestador ya descarta las respuestas tardías por `taskId` (D-52, D-145)."""


def servidor(prefijo: str, ejecutor: Ejecutor) -> uvicorn.Server:
    """Servidor A2A en `<prefijo>_PUERTO`; su AgentCard anuncia `<prefijo>_URL` (D-131)."""
    url = os.environ[f"{prefijo}_URL"]
    card = AgentCard(
        name=prefijo.lower(),
        supported_interfaces=[
            AgentInterface(
                url=f"{url}{RUTA_RPC}", protocol_binding=TransportProtocol.JSONRPC
            )
        ],
        capabilities=AgentCapabilities(
            extensions=[AgentExtension(uri=URI_EXTENSION, required=True)]
        ),
    )
    manejador = DefaultRequestHandler(ejecutor, InMemoryTaskStore(), card)
    app = Starlette(
        routes=[
            *create_agent_card_routes(card),
            *create_jsonrpc_routes(manejador, rpc_url=RUTA_RPC),
        ]
    )
    # Sin TLS ni credencial: solo en local, como el orquestador (D-128).
    puerto = int(os.environ[f"{prefijo}_PUERTO"])
    return uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=puerto))
