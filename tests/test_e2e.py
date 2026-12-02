"""Capa 7: extremo a extremo con procesos A2A reales (`roadmap.md`, `feature/e2e-estrategias-fijas`).

El orquestador, el vendedor y el comprador (coordinador y negociador, D-80, D-87) se lanzan
como procesos, como en un despliegue. No hay ningún criterio nuevo: se recorren de una vez
AC-04-09, AC-01-03, AC-03-04, AC-03-06, AC-05-11, AC-06-01 y AC-02-10.
"""

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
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


@pytest.fixture
def despliegue(dsn: str, tmp_path: Path) -> Iterator[None]:
    """Orquestador y vendedor primero; el comprador, al arrancar, envía `OPEN_ROUND`."""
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

    try:
        lanzar("orquestador", "orquestador", orq)
        lanzar("vendedor", "agentes.vendedor", ven)
        lanzar("comprador", "agentes.comprador", com)
        yield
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


def test_negociacion_de_punta_a_punta(dsn: str, despliegue: None) -> None:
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
