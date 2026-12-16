"""El orquestador como servidor A2A del coordinador (D-87).

Usa las rutas JSON-RPC y de AgentCard del SDK con un `RequestHandler` propio, que escribe las
Tasks en la transacción de las sesiones (D-97, D-127). Delante va la autenticación (D-128).
"""

import asyncio
import hmac
import logging
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
)
from contextlib import asynccontextmanager
from typing import Any

from a2a.server.context import ServerCallContext
from a2a.server.request_handlers import RequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.types.a2a_pb2 import (
    AgentCapabilities,
    AgentCard,
    AgentExtension,
    AgentInterface,
    AgentSkill,
    GetTaskRequest,
    HTTPAuthSecurityScheme,
    Message,
    SecurityRequirement,
    SecurityScheme,
    SendMessageRequest,
    StringList,
    Task,
)
from a2a.utils.constants import (
    AGENT_CARD_WELL_KNOWN_PATH,
    PROTOCOL_VERSION_CURRENT,
    TransportProtocol,
)
from a2a.utils.errors import UnsupportedOperationError
from starlette.applications import Starlette
from starlette.authentication import SimpleUser
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

from orquestador.acuerdo import avisar_acuerdo
from orquestador.almacen import leer_task
from orquestador.caducidad import aplicar_caducidad
from orquestador.cierre import cerrar
from orquestador.peticiones import (
    MEDIA_PETICION,
    MEDIA_RESULTADO,
    RESOLVE_HOLDS,
    URI_EXTENSION,
    Origen,
    PeticionValidada,
    origen,
    validar_peticion,
)
from orquestador.recuperacion import PERIODO_BUSQUEDA, tomar_pendientes
from orquestador.resolucion import cerrar_resuelta, resolver
from orquestador.rondas import (
    Entorno,
    comprobar_sesion,
    recibir_peticion,
    task_original,
)
from orquestador.turnos import negociar

logger = logging.getLogger(__name__)

ESQUEMA_BEARER = "bearer"


class Manejador(RequestHandler):
    """D-127: `SendMessage` y `GetTask`; los demás métodos no se admiten."""

    def __init__(self, entorno: Entorno) -> None:
        self._entorno = entorno
        # Público: `crear_app` cancela estas tareas al apagar (D-144).
        self.en_curso: set[asyncio.Task[Any]] = set()

    async def on_message_send(
        self, params: SendMessageRequest, context: ServerCallContext
    ) -> Task | Message:
        """Pasos 1 a 7 de CU-04 y de CU-06. La resolución, la comprobación y el cierre
        siguen aunque el coordinador se desconecte."""
        identidad = context.user.user_name
        validada = validar_peticion(
            params.message,
            context.requested_extensions,
            identidad,
            self._entorno.origenes,
        )
        # Flujo 2a (D-98). 2b: si `sender` no es la identidad, lo rechaza la validación (D-128).
        if validada.sender == identidad:
            original = await task_original(
                self._entorno.dsn, identidad, params.message.message_id
            )
            if original is not None:
                return original
        if validada.tipo == RESOLVE_HOLDS:
            return await asyncio.shield(
                self._lanzar(self._resolver(params.message, validada, identidad))
            )
        recepcion = await recibir_peticion(
            self._entorno, params.message, validada, identidad
        )
        if not recepcion.sesiones:
            return recepcion.task
        tarea = self._lanzar(self._comprobar(recepcion.sesiones))
        if params.configuration.return_immediately:
            return recepcion.task
        await asyncio.shield(tarea)
        guardada = await leer_task(self._entorno.dsn, recepcion.task.id, identidad)
        return guardada or recepcion.task

    async def _resolver(
        self, mensaje: Message, validada: PeticionValidada, identidad: str
    ) -> Task:
        """CU-06. D-110: la Task ya está en estado final; el cierre no se espera (D-115)."""
        recepcion = await resolver(self._entorno, mensaje, validada, identidad)
        for session_id in recepcion.cerrar:
            self._lanzar(self._cerrar_resuelta(session_id))
        return recepcion.task

    async def _comprobar(self, sesiones: list[str]) -> None:
        """D-99: sesiones en paralelo, cada una por su cuenta."""
        await asyncio.gather(*[self._comprobar_una(s) for s in sesiones])

    async def _comprobar_una(self, session_id: str) -> None:
        """Si la comprobación falla, la sesión sigue en `CREATED` para otra instancia.

        Si no, negocia en seguida, sin esperar a las demás. D-94: la respuesta no espera a la
        negociación. Una sesión en `NOT_STARTED` no negocia: `negociar` solo toma las que
        siguen en `NEGOTIATING`.
        """
        try:
            await comprobar_sesion(self._entorno, session_id)
        except Exception:
            logger.exception(
                "Fallo al comprobar las AgentCards de la sesión %s", session_id
            )
            return
        self._lanzar(self._negociar(session_id))

    async def _negociar(self, session_id: str) -> None:
        """CU-01 y CU-03 y, con el mismo arrendamiento, CU-05 si la sesión queda en `HELD` o
        CU-02 si queda en `CLOSING`.

        Si algo falla, la sesión queda guardada para otra instancia (D-63). `avisar_acuerdo` y
        `cerrar` no hacen nada si la sesión no está en su estado.
        """
        try:
            await negociar(self._entorno, session_id)
            await avisar_acuerdo(self._entorno, session_id)
            await cerrar(self._entorno, session_id)
        except Exception:
            logger.exception("Fallo al negociar o cerrar la sesión %s", session_id)

    async def recuperar(self) -> None:
        """D-119, D-120: una pasada al arrancar y después una cada `PERIODO_BUSQUEDA`. Si una
        pasada falla, se registra y la búsqueda sigue."""
        while True:
            try:
                await self.pasada()
            except Exception:
                logger.exception(
                    "Fallo en la búsqueda de sesiones con trabajo pendiente"
                )
            await asyncio.sleep(PERIODO_BUSQUEDA)

    async def pasada(self) -> None:
        """Una pasada de la búsqueda de D-119. Cada sesión tomada sigue el camino de siempre
        (`maquina-estados.md` §3): `CREATED` repite la comprobación de AgentCards; las demás
        siguen negociando, avisando o cerrando según su estado.

        shortcut: sin límite de sesiones por pasada; acotarlo si una instancia recoge tantas
        que se satura.
        """
        for session_id, estado, tomada in await tomar_pendientes(self._entorno):
            if not tomada:  # `HELD` con el plazo vencido: CU-07 (D-121)
                self._lanzar(self._caducar(session_id))
            elif estado == "CREATED":
                self._lanzar(self._comprobar_una(session_id))
            else:
                self._lanzar(self._negociar(session_id))

    async def _caducar(self, session_id: str) -> None:
        """CU-07. Si falla, la sesión queda como estaba para la siguiente pasada (3b, C)."""
        try:
            await aplicar_caducidad(self._entorno, session_id)
        except Exception:
            logger.exception(
                "Fallo al aplicar la caducidad de la sesión %s", session_id
            )

    async def _cerrar_resuelta(self, session_id: str) -> None:
        """Paso 8 de CU-06. Si falla, la sesión queda en `CLOSING` para otra instancia (8a)."""
        try:
            await cerrar_resuelta(self._entorno, session_id)
        except Exception:
            logger.exception("Fallo al cerrar la sesión resuelta %s", session_id)

    def _lanzar[T](self, trabajo: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        """Guarda la referencia mientras dura, para que no se pierda la tarea."""
        tarea = asyncio.create_task(trabajo)
        self.en_curso.add(tarea)
        tarea.add_done_callback(self.en_curso.discard)
        return tarea

    async def on_get_task(
        self, params: GetTaskRequest, context: ServerCallContext
    ) -> Task | None:
        """D-97, D-128: la Task guardada, solo para la identidad que la creó."""
        return await leer_task(self._entorno.dsn, params.id, context.user.user_name)

    async def on_message_send_stream(
        self, params: SendMessageRequest, context: ServerCallContext
    ) -> AsyncGenerator[Any]:
        raise UnsupportedOperationError
        yield

    async def on_subscribe_to_task(
        self, params: Any, context: ServerCallContext
    ) -> AsyncGenerator[Any]:
        raise UnsupportedOperationError
        yield

    async def on_list_tasks(self, params: Any, context: ServerCallContext) -> Any:
        raise UnsupportedOperationError

    async def on_cancel_task(self, params: Any, context: ServerCallContext) -> Any:
        raise UnsupportedOperationError

    async def on_create_task_push_notification_config(
        self, params: Any, context: ServerCallContext
    ) -> Any:
        raise UnsupportedOperationError

    async def on_get_task_push_notification_config(
        self, params: Any, context: ServerCallContext
    ) -> Any:
        raise UnsupportedOperationError

    async def on_list_task_push_notification_configs(
        self, params: Any, context: ServerCallContext
    ) -> Any:
        raise UnsupportedOperationError

    async def on_delete_task_push_notification_config(
        self, params: Any, context: ServerCallContext
    ) -> None:
        raise UnsupportedOperationError

    async def on_get_extended_agent_card(
        self, params: Any, context: ServerCallContext
    ) -> AgentCard:
        raise UnsupportedOperationError


class Autenticacion(BaseHTTPMiddleware):
    """D-128: todo salvo la AgentCard exige un bearer válido; si no, 401 sin tocar nada."""

    def __init__(self, app: ASGIApp, tokens: dict[str, str]) -> None:
        super().__init__(app)
        self._tokens = {t.encode(): party for t, party in tokens.items()}

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path == AGENT_CARD_WELL_KNOWN_PATH:
            return await call_next(request)
        identidad = self._identidad(request.headers.get("Authorization", ""))
        if identidad is None:
            return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        # El SDK lo convierte en `context.user`.
        request.scope["user"] = SimpleUser(identidad)
        return await call_next(request)

    def _identidad(self, cabecera: str) -> str | None:
        esquema, _, token = cabecera.partition(" ")
        if esquema.lower() != ESQUEMA_BEARER or not token:
            return None
        recibido = token.encode()
        identidad = None
        # Se comparan todos y en tiempo constante, para no filtrar nada por el tiempo.
        for valido, party in self._tokens.items():
            if hmac.compare_digest(recibido, valido):
                identidad = party
        return identidad


def crear_tarjeta(url_publica: str) -> AgentCard:
    """AgentCard del orquestador: extensión obligatoria (D-87) y esquema bearer (D-128)."""
    return AgentCard(
        name="Orquestador de negociación",
        description="Media en negociaciones de compraventa entre agentes A2A.",
        version="0.1.0",
        supported_interfaces=[
            AgentInterface(
                url=url_publica,
                protocol_binding=TransportProtocol.JSONRPC,
                protocol_version=PROTOCOL_VERSION_CURRENT,
            )
        ],
        capabilities=AgentCapabilities(
            extensions=[AgentExtension(uri=URI_EXTENSION, required=True)]
        ),
        default_input_modes=[MEDIA_PETICION],
        default_output_modes=[MEDIA_RESULTADO],
        skills=[
            AgentSkill(
                id="abrir-ronda",
                name="Abrir una ronda",
                description="Acepta OPEN_ROUND y arranca sus sesiones.",
                tags=["negociacion"],
            )
        ],
        security_schemes={
            ESQUEMA_BEARER: SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="Bearer")
            )
        },
        security_requirements=[
            SecurityRequirement(schemes={ESQUEMA_BEARER: StringList()})
        ],
    )


def crear_app(entorno: Entorno, tokens: dict[str, str], url_publica: str) -> Starlette:
    """Aplicación ASGI. `tokens` relaciona cada token con su `partyId` (D-128). Mientras
    sirve, busca sesiones con trabajo pendiente (D-119)."""
    manejador = Manejador(entorno)

    @asynccontextmanager
    async def ciclo(app: Starlette) -> AsyncIterator[None]:
        busqueda = asyncio.create_task(manejador.recuperar())
        yield
        # D-144: lo abierto se deshace y otra instancia lo retoma al caducar el arrendamiento.
        tareas = {busqueda, *manejador.en_curso}
        for tarea in tareas:
            tarea.cancel()
        await asyncio.gather(*tareas, return_exceptions=True)

    return Starlette(
        routes=[
            *create_agent_card_routes(crear_tarjeta(url_publica)),
            *create_jsonrpc_routes(manejador, rpc_url="/"),
        ],
        middleware=[Middleware(Autenticacion, tokens=tokens)],
        lifespan=ciclo,
    )


def leer_tokens(texto: str) -> dict[str, str]:
    """`partyId=token` separados por comas (D-128). Vacío: nadie se autentica."""
    tokens: dict[str, str] = {}
    for entrada in filter(None, (e.strip() for e in texto.split(","))):
        party, _, token = entrada.partition("=")
        if not party or not token:
            raise ValueError("ORQUESTADOR_TOKENS: cada entrada es partyId=token")
        tokens[token] = party
    return tokens


def leer_origenes(texto: str) -> frozenset[Origen]:
    """Orígenes separados por comas (D-129). Vacío: ninguno permitido."""
    origenes: set[Origen] = set()
    for entrada in filter(None, (e.strip() for e in texto.split(","))):
        leido = origen(entrada)
        if leido is None or not leido[0] or not leido[1]:
            raise ValueError(
                f"ORQUESTADOR_ORIGENES_AGENTES: origen no válido: {entrada}"
            )
        origenes.add(leido)
    return frozenset(origenes)
