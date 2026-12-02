"""Capa del orquestador de CU-05: envío de `AGREEMENT_HELD` en `HELD` (D-49, D-85, D-86, D-108).

Las sesiones se siembran en `HELD` tras un `ACCEPT` en el turno 3 y se avisan contra el agente
A2A de prueba de CU-02, que responde por parte.
"""

import asyncio
import time
from typing import Any

import psycopg
import pytest

from orquestador import acuerdo
from orquestador.acuerdo import avisar_acuerdo
from orquestador.cliente_agentes import a_json
from orquestador.peticiones import URI_EXTENSION
from orquestador.rondas import Entorno
from tests.conftest import ServidorHttp
from tests.test_cierre import (
    CAIDA,
    COLGADO,
    ERROR_A2A,
    MENSAJE,
    AgenteCierre,
    Tarea,
    cuerpo_de,
    envios,
)
from tests.test_turnos import COMPRADOR, VENDEDOR, oferta, preparar, registro, sesion

CONTEXTOS = {COMPRADOR: "ctx-c", VENDEDOR: "ctx-v"}
# Instante sembrado en +01: en el mensaje tiene que salir en UTC (D-86).
HELD_UNTIL = "2099-01-02 04:04:05.123456+01"
HELD_UNTIL_UTC = "2099-01-02T03:04:05.123456Z"
PENDIENTES = {COMPRADOR: "PENDIENTE", VENDEDOR: "PENDIENTE"}


def sembrar(
    dsn: str,
    agentes: ServidorHttp,
    pasos: dict[str, Any] | None = None,
    held_until: str = HELD_UNTIL,
    **cambios: Any,
) -> tuple[Entorno, str, AgenteCierre]:
    """Sesión en `HELD` con los dos envíos pendientes y el arrendamiento de esta instancia."""
    ent, sid, _ = preparar(dsn, agentes, {}, **cambios)
    with psycopg.connect(dsn) as c:
        c.execute(
            """
            UPDATE sesiones
            SET estado = 'HELD', subestado = NULL, turn = 3, oferta_vigente = %s::jsonb,
                oferta_acordada = %s::jsonb, held_until = %s, envios_agreement = %s::jsonb,
                context_ids = %s::jsonb
            """,
            (
                a_json(oferta("11.75")),
                a_json(oferta("11.75")),
                held_until,
                a_json(PENDIENTES),
                a_json(CONTEXTOS),
            ),
        )
    agente = AgenteCierre(dsn, pasos or {})
    agentes.rpc = agente
    return ent, sid, agente


def contar(dsn: str, tabla: str) -> int:
    [(n,)] = registro(dsn, f"SELECT count(*) FROM {tabla}")
    return n


# --- Mensaje ------------------------------------------------------------------------------


def test_ac_05_01_02_y_04_agreement_held_a_las_dos_partes(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, sid, agente = sembrar(dsn, agentes)
    message_id = sesion(dsn)["message_id"]
    asyncio.run(avisar_acuerdo(ent, sid))

    assert sorted(ll.parte for ll in agente.llamadas) == [COMPRADOR, VENDEDOR]
    ids = set()
    for ll in agente.llamadas:
        assert ll.metodo == "SendMessage"
        assert ll.cabeceras["a2a-extensions"] == URI_EXTENSION
        params = ll.peticion["params"]
        assert params["configuration"] == {"returnImmediately": True}
        m = params["message"]
        assert (m["role"], m["extensions"]) == ("ROLE_USER", [URI_EXTENSION])
        assert m["metadata"] == {
            URI_EXTENSION: {
                "sessionId": sid,
                "turn": 3,
                "type": "AGREEMENT_HELD",
                "sender": "ORCHESTRATOR",
            }
        }
        assert m["contextId"] == CONTEXTOS[ll.parte]  # AC-05-04
        ids.add(m["messageId"])
    assert len(ids) == 2 and message_id not in ids


def test_ac_05_03_cuerpo_con_la_oferta_acordada_y_held_until_en_utc(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, sid, agente = sembrar(dsn, agentes)
    asyncio.run(avisar_acuerdo(ent, sid))
    assert len(agente.llamadas) == 2
    for ll in agente.llamadas:
        assert cuerpo_de(ll) == {
            "heldOffer": oferta("11.75"),
            "heldUntil": HELD_UNTIL_UTC,
        }


# --- Respuestas ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("paso", "fila"),
    [
        pytest.param(
            Tarea("TASK_STATE_WORKING"),
            ("ENVIADO", "c-comprador-1", "TASK_STATE_WORKING", False, None),
            id="ac-05-05-task-en-curso",
        ),
        pytest.param(
            Tarea("TASK_STATE_REJECTED"),
            ("ENVIADO", "c-comprador-1", "TASK_STATE_REJECTED", False, None),
            id="ac-05-05-task-final",
        ),
        pytest.param(
            MENSAJE, ("ENVIADO", None, None, True, None), id="ac-05-05-message"
        ),
        pytest.param(
            CAIDA, ("FALLIDO", None, None, False, "AGENT_UNREACHABLE"), id="ac-05-06"
        ),
        pytest.param(
            COLGADO, ("FALLIDO", None, None, False, "TURN_TIMEOUT"), id="ac-05-07"
        ),
        pytest.param(
            ERROR_A2A, ("FALLIDO", None, None, False, "AGENT_ERROR"), id="ac-05-08"
        ),
    ],
)
def test_ac_05_05_a_08_y_10_respuesta_registrada(
    dsn: str, agentes: ServidorHttp, paso: Any, fila: tuple[Any, ...]
) -> None:
    ent, sid, agente = sembrar(
        dsn,
        agentes,
        pasos={COMPRADOR: paso},
        turnTimeoutSeconds=2,
        pollIntervalSeconds=1,
    )
    asyncio.run(avisar_acuerdo(ent, sid))

    # AC-05-05 y AC-05-09: un único `SendMessage` por parte, sin sondeo ni `CancelTask`.
    assert [ll.metodo for ll in agente.llamadas] == ["SendMessage"] * 2
    assert envios(dsn) == [
        ("AGREEMENT_HELD", COMPRADOR, 3, *fila),
        (
            "AGREEMENT_HELD",
            VENDEDOR,
            3,
            "ENVIADO",
            "c-vendedor-1",
            "TASK_STATE_WORKING",
            False,
            None,
        ),
    ]
    assert sesion(dsn)["envios_agreement"] == {COMPRADOR: fila[0], VENDEDOR: "ENVIADO"}


def test_ac_05_09_un_envio_lento_no_retrasa_el_otro(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, sid, _ = sembrar(dsn, agentes, pasos={COMPRADOR: Tarea(retraso=1.5)})
    inicio = time.monotonic()
    asyncio.run(avisar_acuerdo(ent, sid))
    assert time.monotonic() - inicio < 2.5  # los dos van a la vez
    [(lento,), (rapido,)] = registro(
        dsn, "SELECT instante FROM envios_control ORDER BY parte"
    )
    assert lento > rapido  # D-69: cada entrada, con el instante de su marca


def test_ac_05_10_marca_y_entrada_en_la_misma_transaccion(
    dsn: str, agentes: ServidorHttp
) -> None:
    """Si la entrada no se puede escribir, la marca tampoco queda."""
    ent, sid, _ = sembrar(dsn, agentes)
    with psycopg.connect(dsn) as c:
        c.execute("DROP TABLE envios_control")
    with pytest.raises(psycopg.errors.UndefinedTable):
        asyncio.run(avisar_acuerdo(ent, sid))
    assert sesion(dsn)["envios_agreement"] == PENDIENTES


# --- Estado de la sesión y arrendamiento --------------------------------------------------


@pytest.mark.parametrize(
    "pasos",
    [
        pytest.param({}, id="enviados"),
        pytest.param({COMPRADOR: CAIDA, VENDEDOR: ERROR_A2A}, id="los-dos-fallidos"),
    ],
)
def test_ac_05_11_y_12_sigue_en_held_y_libera_el_arrendamiento(
    dsn: str, agentes: ServidorHttp, pasos: dict[str, Any]
) -> None:
    ent, sid, _ = sembrar(dsn, agentes, pasos=pasos)
    antes = sesion(dsn)
    asyncio.run(avisar_acuerdo(ent, sid))
    s = sesion(dsn)
    assert s["estado"] == "HELD"
    assert (s["oferta_acordada"], s["held_until"]) == (
        antes["oferta_acordada"],
        antes["held_until"],
    )
    assert "PENDIENTE" not in s["envios_agreement"].values()
    assert (s["instancia"], s["arrendamiento_hasta"]) == (None, None)  # AC-05-12
    assert contar(dsn, "fallos") == contar(dsn, "coerciones") == 0
    assert s["resultado"] is None and s["envios_close"] is None


def test_ac_05_12_el_primer_envio_marcado_no_libera_el_arrendamiento(
    dsn: str, agentes: ServidorHttp
) -> None:
    """Con un envío aún pendiente, la sesión sigue a nombre de esta instancia (D-63)."""
    ent, sid, _ = sembrar(dsn, agentes, pasos={VENDEDOR: Tarea(retraso=1)})

    async def avisar_y_mirar() -> tuple[Any, ...]:
        tarea = asyncio.create_task(avisar_acuerdo(ent, sid))
        await asyncio.sleep(0.6)
        [fila] = registro(dsn, "SELECT instancia, envios_agreement FROM sesiones")
        await tarea
        return fila

    instancia, marcas = asyncio.run(avisar_y_mirar())
    assert marcas == {COMPRADOR: "ENVIADO", VENDEDOR: "PENDIENTE"}
    assert instancia == ent.instancia


def test_ac_05_13_renueva_el_arrendamiento_antes_de_enviar(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, sid, agente = sembrar(dsn, agentes)
    with psycopg.connect(dsn) as c:
        c.execute("UPDATE sesiones SET arrendamiento_hasta = now() - interval '1 hour'")
    asyncio.run(avisar_acuerdo(ent, sid))
    assert len(agente.llamadas) == 2
    for ll in agente.llamadas:
        hasta, ahora = ll.arrendamiento
        assert hasta > ahora


def test_ac_05_14_held_until_vencido_sigue_con_cu_07_sin_soltar_el_arrendamiento(
    dsn: str, agentes: ServidorHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2a, D-107: ningún `AGREEMENT_HELD`; CU-07 con el arrendamiento de esta instancia."""
    ent, sid, agente = sembrar(dsn, agentes, held_until="2000-01-01 00:00:00+00")
    llamadas: list[tuple[str, bool, Any]] = []

    async def aplicar(entorno: Entorno, session_id: str, propia: bool = False) -> None:
        llamadas.append((session_id, propia, sesion(dsn)["instancia"]))

    monkeypatch.setattr(acuerdo, "aplicar_caducidad", aplicar)
    asyncio.run(avisar_acuerdo(ent, sid))
    assert agente.llamadas == []
    assert envios(dsn) == []
    assert llamadas == [(sid, True, ent.instancia)]


def test_ac_05_14_de_punta_a_punta_cierra_con_hold_expired(
    dsn: str, agentes: ServidorHttp
) -> None:
    """2a sin sustituir CU-07: solo salen los dos `SESSION_CLOSE`, con `HOLD_EXPIRED`, y los
    `AGREEMENT_HELD` pendientes quedan descartados (D-95, D-107, D-122)."""
    ent, sid, agente = sembrar(dsn, agentes, held_until="2000-01-01 00:00:00+00")
    asyncio.run(avisar_acuerdo(ent, sid))
    s = sesion(dsn)
    assert s["estado"] == "CLOSED"
    assert s["resultado"]["releaseReason"] == "HOLD_EXPIRED"
    assert s["envios_agreement"] == {COMPRADOR: "DESCARTADO", VENDEDOR: "DESCARTADO"}
    assert sorted(ll.parte for ll in agente.llamadas) == sorted([COMPRADOR, VENDEDOR])
    assert {cuerpo_de(ll)["outcome"] for ll in agente.llamadas} == {"RELEASED"}
    assert {e[0] for e in envios(dsn)} == {"SESSION_CLOSE"}


@pytest.mark.parametrize(
    "cambio",
    [
        pytest.param("instancia = 'otra'", id="d-63-otra-instancia"),
        pytest.param("estado = 'CLOSING'", id="no-esta-en-held"),
        pytest.param(
            f"envios_agreement = '{a_json({COMPRADOR: 'ENVIADO', VENDEDOR: 'FALLIDO'})}'",
            id="sin-envios-pendientes",
        ),
    ],
)
def test_sin_nada_que_enviar_no_toca_la_sesion(
    dsn: str, agentes: ServidorHttp, cambio: str
) -> None:
    ent, sid, agente = sembrar(dsn, agentes)
    with psycopg.connect(dsn) as c:
        c.execute(f"UPDATE sesiones SET {cambio}")
    antes = sesion(dsn)
    asyncio.run(avisar_acuerdo(ent, sid))
    assert agente.llamadas == []
    assert sesion(dsn) == antes
