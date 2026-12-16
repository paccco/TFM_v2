"""Capa 7: extremo a extremo con procesos A2A reales (`roadmap.md`, `feature/e2e-estrategias-fijas`
y `feature/fin-sin-acuerdo`).

El orquestador, el vendedor y el comprador (coordinador y negociador, D-80, D-87) se lanzan
como procesos, como en un despliegue. No hay ningún criterio nuevo: el acuerdo recorre de una
vez AC-04-09, AC-01-03, AC-03-04, AC-03-06, AC-05-11, AC-06-01 y AC-02-10; los finales sin
acuerdo, AC-01-16, AC-03-07 y AC-03-05.
"""

import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from tests.test_turnos import registro, sesion

COMPRADOR = "comprador-1"
VENDEDOR = "vendedor-1"
TOKEN = "token-e2e"
# Estrategias fijas de `agentes`: el comprador abre a 10 €/kg y el vendedor contraoferta a 12.5.
OFERTA_ACORDADA = {
    "productId": "p1",
    "unit": "kg",
    "currency": "EUR",
    "quantity": 10,
    "unitPrice": Decimal("12.5"),
    "deliveryDays": 30,
    "paymentDays": 60,
}
OFERTA_APERTURA = {**OFERTA_ACORDADA, "unitPrice": Decimal(10)}


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _esperar_tarjeta(url: str, proceso: subprocess.Popen[bytes], nombre: str) -> None:
    for _ in range(100):
        assert proceso.poll() is None, f"{nombre} terminó al arrancar"
        try:
            if httpx.get(f"{url}/.well-known/agent-card.json").status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    pytest.fail(f"{nombre} no sirve su AgentCard")


Desplegar = Callable[[dict[str, str]], None]


@pytest.fixture
def desplegar(dsn: str, tmp_path: Path) -> Iterator[Desplegar]:
    """Orquestador y vendedor primero; el comprador, al arrancar, envía `OPEN_ROUND`.
    Las variables extra cambian la estrategia fija de los agentes."""
    p_orq, p_ven, p_com = _puerto_libre(), _puerto_libre(), _puerto_libre()
    orq, ven, com = (f"http://127.0.0.1:{p}" for p in (p_orq, p_ven, p_com))
    entorno = {
        **os.environ,
        "DATABASE_URL": dsn,
        "ORQUESTADOR_URL": orq,
        "ORQUESTADOR_PUERTO": str(p_orq),
        "ORQUESTADOR_TOKENS": f"{COMPRADOR}={TOKEN}",
        "ORQUESTADOR_ORIGENES_AGENTES": f"{ven},{com}",
        "VENDEDOR_ID": VENDEDOR,
        "VENDEDOR_URL": ven,
        "VENDEDOR_PUERTO": str(p_ven),
        "COMPRADOR_ID": COMPRADOR,
        "COMPRADOR_URL": com,
        "COMPRADOR_PUERTO": str(p_com),
        "COMPRADOR_TOKEN": TOKEN,
        "COMPRADOR_VENDEDOR_ID": VENDEDOR,
        "COMPRADOR_VENDEDOR_TARJETA": f"{ven}/.well-known/agent-card.json",
    }
    procesos: list[tuple[str, subprocess.Popen[bytes]]] = []

    def lanzar(nombre: str, modulo: str, url: str) -> None:
        salida = (tmp_path / f"{nombre}.log").open("wb")
        proceso = subprocess.Popen(
            [sys.executable, "-m", modulo],
            env=entorno,
            stdout=salida,
            stderr=subprocess.STDOUT,
        )
        procesos.append((nombre, proceso))
        _esperar_tarjeta(url, proceso, nombre)

    def arrancar(extra: dict[str, str]) -> None:
        entorno.update(extra)
        lanzar("orquestador", "orquestador", orq)
        lanzar("vendedor", "agentes.vendedor", ven)
        lanzar("comprador", "agentes.comprador", com)

    try:
        yield arrancar
    finally:
        for _, proceso in procesos:
            proceso.terminate()
            proceso.wait(timeout=10)
        for nombre, _ in procesos:
            print(f"--- {nombre} ---\n{(tmp_path / f'{nombre}.log').read_text()}")


def _esperar_cierre(dsn: str) -> dict[str, Any]:
    for _ in range(300):
        with psycopg.connect(dsn) as c:
            fila = c.execute("SELECT estado FROM sesiones").fetchone()
        if fila is not None and fila[0] == "CLOSED":
            return sesion(dsn)
        time.sleep(0.1)
    pytest.fail("la sesión no llegó a CLOSED")


def test_negociacion_de_punta_a_punta(dsn: str, desplegar: Desplegar) -> None:
    desplegar({})
    s = _esperar_cierre(dsn)

    # AC-06-01 y AC-02-10: confirmada por el coordinador y cerrada con el resultado intacto.
    assert s["resultado"] == {"outcome": "AGREEMENT", "agreedOffer": OFERTA_ACORDADA}

    # AC-01-03, AC-03-04 y AC-03-06: PROPOSE → COUNTEROFFER → ACCEPT, cada uno en su turno.
    actos = registro(
        dsn, "SELECT turn, emisor, tipo FROM actos_aceptados ORDER BY turn"
    )
    assert actos == [
        (1, COMPRADOR, "PROPOSE"),
        (2, VENDEDOR, "COUNTEROFFER"),
        (3, COMPRADOR, "ACCEPT"),
    ]

    # AC-04-09: `OPEN_ROUND` completado con la sesión empezada; después, `RESOLVE_HOLDS` aceptado.
    peticiones = registro(
        dsn,
        "SELECT tipo, resultado, codigos, instante FROM registro_peticiones ORDER BY id",
    )
    assert [p[:3] for p in peticiones] == [
        ("OPEN_ROUND", "ACEPTADA", []),
        ("RESOLVE_HOLDS", "ACEPTADA", []),
    ]
    [(datos,)] = registro(
        dsn,
        "SELECT datos FROM tareas t JOIN registro_peticiones r USING (task_id)"
        " WHERE r.tipo = 'OPEN_ROUND'",
    )
    assert datos["status"]["state"] == "TASK_STATE_COMPLETED"
    [resultado] = [p["data"] for a in datos["artifacts"] for p in a["parts"]]
    assert resultado["round"] == 1
    assert [x["started"] for x in resultado["sessions"]] == [True]

    # AC-05-11: los dos `AGREEMENT_HELD` salen con la sesión en `HELD`, antes de resolverla;
    # después, los dos `SESSION_CLOSE`.
    envios = registro(
        dsn, "SELECT tipo, parte, resultado, instante FROM envios_control ORDER BY id"
    )
    avisos = [e for e in envios if e[0] == "AGREEMENT_HELD"]
    cierres = [e for e in envios if e[0] == "SESSION_CLOSE"]
    assert sorted((e[1], e[2]) for e in avisos) == [
        (COMPRADOR, "ENVIADO"),
        (VENDEDOR, "ENVIADO"),
    ]
    assert sorted((e[1], e[2]) for e in cierres) == [
        (COMPRADOR, "ENVIADO"),
        (VENDEDOR, "ENVIADO"),
    ]
    assert max(e[3] for e in avisos) < peticiones[1][3]

    # Sin fallos ni coerciones en todo el recorrido.
    assert registro(dsn, "SELECT * FROM fallos") == []
    assert registro(dsn, "SELECT * FROM coerciones") == []


def _comprobar_fin_sin_acuerdo(dsn: str) -> None:
    """Sin acuerdo no hay `AGREEMENT_HELD` ni `RESOLVE_HOLDS`: solo los dos `SESSION_CLOSE`."""
    envios = registro(dsn, "SELECT tipo, parte, resultado FROM envios_control")
    assert sorted(envios) == [
        ("SESSION_CLOSE", COMPRADOR, "ENVIADO"),
        ("SESSION_CLOSE", VENDEDOR, "ENVIADO"),
    ]
    assert registro(dsn, "SELECT tipo FROM registro_peticiones") == [("OPEN_ROUND",)]
    assert registro(dsn, "SELECT * FROM fallos") == []
    assert registro(dsn, "SELECT * FROM coerciones") == []


def test_retirada_en_el_turno_1(dsn: str, desplegar: Desplegar) -> None:
    """AC-01-16: `WITHDRAW` del comprador al abrir; nadie ha ofertado, no hay `lastOffers`."""
    desplegar({"COMPRADOR_RETIRADA_TURNO": "1"})
    s = _esperar_cierre(dsn)

    # El `reason` se guarda con el resultado, pero `SESSION_CLOSE` no lo lleva (AC-02-03).
    assert s["resultado"] == {
        "outcome": "WITHDRAWN",
        "withdrawnBy": COMPRADOR,
        "reason": "retirada fija",
    }
    assert registro(
        dsn, "SELECT turn, emisor, tipo, oferta, reason FROM actos_aceptados"
    ) == [(1, COMPRADOR, "WITHDRAW", None, "retirada fija")]
    _comprobar_fin_sin_acuerdo(dsn)


def test_retirada_en_el_turno_2(dsn: str, desplegar: Desplegar) -> None:
    """AC-03-07: `WITHDRAW` del vendedor con `withdrawnBy` y el `PROPOSE` en `lastOffers`."""
    desplegar({"VENDEDOR_RETIRADA_TURNO": "2"})
    s = _esperar_cierre(dsn)

    assert s["resultado"] == {
        "outcome": "WITHDRAWN",
        "withdrawnBy": VENDEDOR,
        "reason": "retirada fija",
        "lastOffers": [{"partyId": COMPRADOR, "offer": OFERTA_APERTURA}],
    }
    assert registro(
        dsn,
        "SELECT turn, emisor, tipo, reason FROM actos_aceptados ORDER BY turn",
    ) == [
        (1, COMPRADOR, "PROPOSE", None),
        (2, VENDEDOR, "WITHDRAW", "retirada fija"),
    ]
    _comprobar_fin_sin_acuerdo(dsn)


def test_contraoferta_en_el_ultimo_turno(dsn: str, desplegar: Desplegar) -> None:
    """AC-03-05: con `maxTurns = 2`, el `COUNTEROFFER` del turno 2 se acepta y cierra con
    `NO_AGREEMENT`; `lastOffers` lo incluye."""
    desplegar({"COMPRADOR_MAX_TURNOS": "2"})
    s = _esperar_cierre(dsn)

    assert s["resultado"]["outcome"] == "NO_AGREEMENT"
    assert sorted(s["resultado"]["lastOffers"], key=lambda o: o["partyId"]) == [
        {"partyId": COMPRADOR, "offer": OFERTA_APERTURA},
        {"partyId": VENDEDOR, "offer": OFERTA_ACORDADA},
    ]
    assert registro(
        dsn, "SELECT turn, emisor, tipo FROM actos_aceptados ORDER BY turn"
    ) == [(1, COMPRADOR, "PROPOSE"), (2, VENDEDOR, "COUNTEROFFER")]
    _comprobar_fin_sin_acuerdo(dsn)


def test_tolerante_corrige_la_contraoferta_del_vendedor(
    dsn: str, desplegar: Desplegar
) -> None:
    """AC-01-06, AC-01-08 y AC-03-15 de punta a punta: en `TOLERANT`, el `COUNTEROFFER` del
    vendedor llega con `type = "counteroffer"` y `unitPrice = "12,50 €"`. Se corrige, se
    registra cada coerción y la negociación termina con acuerdo, sin fallos."""
    desplegar({"COMPRADOR_MODO": "TOLERANT", "VENDEDOR_FORMATO_LIBRE": "1"})
    s = _esperar_cierre(dsn)

    assert s["resultado"] == {"outcome": "AGREEMENT", "agreedOffer": OFERTA_ACORDADA}
    assert registro(dsn, "SELECT turn, tipo FROM actos_aceptados ORDER BY turn") == [
        (1, "PROPOSE"),
        (2, "COUNTEROFFER"),
        (3, "ACCEPT"),
    ]
    assert registro(
        dsn,
        "SELECT turn, code, field, original, corregido, decision FROM coerciones"
        " ORDER BY id",
    ) == [
        (2, "INVALID_FORMAT", "envelope.type", "counteroffer", "COUNTEROFFER", "R-03"),
        (
            2,
            "INVALID_FORMAT",
            "body.offer.unitPrice",
            "12,50 €",
            Decimal("12.50"),
            "R-10",
        ),
    ]
    assert registro(dsn, "SELECT * FROM fallos") == []


def test_caducidad_del_plazo_sin_confirmar(dsn: str, desplegar: Desplegar) -> None:
    """CU-07: con `holdTimeoutSeconds = 1` y sin `RESOLVE_HOLDS`, la búsqueda libera la sesión
    por plazo (D-86, D-121) y la cierra con `HOLD_EXPIRED` a las dos partes (D-122)."""
    desplegar({"COMPRADOR_PLAZO": "1"})
    s = _esperar_cierre(dsn)

    assert s["resultado"]["outcome"] == "RELEASED"
    assert s["resultado"]["releaseReason"] == "HOLD_EXPIRED"
    assert sorted(s["resultado"]["lastOffers"], key=lambda o: o["partyId"]) == [
        {"partyId": COMPRADOR, "offer": OFERTA_APERTURA},
        {"partyId": VENDEDOR, "offer": OFERTA_ACORDADA},
    ]
    envios = registro(dsn, "SELECT tipo, parte, resultado FROM envios_control")
    assert sorted(envios) == [
        ("AGREEMENT_HELD", COMPRADOR, "ENVIADO"),
        ("AGREEMENT_HELD", VENDEDOR, "ENVIADO"),
        ("SESSION_CLOSE", COMPRADOR, "ENVIADO"),
        ("SESSION_CLOSE", VENDEDOR, "ENVIADO"),
    ]
    # AC-07-06: ni `RESOLVE_HOLDS` ni ninguna entrada de la caducidad.
    assert registro(dsn, "SELECT tipo FROM registro_peticiones") == [("OPEN_ROUND",)]


def test_dos_partidas_y_segunda_ronda_con_una_mantenida(
    dsn: str, desplegar: Desplegar
) -> None:
    """`feature/varias-sesiones` (CU-04, CU-06, D-79): ronda 1 con dos partidas en paralelo;
    la 2 termina sin acuerdo (`maxTurns = 2`) y la 1 queda en `HELD`. La ronda 2 renegocia
    solo la 2 con la 1 mantenida, y un `RESOLVE_HOLDS` confirma las dos."""
    desplegar({"COMPRADOR_PARTIDAS": "2"})
    for _ in range(600):
        estados = registro(dsn, "SELECT estado FROM sesiones")
        if len(estados) == 3 and all(e == ("CLOSED",) for e in estados):
            break
        time.sleep(0.1)
    else:
        pytest.fail(f"las sesiones no llegaron a CLOSED: {estados}")

    sesiones = registro(
        dsn,
        "SELECT ronda, item_id, session_id::text, resultado->>'outcome' FROM sesiones"
        " ORDER BY ronda, item_id",
    )
    assert [s[:2] + s[3:] for s in sesiones] == [
        (1, "partida-1", "AGREEMENT"),
        (1, "partida-2", "NO_AGREEMENT"),
        (2, "partida-2", "AGREEMENT"),
    ]
    [(rondas,)] = registro(dsn, "SELECT rondas FROM peticiones")
    assert [r["numero"] for r in rondas] == [1, 2]
    assert rondas[1]["mantenidas"] == [
        {"itemId": "partida-1", "sessionId": sesiones[0][2]}
    ]

    # Dos rondas aceptadas y un único RESOLVE_HOLDS, de la ronda 2, con las dos partidas.
    peticiones = registro(
        dsn,
        "SELECT tipo, ronda, resultado, codigos FROM registro_peticiones ORDER BY id",
    )
    assert peticiones == [
        ("OPEN_ROUND", 1, "ACEPTADA", []),
        ("OPEN_ROUND", 2, "ACEPTADA", []),
        ("RESOLVE_HOLDS", 2, "ACEPTADA", []),
    ]
    assert registro(dsn, "SELECT * FROM fallos") == []
