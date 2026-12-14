"""Capa del orquestador de CU-04: aceptación, AgentCards y salida de `CREATED`.

PostgreSQL y servidor HTTP reales; solo se prueba lo que queda escrito y lo que se responde.
"""

import asyncio
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from a2a.types.a2a_pb2 import Message, Part, Task, TaskState
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value
from psycopg.types.json import Jsonb

from orquestador import rondas
from orquestador.almacen import leer_task
from orquestador.peticiones import (
    MEDIA_PETICION,
    MEDIA_RESULTADO,
    URI_EXTENSION,
    origen,
    validar_peticion,
)
from orquestador.rondas import Entorno, comprobar_sesion, recibir_peticion
from tests.conftest import RUTA_AGENTE, ServidorHttp

COMPRADOR = "comprador-1"
VENDEDOR = "vendedor-1"


def entorno(dsn: str, agentes: ServidorHttp, instancia: str = "instancia-a") -> Entorno:
    return Entorno(dsn, instancia, frozenset({origen(agentes.url)}))


def config(
    agentes: ServidorHttp, comprador: str = "con", vendedor: str = "con", **cambios: Any
) -> dict[str, Any]:
    return {
        "fixedTerms": {"productId": "p1", "unit": "kg", "currency": "EUR"},
        "parties": [
            {
                "partyId": COMPRADOR,
                "role": "BUYER",
                "agentCardUrl": f"{agentes.url}/{comprador}.json",
            },
            {
                "partyId": VENDEDOR,
                "role": "SELLER",
                "agentCardUrl": f"{agentes.url}/{vendedor}.json",
            },
        ],
        "openingPartyId": COMPRADOR,
        "validationMode": "STRICT",
        "maxRetries": 0,
        **cambios,
    }


def mensaje(
    *configs: dict[str, Any],
    sender: str | None = COMPRADOR,
    message_id: str = "m1",
    media: str = MEDIA_PETICION,
    request_id: Any = None,
    items: list[str] | None = None,
) -> Message:
    m = Message(message_id=message_id, extensions=[URI_EXTENSION])
    sobre = {"type": "OPEN_ROUND"} | ({} if sender is None else {"sender": sender})
    ParseDict({URI_EXTENSION: sobre}, m.metadata)
    valor = Value()
    nombres = items or [f"i{n}" for n in range(len(configs))]
    cuerpo: dict[str, Any] = {
        "sessions": [{"itemId": i, "config": c} for i, c in zip(nombres, configs)]
    }
    if request_id is not None:
        cuerpo["requestId"] = request_id
    ParseDict(cuerpo, valor)
    m.parts.append(Part(data=valor, media_type=media))
    return m


def recibir(ent: Entorno, m: Message, identidad: str = COMPRADOR) -> rondas.Recepcion:
    validada = validar_peticion(m, {URI_EXTENSION}, identidad, ent.origenes)
    return asyncio.run(recibir_peticion(ent, m, validada, identidad))


def filas(dsn: str, sql: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn) as c:
        return c.execute(sql).fetchall()


def task_guardada(dsn: str, task_id: str) -> Task:
    task = asyncio.run(leer_task(dsn, task_id, COMPRADOR))
    assert task is not None
    return task


def datos_de(parte: Part) -> dict[str, Any]:
    return MessageToDict(parte.data)


def test_ac_04_01_crea_peticion_y_sesiones(dsn: str, agentes: ServidorHttp) -> None:
    """AC-04-01, D-67, D-83."""
    r = recibir(entorno(dsn, agentes), mensaje(config(agentes), config(agentes)))
    assert r.task.status.state == TaskState.TASK_STATE_WORKING
    assert len(r.sesiones) == 2

    [(request_id, comprador, rondas_guardadas)] = filas(
        dsn, "SELECT request_id, comprador, rondas FROM peticiones"
    )
    UUID(str(request_id))
    assert comprador == COMPRADOR
    assert [x["numero"] for x in rondas_guardadas] == [1]
    assert rondas_guardadas[0]["taskId"] == r.task.id
    assert rondas_guardadas[0]["mantenidas"] == []

    sesiones = filas(
        dsn,
        "SELECT session_id, request_id, ronda, item_id, estado FROM sesiones ORDER BY item_id",
    )
    assert [s[3] for s in sesiones] == ["i0", "i1"]
    assert all(s[1] == request_id and s[2] == 1 and s[4] == "CREATED" for s in sesiones)
    assert sorted(str(s[0]) for s in sesiones) == sorted(r.sesiones)
    assert [(x["itemId"], x["sessionId"]) for x in rondas_guardadas[0]["sesiones"]] == [
        ("i0", str(sesiones[0][0])),
        ("i1", str(sesiones[1][0])),
    ]


def test_ac_04_02_guarda_los_valores_efectivos(dsn: str, agentes: ServidorHttp) -> None:
    recibir(entorno(dsn, agentes), mensaje(config(agentes, maxTurns=4)))
    [(guardada,)] = filas(dsn, "SELECT config FROM sesiones")
    assert guardada["maxTurns"] == 4
    assert guardada["turnTimeoutSeconds"] == 60
    assert guardada["holdTimeoutSeconds"] == 1800


def test_d_65_arrendamiento_de_esta_instancia(dsn: str, agentes: ServidorHttp) -> None:
    """D-63, D-65: dura `turnTimeoutSeconds + pollIntervalSeconds`, con el reloj de la base de datos."""
    recibir(entorno(dsn, agentes), mensaje(config(agentes)))
    [(instancia, segundos)] = filas(
        dsn,
        "SELECT instancia, extract(epoch FROM arrendamiento_hasta - clock_timestamp()) FROM sesiones",
    )
    assert instancia == "instancia-a"
    assert 55 < segundos <= 61


def test_ac_04_03_un_fallo_en_la_transaccion_no_deja_nada(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-03: el fallo se fuerza con un trigger en la última escritura."""
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(
            """
            CREATE FUNCTION fallar() RETURNS trigger LANGUAGE plpgsql AS
            $$ BEGIN RAISE EXCEPTION 'fallo forzado'; END $$;
            CREATE TRIGGER forzar BEFORE INSERT ON registro_peticiones
            FOR EACH ROW EXECUTE FUNCTION fallar();
            """
        )
    with pytest.raises(psycopg.errors.RaiseException):
        recibir(entorno(dsn, agentes), mensaje(config(agentes)))
    for tabla in ("peticiones", "sesiones", "tareas", "registro_peticiones"):
        assert filas(dsn, f"SELECT count(*) FROM {tabla}") == [(0,)], tabla


def test_ac_04_05_agentcards_validas_pasan_a_negotiating(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent = entorno(dsn, agentes)
    r = recibir(ent, mensaje(config(agentes)))
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    [(estado, subestado, turn, attempt, message_id, fallida)] = filas(
        dsn,
        "SELECT estado, subestado, turn, attempt, message_id, failed_party_id FROM sesiones",
    )
    assert (estado, subestado, turn, attempt) == ("NEGOTIATING", "READY", 1, 1)
    assert message_id
    assert fallida is None


def test_d_131_guarda_la_url_de_servicio_de_cada_parte(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent = entorno(dsn, agentes)
    r = recibir(ent, mensaje(config(agentes)))
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    servicio = f"{agentes.url}{RUTA_AGENTE}/con.json"
    assert filas(dsn, "SELECT urls_servicio FROM sesiones") == [
        ({COMPRADOR: servicio, VENDEDOR: servicio},)
    ]


@pytest.mark.parametrize("vendedor", ["sin-jsonrpc", "fuera"])
def test_d_131_url_de_servicio_no_valida_deja_not_started(
    dsn: str, agentes: ServidorHttp, vendedor: str
) -> None:
    """Sin interfaz JSON-RPC, o con una URL de servicio de un origen no permitido."""
    ent = entorno(dsn, agentes)
    r = recibir(ent, mensaje(config(agentes, vendedor=vendedor)))
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    assert filas(
        dsn, "SELECT estado, failed_party_id, urls_servicio FROM sesiones"
    ) == [("NOT_STARTED", VENDEDOR, None)]


@pytest.mark.parametrize(
    "vendedor", ["sin", "opcional", "basura", "error", "redirige", "no-resuelve"]
)
def test_ac_04_06_agentcard_no_valida_deja_not_started(
    dsn: str, agentes: ServidorHttp, vendedor: str
) -> None:
    """AC-04-06, AC-04-31, D-99: sin extensión, opcional, no interpretable, error o redirección."""
    ent = entorno(dsn, agentes)
    c = config(agentes, vendedor=vendedor)
    r = recibir(ent, mensaje(c))
    if vendedor == "no-resuelve":
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(
                "UPDATE sesiones SET config = jsonb_set(config, '{parties,1,agentCardUrl}',"
                " '\"http://127.0.0.1:9/x\"')"
            )
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    assert filas(dsn, "SELECT estado, failed_party_id FROM sesiones") == [
        ("NOT_STARTED", VENDEDOR)
    ]
    # AC-04-06: no se envía SESSION_CLOSE; AC-04-31: la redirección no se sigue.
    assert all(v.startswith("GET") for v in agentes.visitas)
    assert agentes.visitas.count("GET /con.json") == 1


def test_ac_04_06_agentcard_lenta_supera_el_tiempo_del_turno(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent = entorno(dsn, agentes)
    c = config(agentes, vendedor="lenta", turnTimeoutSeconds=2, pollIntervalSeconds=1)
    r = recibir(ent, mensaje(c))
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    assert filas(dsn, "SELECT estado, failed_party_id FROM sesiones") == [
        ("NOT_STARTED", VENDEDOR)
    ]


def test_ac_04_07_si_fallan_las_dos_es_la_primera_de_parties(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent = entorno(dsn, agentes)
    c = config(agentes, comprador="sin", vendedor="basura")
    c["parties"].reverse()
    r = recibir(ent, mensaje(c))
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    assert filas(dsn, "SELECT failed_party_id FROM sesiones") == [(VENDEDOR,)]


def test_ac_04_09_y_25_la_task_se_completa_con_la_ultima_sesion(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-09, AC-04-25, D-94, D-97, D-104."""
    ent = entorno(dsn, agentes)
    r = recibir(ent, mensaje(config(agentes), config(agentes, vendedor="sin")))
    por_item = dict(filas(dsn, "SELECT item_id, session_id::text FROM sesiones"))

    asyncio.run(comprobar_sesion(ent, por_item["i0"]))
    t = task_guardada(dsn, r.task.id)
    assert t.status.state == TaskState.TASK_STATE_WORKING
    assert not t.artifacts

    asyncio.run(comprobar_sesion(ent, por_item["i1"]))
    t = task_guardada(dsn, r.task.id)
    assert t.status.state == TaskState.TASK_STATE_COMPLETED
    [artefacto] = t.artifacts
    assert list(artefacto.extensions) == [URI_EXTENSION]
    assert MessageToDict(artefacto.metadata)[URI_EXTENSION] == {
        "type": "OPEN_ROUND",
        "sender": "ORCHESTRATOR",
    }
    [parte] = artefacto.parts
    assert parte.media_type == MEDIA_RESULTADO
    [(request_id,)] = filas(dsn, "SELECT request_id::text FROM peticiones")
    assert datos_de(parte) == {
        "requestId": request_id,
        "round": 1,
        "sessions": [
            {"itemId": "i0", "sessionId": por_item["i0"], "started": True},
            {
                "itemId": "i1",
                "sessionId": por_item["i1"],
                "started": False,
                "failedPartyId": VENDEDOR,
            },
        ],
    }


def test_ac_04_09_ronda_con_todas_las_sesiones_en_not_started(
    dsn: str, agentes: ServidorHttp
) -> None:
    """Flujo 10a de CU-04: la Task se completa igualmente."""
    ent = entorno(dsn, agentes)
    r = recibir(ent, mensaje(config(agentes, vendedor="sin")))
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    assert task_guardada(dsn, r.task.id).status.state == TaskState.TASK_STATE_COMPLETED


def test_salidas_en_paralelo_completan_la_task(dsn: str, agentes: ServidorHttp) -> None:
    """D-63, D-97: la escritura por versión de la petición no pierde ninguna salida."""
    ent = entorno(dsn, agentes)
    r = recibir(ent, mensaje(*[config(agentes) for _ in range(5)]))

    async def todas() -> None:
        await asyncio.gather(*[comprobar_sesion(ent, s) for s in r.sesiones])

    asyncio.run(todas())
    assert filas(dsn, "SELECT count(*) FROM sesiones WHERE estado = 'NEGOTIATING'") == [
        (5,)
    ]
    t = task_guardada(dsn, r.task.id)
    assert t.status.state == TaskState.TASK_STATE_COMPLETED
    assert len(t.artifacts) == 1


def test_flujo_9a_version_cambiada_descarta_el_trabajo(
    dsn: str, agentes: ServidorHttp
) -> None:
    """D-63: si otra instancia escribió durante la comprobación, no se pisa."""
    ent = entorno(dsn, agentes)
    r = recibir(
        ent,
        mensaje(config(agentes, vendedor="lenta", turnTimeoutSeconds=10)),
    )

    async def carrera() -> None:
        comprobacion = asyncio.create_task(comprobar_sesion(ent, r.sesiones[0]))
        await asyncio.sleep(0.5)
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute("UPDATE sesiones SET version = version + 100")
        await comprobacion

    asyncio.run(carrera())
    assert filas(dsn, "SELECT estado FROM sesiones") == [("CREATED",)]
    assert task_guardada(dsn, r.task.id).status.state == TaskState.TASK_STATE_WORKING


def test_flujo_6c_identificador_repetido_genera_otro(
    dsn: str, agentes: ServidorHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-67: un `sessionId` o `requestId` que ya existe se vuelve a generar."""
    ent = entorno(dsn, agentes)
    recibir(ent, mensaje(config(agentes), message_id="m1"))
    [(existente,)] = filas(dsn, "SELECT session_id FROM sesiones")
    secuencia = iter([uuid4(), uuid4(), existente])  # petición, Task y sesión

    def generar() -> UUID:
        return next(secuencia, None) or uuid4()

    monkeypatch.setattr(rondas, "uuid4", generar)
    recibir(ent, mensaje(config(agentes), message_id="m2"))
    assert filas(dsn, "SELECT count(*) FROM sesiones") == [(2,)]
    assert filas(dsn, "SELECT count(*) FROM peticiones") == [(2,)]


def test_ac_04_11_rechazo_con_todos_los_fallos_y_sin_sesiones(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-11, AC-04-25, D-89, D-97, D-101, D-104."""
    r = recibir(
        entorno(dsn, agentes),
        mensaje(config(agentes, maxTurns=1, validationMode="RARO")),
    )
    assert r.sesiones == []
    t = task_guardada(dsn, r.task.id)
    assert t.status.state == TaskState.TASK_STATE_REJECTED
    aviso = t.status.message
    assert list(aviso.extensions) == [URI_EXTENSION]
    assert MessageToDict(aviso.metadata)[URI_EXTENSION] == {
        "type": "OPEN_ROUND",
        "sender": "ORCHESTRATOR",
    }
    [parte] = aviso.parts
    assert parte.media_type == MEDIA_RESULTADO
    assert datos_de(parte) == {
        "rejections": [
            {"code": "INVALID_CONFIG", "field": "body.sessions.0.config.maxTurns"},
            {"code": "UNKNOWN_VALUE", "field": "body.sessions.0.config.validationMode"},
        ]
    }
    assert filas(dsn, "SELECT count(*) FROM sesiones") == [(0,)]
    assert filas(dsn, "SELECT count(*) FROM peticiones") == [(0,)]
    assert filas(
        dsn,
        "SELECT tipo, request_id, ronda, sender, identidad, message_id, task_id::text,"
        " resultado, codigos FROM registro_peticiones",
    ) == [
        (
            "OPEN_ROUND",
            None,
            None,
            COMPRADOR,
            COMPRADOR,
            "m1",
            r.task.id,
            "RECHAZADA",
            ["INVALID_CONFIG", "UNKNOWN_VALUE"],
        )
    ]


def test_entrada_aceptada_en_el_registro(dsn: str, agentes: ServidorHttp) -> None:
    """D-89, D-98: una entrada con `requestId`, ronda y `taskId`."""
    r = recibir(entorno(dsn, agentes), mensaje(config(agentes)))
    [(request_id,)] = filas(dsn, "SELECT request_id FROM peticiones")
    assert filas(
        dsn,
        "SELECT tipo, request_id, ronda, sender, identidad, message_id, task_id::text,"
        " resultado, codigos FROM registro_peticiones",
    ) == [
        (
            "OPEN_ROUND",
            request_id,
            1,
            COMPRADOR,
            COMPRADOR,
            "m1",
            r.task.id,
            "ACEPTADA",
            [],
        )
    ]


def test_ac_04_24_y_27_rechazo_sin_type_legible_va_sin_sobre(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-24, AC-04-27, D-103, D-106: queda en el registro y sin sobre."""
    m = mensaje(config(agentes), media="application/json")
    m.metadata.Clear()
    r = recibir(entorno(dsn, agentes), m)
    t = task_guardada(dsn, r.task.id)
    assert t.status.state == TaskState.TASK_STATE_REJECTED
    aviso = t.status.message
    assert list(aviso.extensions) == [URI_EXTENSION]
    assert not MessageToDict(aviso.metadata)
    assert datos_de(aviso.parts[0]) == {
        "rejections": [{"code": "INVALID_MESSAGE", "field": "message"}]
    }
    assert filas(
        dsn, "SELECT tipo, sender, identidad, codigos FROM registro_peticiones"
    ) == [(None, None, COMPRADOR, ["INVALID_MESSAGE"])]


def test_ac_04_27_rechazo_con_type_legible_lleva_sobre(
    dsn: str, agentes: ServidorHttp
) -> None:
    m = mensaje(config(agentes), media="application/json")
    r = recibir(entorno(dsn, agentes), m)
    aviso = task_guardada(dsn, r.task.id).status.message
    assert MessageToDict(aviso.metadata)[URI_EXTENSION] == {
        "type": "OPEN_ROUND",
        "sender": "ORCHESTRATOR",
    }


def test_ac_04_29_sender_suplantado_no_bloquea_el_message_id(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-29, D-128: el rechazo por suplantación no cuenta para la unicidad."""
    ent = entorno(dsn, agentes)
    falso = recibir(
        ent, mensaje(config(agentes), message_id="m1"), identidad="atacante"
    )
    assert falso.task.status.state == TaskState.TASK_STATE_REJECTED
    autentico = recibir(ent, mensaje(config(agentes), message_id="m1"))
    assert autentico.task.status.state == TaskState.TASK_STATE_WORKING


def test_ac_04_30_leer_task_solo_de_su_identidad(
    dsn: str, agentes: ServidorHttp
) -> None:
    r = recibir(entorno(dsn, agentes), mensaje(config(agentes)))
    assert asyncio.run(leer_task(dsn, r.task.id, "otro")) is None
    assert asyncio.run(leer_task(dsn, str(uuid4()), COMPRADOR)) is None
    assert asyncio.run(leer_task(dsn, "no-es-uuid", COMPRADOR)) is None


def test_turn_timeout_grande_no_bloquea_la_sesion(
    dsn: str, agentes: ServidorHttp
) -> None:
    """`maquina-estados.md` §5: `turnTimeoutSeconds` no tiene máximo."""
    ent = entorno(dsn, agentes)
    r = recibir(ent, mensaje(config(agentes, turnTimeoutSeconds=10_000_000_000)))
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    assert filas(dsn, "SELECT estado FROM sesiones") == [("NEGOTIATING",)]


def test_d_65_la_transicion_a_negotiating_renueva_el_arrendamiento(
    dsn: str, agentes: ServidorHttp
) -> None:
    """`maquina-estados.md` §3: se renueva en cada transición."""
    ent = entorno(dsn, agentes)
    c = config(agentes, vendedor="lenta", turnTimeoutSeconds=10)
    c["parties"][1]["agentCardUrl"] = f"{agentes.url}/lenta.json"
    r = recibir(ent, mensaje(c))
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    [(segundos,)] = filas(
        dsn,
        "SELECT extract(epoch FROM arrendamiento_hasta - clock_timestamp()) FROM sesiones",
    )
    # Dura 11 s y la AgentCard tarda 3: sin renovar quedarían unos 8.
    assert segundos > 10


@pytest.mark.parametrize("original", ["aceptado", "rechazado"])
def test_ac_04_18_duplicado_tras_la_comprobacion_devuelve_la_task_original(
    dsn: str, agentes: ServidorHttp, original: str
) -> None:
    """AC-04-18, flujo 6b, D-98: la entrada choca; se devuelve la Task en su estado actual
    y no se escribe nada más."""
    ent = entorno(dsn, agentes)
    c = config(agentes) if original == "aceptado" else config(agentes, maxTurns=1.0)
    primera = recibir(ent, mensaje(c))
    if original == "aceptado":
        asyncio.run(comprobar_sesion(ent, primera.sesiones[0]))
    antes = [
        filas(dsn, f"SELECT count(*) FROM {t}")
        for t in ("peticiones", "sesiones", "tareas", "registro_peticiones")
    ]

    segunda = recibir(ent, mensaje(c))

    assert segunda.task == task_guardada(dsn, primera.task.id)
    assert segunda.sesiones == []
    assert [
        filas(dsn, f"SELECT count(*) FROM {t}")
        for t in ("peticiones", "sesiones", "tareas", "registro_peticiones")
    ] == antes


def test_ac_04_19_dos_copias_a_la_vez_crean_una_sola_ronda(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-19, flujo 6b: dos conexiones a la vez; la segunda devuelve la misma Task."""
    ent = entorno(dsn, agentes)
    m = mensaje(config(agentes))
    validada = validar_peticion(m, {URI_EXTENSION}, COMPRADOR, ent.origenes)

    async def a_la_vez() -> list[rondas.Recepcion]:
        return await asyncio.gather(
            recibir_peticion(ent, m, validada, COMPRADOR),
            recibir_peticion(ent, m, validada, COMPRADOR),
        )

    una, otra = asyncio.run(a_la_vez())
    assert una.task.id == otra.task.id
    assert sorted([len(una.sesiones), len(otra.sesiones)]) == [0, 1]
    assert filas(dsn, "SELECT count(*) FROM peticiones") == [(1,)]
    assert filas(dsn, "SELECT count(*) FROM sesiones") == [(1,)]
    assert filas(dsn, "SELECT count(*) FROM registro_peticiones") == [(1,)]


def test_flujo_6b_sin_task_original_lanza_runtime_error(
    dsn: str, agentes: ServidorHttp
) -> None:
    """Flujo 6b, D-98: si el índice de duplicados choca pero no hay Task original, no se
    inventa una respuesta: RuntimeError con el messageId."""
    ent = entorno(dsn, agentes)
    m = mensaje(config(agentes))
    validada = validar_peticion(m, {URI_EXTENSION}, COMPRADOR, ent.origenes)
    # El diag de psycopg no se puede construir a mano; basta con su constraint_name.
    error = SimpleNamespace(
        diag=SimpleNamespace(constraint_name=rondas.INDICE_DUPLICADOS)
    )

    with pytest.raises(RuntimeError, match=m.message_id):
        asyncio.run(rondas.recepcion_original(ent, error, validada, m))  # type: ignore[arg-type]


def test_ac_04_06_el_unico_tiempo_maximo_es_turn_timeout(
    dsn: str, agentes: ServidorHttp
) -> None:
    """D-99: una AgentCard que tarda 6 s es válida con `turnTimeoutSeconds = 10`."""
    ent = entorno(dsn, agentes)
    c = config(agentes, vendedor="seis-segundos", turnTimeoutSeconds=10)
    r = recibir(ent, mensaje(c))
    asyncio.run(comprobar_sesion(ent, r.sesiones[0]))
    assert filas(dsn, "SELECT estado FROM sesiones") == [("NEGOTIATING",)]


# --- Ronda ≥ 2 (feature/varias-sesiones) ---------------------------------------------------


def primera_ronda(
    dsn: str, agentes: ServidorHttp, n: int = 2
) -> tuple[str, dict[str, str]]:
    """Ronda 1 con `n` partidas fuera de `CREATED`: `requestId` y sesión por `itemId`."""
    ent = entorno(dsn, agentes)
    r = recibir(ent, mensaje(*[config(agentes)] * n, message_id="ronda-1"))
    for s in r.sesiones:
        asyncio.run(comprobar_sesion(ent, s))
    [(request_id,)] = filas(dsn, "SELECT request_id::text FROM peticiones")
    return request_id, dict(
        filas(dsn, "SELECT item_id, session_id::text FROM sesiones")
    )


def poner(dsn: str, session_id: str, estado: str, outcome: str | None = None) -> None:
    with psycopg.connect(dsn) as c:
        c.execute(
            "UPDATE sesiones SET estado = %s, subestado = NULL, resultado = %s"
            " WHERE session_id = %s",
            (estado, outcome and Jsonb({"outcome": outcome}), session_id),
        )


def ronda_2(
    dsn: str,
    agentes: ServidorHttp,
    request_id: str,
    items: list[str],
    message_id: str = "ronda-2",
    identidad: str = COMPRADOR,
) -> rondas.Recepcion:
    m = mensaje(
        *[config(agentes)] * len(items),
        message_id=message_id,
        request_id=request_id,
        items=items,
    )
    return recibir(entorno(dsn, agentes), m, identidad)


def rechazos(r: rondas.Recepcion) -> list[tuple[str, str]]:
    assert r.task.status.state == TaskState.TASK_STATE_REJECTED
    return [
        (x["code"], x["field"])
        for x in datos_de(r.task.status.message.parts[0])["rejections"]
    ]


def entrada(dsn: str, message_id: str) -> tuple[Any, ...]:
    [fila] = filas(
        dsn,
        "SELECT request_id::text, ronda, resultado, codigos FROM registro_peticiones"
        f" WHERE message_id = '{message_id}'",
    )
    return fila


def test_ac_04_04_ronda_2_numera_y_anota_las_mantenidas(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-04, D-79, D-83: ronda 2 con la partida fallida; la que sigue en HELD, mantenida."""
    request_id, por_item = primera_ronda(dsn, agentes)
    poner(dsn, por_item["i0"], "HELD")
    poner(dsn, por_item["i1"], "CLOSED", "NO_AGREEMENT")

    r = ronda_2(dsn, agentes, request_id, ["i1"])
    assert r.task.status.state == TaskState.TASK_STATE_WORKING
    [nueva] = r.sesiones
    [(rondas_guardadas,)] = filas(dsn, "SELECT rondas FROM peticiones")
    assert [x["numero"] for x in rondas_guardadas] == [1, 2]
    assert rondas_guardadas[1]["sesiones"] == [{"itemId": "i1", "sessionId": nueva}]
    assert rondas_guardadas[1]["mantenidas"] == [
        {"itemId": "i0", "sessionId": por_item["i0"]}
    ]
    assert rondas_guardadas[1]["taskId"] == r.task.id
    assert filas(
        dsn,
        f"SELECT request_id::text, ronda, estado FROM sesiones WHERE session_id = '{nueva}'",
    ) == [(request_id, 2, "CREATED")]
    assert entrada(dsn, "ronda-2") == (request_id, 2, "ACEPTADA", [])

    # La Task de la ronda 2 se completa con su sesión, sin tocar la de la ronda 1.
    asyncio.run(comprobar_sesion(entorno(dsn, agentes), nueva))
    t = task_guardada(dsn, r.task.id)
    assert t.status.state == TaskState.TASK_STATE_COMPLETED
    assert datos_de(t.artifacts[0].parts[0]) == {
        "requestId": request_id,
        "round": 2,
        "sessions": [{"itemId": "i1", "sessionId": nueva, "started": True}],
    }


def test_ac_04_04_ronda_3_numera_la_siguiente(dsn: str, agentes: ServidorHttp) -> None:
    request_id, por_item = primera_ronda(dsn, agentes, n=1)
    poner(dsn, por_item["i0"], "CLOSED", "NO_AGREEMENT")
    [s2] = ronda_2(dsn, agentes, request_id, ["i0"]).sesiones
    poner(dsn, s2, "CLOSED", "WITHDRAWN")
    ronda_2(dsn, agentes, request_id, ["i0"], message_id="ronda-3")
    [(rondas_guardadas,)] = filas(dsn, "SELECT rondas FROM peticiones")
    assert [x["numero"] for x in rondas_guardadas] == [1, 2, 3]
    assert entrada(dsn, "ronda-3")[:2] == (request_id, 3)


@pytest.mark.parametrize("otro", ["desconocida", "de-otro-comprador", "no-es-uuid"])
def test_ac_04_14_request_id_desconocido_o_de_otro_comprador(
    dsn: str, agentes: ServidorHttp, otro: str
) -> None:
    """AC-04-14, D-102, D-134, D-139: con un `requestId` desconocido, de otro comprador o que no
    es UUID, la entrada va sin él ni ronda."""
    request_id, _ = primera_ronda(dsn, agentes, n=1)
    pedido = {
        "desconocida": str(uuid4()),
        "de-otro-comprador": request_id,
        "no-es-uuid": "x",
    }[otro]
    if otro == "de-otro-comprador":
        with psycopg.connect(dsn) as c:
            c.execute("UPDATE peticiones SET comprador = 'otro'")
    r = ronda_2(dsn, agentes, pedido, ["i9"])
    assert rechazos(r) == [("UNKNOWN_REQUEST", "body.requestId")]
    assert entrada(dsn, "ronda-2") == (None, None, "RECHAZADA", ["UNKNOWN_REQUEST"])
    assert filas(dsn, "SELECT count(*) FROM sesiones") == [(1,)]


@pytest.mark.parametrize("estado", ["CREATED", "NEGOTIATING"])
def test_ac_04_15_sesion_en_curso_da_round_conflict(
    dsn: str, agentes: ServidorHttp, estado: str
) -> None:
    """AC-04-15, D-100, D-139: la entrada rechazada lleva el `requestId` y la última ronda."""
    request_id, por_item = primera_ronda(dsn, agentes)
    poner(dsn, por_item["i0"], "CLOSED", "NO_AGREEMENT")
    poner(dsn, por_item["i1"], estado)
    r = ronda_2(dsn, agentes, request_id, ["i0"])
    assert rechazos(r) == [("ROUND_CONFLICT", "body.requestId")]
    assert entrada(dsn, "ronda-2") == (request_id, 1, "RECHAZADA", ["ROUND_CONFLICT"])
    [(rondas_guardadas,)] = filas(dsn, "SELECT rondas FROM peticiones")
    assert len(rondas_guardadas) == 1
    assert filas(dsn, "SELECT count(*) FROM sesiones") == [(2,)]


def test_ac_04_16_item_en_held_da_round_conflict(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-16, D-100: el conflicto va en la ruta del `itemId`, junto a otros fallos."""
    request_id, por_item = primera_ronda(dsn, agentes)
    poner(dsn, por_item["i0"], "HELD")
    poner(dsn, por_item["i1"], "CLOSED", "NO_AGREEMENT")
    m = mensaje(
        config(agentes),
        config(agentes, maxTurns=1),
        message_id="ronda-2",
        request_id=request_id,
        items=["i1", "i0"],
    )
    r = recibir(entorno(dsn, agentes), m)
    assert rechazos(r) == [
        ("INVALID_CONFIG", "body.sessions.1.config.maxTurns"),
        ("ROUND_CONFLICT", "body.sessions.1.itemId"),
    ]
    assert entrada(dsn, "ronda-2")[:2] == (request_id, 1)


@pytest.mark.parametrize(
    ("estado", "outcome", "conflicto"),
    [
        ("CLOSING", "AGREEMENT", True),
        ("CLOSED", "AGREEMENT", True),
        ("CLOSED", "NO_AGREEMENT", False),
        ("CLOSED", "RELEASED", False),
        ("NOT_STARTED", None, False),
    ],
)
def test_ac_04_26_item_confirmado_da_round_conflict(
    dsn: str, agentes: ServidorHttp, estado: str, outcome: str | None, conflicto: bool
) -> None:
    """AC-04-26, D-105: solo una partida ya confirmada impide reabrirla."""
    request_id, por_item = primera_ronda(dsn, agentes, n=1)
    poner(dsn, por_item["i0"], estado, outcome)
    r = ronda_2(dsn, agentes, request_id, ["i0"])
    if conflicto:
        assert rechazos(r) == [("ROUND_CONFLICT", "body.sessions.0.itemId")]
    else:
        assert r.task.status.state == TaskState.TASK_STATE_WORKING


def test_ac_04_15_y_16_round_conflict_en_las_dos_rutas(
    dsn: str, agentes: ServidorHttp
) -> None:
    """Suposición de la propuesta: un `ROUND_CONFLICT` en `body.requestId` no anula el
    `requestId`; los `itemId` también se comprueban."""
    request_id, por_item = primera_ronda(dsn, agentes)
    poner(dsn, por_item["i0"], "HELD")
    poner(dsn, por_item["i1"], "NEGOTIATING")
    r = ronda_2(dsn, agentes, request_id, ["i0"])
    assert rechazos(r) == [
        ("ROUND_CONFLICT", "body.requestId"),
        ("ROUND_CONFLICT", "body.sessions.0.itemId"),
    ]


def test_ac_04_20_dos_rondas_distintas_a_la_vez(
    dsn: str, agentes: ServidorHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-04-20, flujo 6a, D-101: la otra ronda se acepta entre la lectura y la escritura de
    esta; su escritura por versión falla, relee y se rechaza con ROUND_CONFLICT."""
    request_id, por_item = primera_ronda(dsn, agentes)
    poner(dsn, por_item["i0"], "CLOSED", "NO_AGREEMENT")
    poner(dsn, por_item["i1"], "CLOSED", "NO_AGREEMENT")
    ent = entorno(dsn, agentes)
    leer = rondas.leer_peticion
    adelantada: list[rondas.Recepcion] = []
    lecturas: list[str] = []
    primera = True

    async def leer_y_dejar_pasar(*args: Any) -> Any:
        nonlocal primera
        leida = await leer(*args)
        lecturas.append("primera" if primera else "otra")
        if primera:  # solo la primera lectura; la otra ronda lee sin interrupción
            primera = False
            m = mensaje(
                config(agentes), message_id="otra", request_id=request_id, items=["i1"]
            )
            validada = validar_peticion(m, {URI_EXTENSION}, COMPRADOR, ent.origenes)
            adelantada.append(await recibir_peticion(ent, m, validada, COMPRADOR))
        return leida

    monkeypatch.setattr(rondas, "leer_peticion", leer_y_dejar_pasar)
    r = ronda_2(dsn, agentes, request_id, ["i0"])

    assert adelantada[0].task.status.state == TaskState.TASK_STATE_WORKING
    # Esta ronda leyó dos veces: la escritura por versión falló y se releyó (flujo 6a).
    assert lecturas == ["primera", "otra", "otra"]
    assert rechazos(r) == [("ROUND_CONFLICT", "body.requestId")]
    [(rondas_guardadas,)] = filas(dsn, "SELECT rondas FROM peticiones")
    assert [x["numero"] for x in rondas_guardadas] == [1, 2]
    assert entrada(dsn, "otra")[:3] == (request_id, 2, "ACEPTADA")
    assert entrada(dsn, "ronda-2") == (request_id, 2, "RECHAZADA", ["ROUND_CONFLICT"])


def test_ac_04_08_un_intento_por_parte_y_sesion(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-08, D-99: la misma parte en dos sesiones se pide una vez en cada una, también
    si falla."""
    ent = entorno(dsn, agentes)
    r = recibir(ent, mensaje(*[config(agentes, vendedor="error")] * 2))
    for s in r.sesiones:
        asyncio.run(comprobar_sesion(ent, s))
    assert agentes.visitas.count("GET /con.json") == 2
    assert agentes.visitas.count("GET /error.json") == 2


def test_ac_04_10_instancias_distintas_completan_la_task_una_vez(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-10, D-63, D-97: cada instancia saca su sesión de CREATED a la vez."""
    a, b = entorno(dsn, agentes), entorno(dsn, agentes, "instancia-b")
    r = recibir(a, mensaje(config(agentes), config(agentes)))
    with psycopg.connect(dsn) as c:
        c.execute(
            "UPDATE sesiones SET instancia = 'instancia-b' WHERE session_id = %s",
            (r.sesiones[1],),
        )

    async def a_la_vez() -> None:
        await asyncio.gather(
            comprobar_sesion(a, r.sesiones[0]), comprobar_sesion(b, r.sesiones[1])
        )

    asyncio.run(a_la_vez())
    t = task_guardada(dsn, r.task.id)
    assert t.status.state == TaskState.TASK_STATE_COMPLETED
    assert len(t.artifacts) == 1
    assert len(datos_de(t.artifacts[0].parts[0])["sessions"]) == 2


def test_d_140_item_repetido_y_en_held_un_fallo_por_ruta(
    dsn: str, agentes: ServidorHttp
) -> None:
    """D-140: la aparición repetida lleva solo INVALID_CONFIG; la primera, ROUND_CONFLICT."""
    request_id, por_item = primera_ronda(dsn, agentes, n=1)
    poner(dsn, por_item["i0"], "HELD")
    r = ronda_2(dsn, agentes, request_id, ["i0", "i0"])
    assert rechazos(r) == [
        ("ROUND_CONFLICT", "body.sessions.0.itemId"),
        ("INVALID_CONFIG", "body.sessions.1.itemId"),
    ]


# --- D-141 y tests pendientes del revisor de varias-sesiones ---------------------------------


def test_d_141_ronda_2_con_el_request_id_en_mayusculas(
    dsn: str, agentes: ServidorHttp
) -> None:
    request_id, por_item = primera_ronda(dsn, agentes, n=1)
    poner(dsn, por_item["i0"], "CLOSED", "NO_AGREEMENT")
    r = ronda_2(dsn, agentes, request_id.upper(), ["i0"])
    assert r.task.status.state == TaskState.TASK_STATE_WORKING
    assert entrada(dsn, "ronda-2") == (request_id, 2, "ACEPTADA", [])


@pytest.mark.parametrize("forma", ["sin-guiones", "entre-llaves"])
def test_d_141_ninguna_otra_forma_del_uuid(
    dsn: str, agentes: ServidorHttp, forma: str
) -> None:
    request_id, por_item = primera_ronda(dsn, agentes, n=1)
    poner(dsn, por_item["i0"], "CLOSED", "NO_AGREEMENT")
    pedido = {
        "sin-guiones": request_id.replace("-", ""),
        "entre-llaves": "{" + request_id + "}",
    }[forma]
    r = ronda_2(dsn, agentes, pedido, ["i0"])
    assert rechazos(r) == [("UNKNOWN_REQUEST", "body.requestId")]


def en_conflicto(dsn: str, agentes: ServidorHttp) -> str:
    """Petición cuya ronda 2 daría ROUND_CONFLICT en `requestId` y en `i0`."""
    request_id, por_item = primera_ronda(dsn, agentes)
    poner(dsn, por_item["i0"], "HELD")
    poner(dsn, por_item["i1"], "NEGOTIATING")
    return request_id


def test_ac_04_29_sender_suplantado_solo_not_authorized(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-29, D-128, D-139: sin comprobar la petición; la entrada sin `requestId` ni ronda."""
    request_id = en_conflicto(dsn, agentes)
    r = ronda_2(dsn, agentes, request_id, ["i0"], identidad="otro")
    assert rechazos(r) == [("NOT_AUTHORIZED", "envelope.sender")]
    assert entrada(dsn, "ronda-2") == (None, None, "RECHAZADA", ["NOT_AUTHORIZED"])


def test_d_117_request_id_con_tipo_erroneo_sin_round_conflict(
    dsn: str, agentes: ServidorHttp
) -> None:
    en_conflicto(dsn, agentes)
    m = mensaje(config(agentes), message_id="ronda-2", request_id=1, items=["i0"])
    r = recibir(entorno(dsn, agentes), m)
    assert rechazos(r) == [("WRONG_TYPE", "body.requestId")]


def test_ac_04_32_sender_ausente_sin_unknown_request_ni_round_conflict(
    dsn: str, agentes: ServidorHttp
) -> None:
    request_id = en_conflicto(dsn, agentes)
    m = mensaje(
        config(agentes),
        sender=None,
        message_id="ronda-2",
        request_id=request_id,
        items=["i0"],
    )
    r = recibir(entorno(dsn, agentes), m)
    assert rechazos(r) == [("MISSING_FIELD", "envelope.sender")]


def test_ac_04_20_otra_escritura_deja_la_peticion_libre(
    dsn: str, agentes: ServidorHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-04-20, flujo 6a, D-101: la escritura por versión falla, se relee y, como la petición
    sigue libre, se acepta como ronda 2."""
    request_id, por_item = primera_ronda(dsn, agentes, n=1)
    poner(dsn, por_item["i0"], "CLOSED", "NO_AGREEMENT")
    leer = rondas.leer_peticion
    lecturas = 0

    async def leer_y_subir_version(*args: Any) -> Any:
        nonlocal lecturas
        leida = await leer(*args)
        lecturas += 1
        if lecturas == 1:
            with psycopg.connect(dsn) as c:
                c.execute("UPDATE peticiones SET version = version + 1")
        return leida

    monkeypatch.setattr(rondas, "leer_peticion", leer_y_subir_version)
    r = ronda_2(dsn, agentes, request_id, ["i0"])
    assert lecturas == 2
    assert r.task.status.state == TaskState.TASK_STATE_WORKING
    assert entrada(dsn, "ronda-2") == (request_id, 2, "ACEPTADA", [])


def test_ac_04_08_misma_parte_en_la_ronda_1_y_en_la_2(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-04-08, D-99: cada ronda pide de nuevo la AgentCard de cada parte."""
    ent = entorno(dsn, agentes)
    m = mensaje(config(agentes, vendedor="error"), message_id="ronda-1")
    [s1] = recibir(ent, m).sesiones
    asyncio.run(comprobar_sesion(ent, s1))
    [(request_id,)] = filas(dsn, "SELECT request_id::text FROM peticiones")
    m = mensaje(
        config(agentes, vendedor="error"),
        message_id="ronda-2",
        request_id=request_id,
        items=["i0"],
    )
    [s2] = recibir(ent, m).sesiones
    asyncio.run(comprobar_sesion(ent, s2))
    assert agentes.visitas.count("GET /con.json") == 2
    assert agentes.visitas.count("GET /error.json") == 2
