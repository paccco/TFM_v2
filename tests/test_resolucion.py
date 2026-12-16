"""Capa del orquestador de CU-06: aplicar `RESOLVE_HOLDS` (D-88, D-95, D-96, D-110 a D-118).

Las sesiones se siembran en `HELD` tras un `ACCEPT` en el turno 3, dentro de una misma
petición. PostgreSQL real; solo se prueba lo que queda escrito y lo que se responde.
"""

import asyncio
import json
from decimal import Decimal
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from a2a.types.a2a_pb2 import Message, Part, Task, TaskState
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value

from orquestador.cliente_agentes import a_json
from orquestador.peticiones import (
    MEDIA_PETICION,
    MEDIA_RESULTADO,
    URI_EXTENSION,
    validar_peticion,
)
from orquestador.resolucion import resolver
from orquestador.rondas import Entorno, Recepcion, comprobar_sesion
from tests.conftest import ServidorHttp
from tests.test_rondas import config, entorno, mensaje, recibir, task_guardada
from tests.test_turnos import COMPRADOR, VENDEDOR, oferta, registro

CONTEXTOS = {COMPRADOR: "ctx-c", VENDEDOR: "ctx-v"}
PENDIENTES = {COMPRADOR: "PENDIENTE", VENDEDOR: "PENDIENTE"}
HELD_UNTIL = "2099-01-02 03:04:05+00"


def sembrar(
    dsn: str, agentes: ServidorHttp, n: int = 2, message_id: str = "m1"
) -> tuple[Entorno, str, list[str]]:
    """Petición con `n` sesiones en `HELD`, ordenadas por `itemId`, con sus actos aceptados."""
    ent = entorno(dsn, agentes)
    sesiones = recibir(
        ent,
        mensaje(*[config(agentes, vendedor="otro")] * n, message_id=message_id),
    ).sesiones
    for s in sesiones:
        asyncio.run(comprobar_sesion(ent, s))
    with psycopg.connect(dsn) as c:
        for s in sesiones:
            c.execute(
                """
                UPDATE sesiones
                SET estado = 'HELD', subestado = NULL, turn = 3, oferta_vigente = %s::jsonb,
                    oferta_acordada = %s::jsonb, held_until = %s,
                    envios_agreement = %s::jsonb, context_ids = %s::jsonb
                WHERE session_id = %s
                """,
                (
                    a_json(oferta("11.75")),
                    a_json(oferta("11.75")),
                    HELD_UNTIL,
                    a_json(PENDIENTES),
                    a_json(CONTEXTOS),
                    s,
                ),
            )
            for turn, emisor, tipo, precio in (
                (1, COMPRADOR, "PROPOSE", "10.10"),
                (2, VENDEDOR, "COUNTEROFFER", "11.75"),
                (3, COMPRADOR, "ACCEPT", None),
            ):
                c.execute(
                    """
                    INSERT INTO actos_aceptados (session_id, turn, emisor, tipo, oferta,
                                                 task_id, instante)
                    VALUES (%s, %s, %s, %s, %s::jsonb, 't', clock_timestamp())
                    """,
                    (s, turn, emisor, tipo, precio and a_json(oferta(precio))),
                )
        [(request_id,)] = c.execute(
            "SELECT request_id::text FROM sesiones WHERE session_id = %s",
            (sesiones[0],),
        ).fetchall()
    orden = registro(
        dsn,
        "SELECT session_id::text FROM sesiones WHERE request_id = "
        f"'{request_id}' ORDER BY item_id",
    )
    return ent, request_id, [s for (s,) in orden]


def peticion(
    cuerpo: dict[str, Any], sender: str = COMPRADOR, message_id: str = "r1"
) -> Message:
    m = Message(message_id=message_id, extensions=[URI_EXTENSION])
    ParseDict({URI_EXTENSION: {"type": "RESOLVE_HOLDS", "sender": sender}}, m.metadata)
    valor = Value()
    ParseDict(cuerpo, valor)
    m.parts.append(Part(data=valor, media_type=MEDIA_PETICION))
    return m


def resolver_(
    ent: Entorno,
    request_id: Any,
    confirm: list[Any],
    release: list[Any],
    identidad: str = COMPRADOR,
) -> Recepcion:
    m = peticion(
        {"requestId": request_id, "confirm": confirm, "release": release},
        sender=identidad,
    )
    validada = validar_peticion(m, {URI_EXTENSION}, identidad, ent.origenes)
    return asyncio.run(resolver(ent, m, validada, identidad))


def fila(dsn: str, session_id: str) -> dict[str, Any]:
    """Registro de sesión, con los números de los JSON exactos (D-37)."""
    with psycopg.connect(dsn) as c:
        psycopg.types.json.set_json_loads(
            lambda s: json.loads(s, parse_float=Decimal), context=c
        )
        cursor = c.execute(
            "SELECT * FROM sesiones WHERE session_id = %s", (session_id,)
        )
        f = cursor.fetchone()
        assert f is not None
        return {d.name: v for d, v in zip(cursor.description, f)}


def entradas(dsn: str) -> list[tuple[Any, ...]]:
    return registro(
        dsn,
        """
        SELECT tipo, request_id::text, ronda, sender, message_id, task_id::text, resultado,
               codigos
        FROM registro_peticiones WHERE tipo = 'RESOLVE_HOLDS' ORDER BY id
        """,
    )


def rechazos(task: Task) -> list[dict[str, Any]]:
    assert task.status.state == TaskState.TASK_STATE_REJECTED
    [parte] = task.status.message.parts
    return MessageToDict(parte.data)["rejections"]


def contar(dsn: str, tabla: str) -> int:
    [(n,)] = registro(dsn, f"SELECT count(*) FROM {tabla}")
    return n


# --- Petición aceptada -------------------------------------------------------------------


def test_ac_06_01_confirm_pasa_a_closing_con_agreement(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    resolver_(ent, request_id, [s0], [s1])
    f = fila(dsn, s0)
    assert f["estado"] == "CLOSING"
    assert f["resultado"] == {"outcome": "AGREEMENT", "agreedOffer": oferta("11.75")}


def test_ac_06_02_release_pasa_a_closing_con_released(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    resolver_(ent, request_id, [s0], [s1])
    f = fila(dsn, s1)
    assert f["estado"] == "CLOSING"
    assert f["resultado"] == {
        "outcome": "RELEASED",
        "releaseReason": "BUYER_DECISION",
        "lastOffers": [
            {"partyId": COMPRADOR, "offer": oferta("10.10")},
            {"partyId": VENDEDOR, "offer": oferta("11.75")},
        ],
    }


def test_ac_06_03_un_fallo_en_la_transaccion_no_deja_nada(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-06-03: el fallo se fuerza con un trigger en la última escritura."""
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    antes = [fila(dsn, s) for s in (s0, s1)]
    tareas = contar(dsn, "tareas")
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
        resolver_(ent, request_id, [s0], [s1])
    assert [fila(dsn, s) for s in (s0, s1)] == antes
    assert contar(dsn, "tareas") == tareas
    assert entradas(dsn) == []


def test_ac_06_04_envios_descartados_close_pendiente_y_sin_arrendamiento(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-06-04, D-95, D-96: aunque otra instancia tenga el arrendamiento."""
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    with psycopg.connect(dsn) as c:
        c.execute(
            "UPDATE sesiones SET instancia = 'instancia-b', envios_agreement = %s::jsonb",
            (a_json({COMPRADOR: "ENVIADO", VENDEDOR: "PENDIENTE"}),),
        )
    version = fila(dsn, s0)["version"]
    resolver_(ent, request_id, [s0], [s1])
    for s in (s0, s1):
        f = fila(dsn, s)
        assert f["envios_agreement"] == {COMPRADOR: "ENVIADO", VENDEDOR: "DESCARTADO"}
        assert f["envios_close"] == PENDIENTES
        assert f["instancia"] is None
        assert f["arrendamiento_hasta"] is None
    assert fila(dsn, s0)["version"] == version + 1


def test_ac_06_06_y_07_task_completada_con_artifact_de_resultado(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    recepcion = resolver_(ent, request_id, [s0], [s1])
    task = recepcion.task
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert task_guardada(dsn, task.id) == task
    [artefacto] = task.artifacts
    assert list(artefacto.extensions) == [URI_EXTENSION]
    assert MessageToDict(artefacto.metadata) == {
        URI_EXTENSION: {"type": "RESOLVE_HOLDS", "sender": "ORCHESTRATOR"}
    }
    [parte] = artefacto.parts
    assert parte.media_type == MEDIA_RESULTADO
    assert MessageToDict(parte.data) == {
        "requestId": request_id,
        "confirmed": [s0],
        "released": [s1],
    }
    assert recepcion.sesiones == []
    assert recepcion.cerrar == [s0, s1]


def test_d_118_entrada_aceptada_con_la_ultima_ronda(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    task = resolver_(ent, request_id, [s1, s0], []).task
    assert entradas(dsn) == [
        ("RESOLVE_HOLDS", request_id, 1, COMPRADOR, "r1", task.id, "ACEPTADA", [])
    ]
    assert MessageToDict(task.artifacts[0].parts[0].data)["confirmed"] == [s1, s0]


# --- Rechazos ----------------------------------------------------------------------------


def test_ac_06_07_y_08_rechazo_con_sobre_y_todos_los_fallos_sin_tocar_sesiones(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    with psycopg.connect(dsn) as c:
        c.execute("UPDATE sesiones SET estado = 'CLOSING' WHERE session_id = %s", (s1,))
    antes = [fila(dsn, s) for s in (s0, s1)]
    task = resolver_(ent, request_id, [s0, s0], [s1]).task

    assert rechazos(task) == [
        {"code": "INVALID_REQUEST", "field": "body.confirm.1"},
        {"code": "NOT_HELD", "field": "body.release.0"},
    ]
    aviso = task.status.message
    assert list(aviso.extensions) == [URI_EXTENSION]
    assert MessageToDict(aviso.metadata) == {
        URI_EXTENSION: {"type": "RESOLVE_HOLDS", "sender": "ORCHESTRATOR"}
    }
    assert task_guardada(dsn, task.id) == task
    assert [fila(dsn, s) for s in (s0, s1)] == antes
    assert entradas(dsn) == [
        (
            "RESOLVE_HOLDS",
            request_id,
            1,
            COMPRADOR,
            "r1",
            task.id,
            "RECHAZADA",
            ["INVALID_REQUEST", "NOT_HELD"],
        )
    ]


def test_ac_06_09_una_sesion_fuera_de_held_rechaza_la_peticion_entera(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    with psycopg.connect(dsn) as c:
        c.execute("UPDATE sesiones SET estado = 'CLOSING' WHERE session_id = %s", (s0,))
    antes = fila(dsn, s1)
    task = resolver_(ent, request_id, [s0], [s1]).task
    assert rechazos(task) == [{"code": "NOT_HELD", "field": "body.confirm.0"}]
    assert fila(dsn, s1) == antes


def test_ac_06_10_sesion_de_otra_peticion_o_inexistente_es_not_held(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-06-10 y AC-06-12, D-112: solo `code` y `field`, sin el estado de la sesión."""
    ent, request_id, [s0] = sembrar(dsn, agentes, n=1)
    _, _, [ajena] = sembrar(dsn, agentes, n=1, message_id="m2")
    task = resolver_(ent, request_id, [s0, ajena], [str(uuid4()), "no-es-un-uuid"]).task
    assert rechazos(task) == [
        {"code": "NOT_HELD", "field": "body.confirm.1"},
        {"code": "NOT_HELD", "field": "body.release.0"},
        {"code": "NOT_HELD", "field": "body.release.1"},
    ]
    assert fila(dsn, ajena)["estado"] == "HELD"


def test_ac_06_11_plazo_vencido_es_not_held_y_la_sesion_sigue_en_held(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-06-11, D-111: con el reloj de la base de datos; el rechazo no aplica la caducidad."""
    ent, request_id, [s0] = sembrar(dsn, agentes, n=1)
    with psycopg.connect(dsn) as c:
        c.execute("UPDATE sesiones SET held_until = clock_timestamp() - interval '1 s'")
    antes = fila(dsn, s0)
    task = resolver_(ent, request_id, [s0], []).task
    assert rechazos(task) == [{"code": "NOT_HELD", "field": "body.confirm.0"}]
    assert fila(dsn, s0) == antes


@pytest.mark.parametrize("caso", ["inexistente", "no-uuid", "de-otro-comprador"])
def test_ac_06_13_unknown_request_sin_comprobar_sesiones(
    dsn: str, agentes: ServidorHttp, caso: str
) -> None:
    """AC-06-13, D-113, D-117: sin `NOT_HELD`, y la entrada sin `requestId` ni ronda."""
    ent, request_id, [s0] = sembrar(dsn, agentes, n=1)
    identidad = COMPRADOR
    if caso == "inexistente":
        request_id = str(uuid4())
    elif caso == "no-uuid":
        request_id = "x"
    else:
        identidad = "comprador-2"
    task = resolver_(ent, request_id, [s0, str(uuid4())], [], identidad).task
    assert rechazos(task) == [{"code": "UNKNOWN_REQUEST", "field": "body.requestId"}]
    [entrada] = entradas(dsn)
    assert entrada[1:3] == (None, None)
    assert fila(dsn, s0)["estado"] == "HELD"


def resolver_mensaje(ent: Entorno, m: Message, identidad: str = COMPRADOR) -> Recepcion:
    validada = validar_peticion(m, {URI_EXTENSION}, identidad, ent.origenes)
    return asyncio.run(resolver(ent, m, validada, identidad))


def fuera_de_held(dsn: str, *sesiones: str) -> None:
    with psycopg.connect(dsn) as c:
        c.execute(
            "UPDATE sesiones SET estado = 'CLOSING' WHERE session_id = ANY(%s)",
            (list(sesiones),),
        )


@pytest.mark.parametrize("request_id", [None, 7, "inexistente"])
def test_ac_06_23_sin_request_id_valido_no_hay_not_held(
    dsn: str, agentes: ServidorHttp, request_id: Any
) -> None:
    """AC-06-23, D-117: sí los `INVALID_REQUEST`."""
    ent, _, [s0] = sembrar(dsn, agentes, n=1)
    fuera_de_held(dsn, s0)
    cuerpo: dict[str, Any] = {"confirm": [s0, s0], "release": []}
    if request_id is not None:
        cuerpo["requestId"] = str(uuid4()) if request_id == "inexistente" else 7
    task = resolver_mensaje(ent, peticion(cuerpo)).task
    codigo = {None: "MISSING_FIELD", 7: "WRONG_TYPE"}.get(request_id, "UNKNOWN_REQUEST")
    assert rechazos(task) == [
        {"code": "INVALID_REQUEST", "field": "body.confirm.1"},
        {"code": codigo, "field": "body.requestId"},
    ]


@pytest.mark.parametrize("sobre", [{}, {"sender": 1}])
def test_ac_06_25_sender_fallido_sin_unknown_request_ni_not_held(
    dsn: str, agentes: ServidorHttp, sobre: dict[str, Any]
) -> None:
    """AC-06-25, D-134: la entrada, sin `requestId` ni ronda."""
    ent, request_id, [s0] = sembrar(dsn, agentes, n=1)
    fuera_de_held(dsn, s0)
    m = peticion({"requestId": request_id, "confirm": [s0, s0], "release": []})
    ParseDict({URI_EXTENSION: {"type": "RESOLVE_HOLDS", **sobre}}, m.metadata)
    task = resolver_mensaje(ent, m).task
    codigo = "MISSING_FIELD" if not sobre else "WRONG_TYPE"
    assert rechazos(task) == [
        {"code": "INVALID_REQUEST", "field": "body.confirm.1"},
        {"code": codigo, "field": "envelope.sender"},
    ]
    [entrada] = entradas(dsn)
    assert entrada[1:4] == (None, None, None)


def test_ac_06_26_invalid_request_gana_sobre_not_held(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-06-26, D-135: un solo fallo por ruta; la primera aparición repetida sí se
    comprueba."""
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    fuera_de_held(dsn, s0, s1)
    task = resolver_(ent, request_id, [s0, s0, s1], [s1]).task
    assert rechazos(task) == [
        {"code": "NOT_HELD", "field": "body.confirm.0"},
        {"code": "INVALID_REQUEST", "field": "body.confirm.1"},
        {"code": "INVALID_REQUEST", "field": "body.confirm.2"},
        {"code": "INVALID_REQUEST", "field": "body.release.0"},
    ]


# --- Duplicados (D-98) --------------------------------------------------------------------


@pytest.mark.parametrize("original", ["aceptado", "rechazado"])
def test_ac_06_17_duplicado_tras_la_comprobacion_devuelve_la_task_original(
    dsn: str, agentes: ServidorHttp, original: str
) -> None:
    """AC-06-17, flujo 6b: la entrada choca; no se escribe nada más."""
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    if original == "rechazado":
        fuera_de_held(dsn, s1)
    primera = resolver_(ent, request_id, [s0], [s1])
    antes = [fila(dsn, s) for s in (s0, s1)], entradas(dsn), contar(dsn, "tareas")

    segunda = resolver_(ent, request_id, [s0], [s1])

    assert segunda.task == task_guardada(dsn, primera.task.id)
    assert segunda.cerrar == []
    assert ([fila(dsn, s) for s in (s0, s1)], entradas(dsn), contar(dsn, "tareas")) == (
        antes
    )


def test_ac_06_18_dos_copias_a_la_vez_resuelven_una_sola_vez(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-06-18, flujo 6b: dos conexiones a la vez; las dos respuestas, la misma Task."""
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    m = peticion({"requestId": request_id, "confirm": [s0], "release": [s1]})
    validada = validar_peticion(m, {URI_EXTENSION}, COMPRADOR, ent.origenes)
    versiones = [fila(dsn, s)["version"] for s in (s0, s1)]

    async def a_la_vez() -> list[Recepcion]:
        return await asyncio.gather(
            resolver(ent, m, validada, COMPRADOR),
            resolver(ent, m, validada, COMPRADOR),
        )

    una, otra = asyncio.run(a_la_vez())
    assert una.task.id == otra.task.id
    assert una.task.status.state == TaskState.TASK_STATE_COMPLETED
    assert sorted([una.cerrar, otra.cerrar], key=len) == [[], [s0, s1]]
    assert len(entradas(dsn)) == 1
    assert [fila(dsn, s)["version"] for s in (s0, s1)] == [v + 1 for v in versiones]


# --- Varias rondas (feature/varias-sesiones) ---------------------------------------------


def test_ac_06_05_las_sesiones_fuera_de_las_listas_no_cambian(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    antes = fila(dsn, s1)
    resolver_(ent, request_id, [s0], [])
    assert fila(dsn, s1) == antes
    assert fila(dsn, s0)["estado"] == "CLOSING"


def test_ac_06_24_entrada_con_la_ultima_ronda_aunque_resuelva_la_primera(
    dsn: str, agentes: ServidorHttp
) -> None:
    """AC-06-24, D-118: la sesión mantenida es de la ronda 1; la entrada lleva la ronda 2."""
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    m = peticion(
        {"requestId": request_id, "confirm": [], "release": [s1]}, message_id="libera"
    )
    validada = validar_peticion(m, {URI_EXTENSION}, COMPRADOR, ent.origenes)
    asyncio.run(resolver(ent, m, validada, COMPRADOR))
    ronda_2 = mensaje(
        config(agentes, vendedor="otro"),
        message_id="ronda-2",
        request_id=request_id,
        items=["i1"],
    )
    assert recibir(ent, ronda_2).task.status.state == TaskState.TASK_STATE_WORKING

    task = resolver_(ent, request_id, [s0], []).task
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert fila(dsn, s0)["ronda"] == 1
    assert entradas(dsn)[-1] == (
        "RESOLVE_HOLDS",
        request_id,
        2,
        COMPRADOR,
        "r1",
        task.id,
        "ACEPTADA",
        [],
    )


# --- D-141 ---------------------------------------------------------------------------------


def test_d_141_en_mayusculas_se_aplica_y_el_artifact_va_en_minusculas(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, s1] = sembrar(dsn, agentes)
    task = resolver_(ent, request_id.upper(), [s0.upper()], [s1.upper()]).task
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert MessageToDict(task.artifacts[0].parts[0].data) == {
        "requestId": request_id,
        "confirmed": [s0],
        "released": [s1],
    }
    assert fila(dsn, s0)["estado"] == "CLOSING"


def test_d_141_la_misma_sesion_en_mayusculas_y_en_minusculas_es_invalid_request(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, _] = sembrar(dsn, agentes)
    task = resolver_(ent, request_id, [s0.upper()], [s0]).task
    assert [(x["code"], x["field"]) for x in rechazos(task)] == [
        ("INVALID_REQUEST", "body.confirm.0"),
        ("INVALID_REQUEST", "body.release.0"),
    ]


@pytest.mark.parametrize("forma", ["sin-guiones", "entre-llaves"])
def test_d_141_ninguna_otra_forma_de_la_sesion(
    dsn: str, agentes: ServidorHttp, forma: str
) -> None:
    ent, request_id, [s0, _] = sembrar(dsn, agentes)
    pedida = {"sin-guiones": s0.replace("-", ""), "entre-llaves": "{" + s0 + "}"}[forma]
    task = resolver_(ent, request_id, [pedida], []).task
    assert [(x["code"], x["field"]) for x in rechazos(task)] == [
        ("NOT_HELD", "body.confirm.0")
    ]
