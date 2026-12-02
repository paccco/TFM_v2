"""Capa del orquestador de CU-07: caducidad del plazo de reserva (D-86, D-107, D-119 a D-122).

Las sesiones se siembran en `HELD` con sus actos aceptados (`test_resolucion.sembrar`) y se les
pone `heldUntil` en el pasado según el reloj de la base de datos (D-69). Salvo donde se
comprueba el envío, `cerrar` se sustituye por un registro de lo que ve al arrancar.
"""

import asyncio
from typing import Any

import psycopg
import pytest

from orquestador import caducidad, resolucion
from orquestador.caducidad import aplicar_caducidad
from orquestador.cliente_agentes import a_json
from orquestador.recuperacion import tomar_pendientes
from orquestador.rondas import Entorno
from tests import test_resolucion
from tests.conftest import ServidorHttp
from tests.test_cierre import AgenteCierre, cuerpo_de
from tests.test_recuperacion import pasada
from tests.test_resolucion import fila, rechazos, resolver_
from tests.test_rondas import entorno, filas
from tests.test_turnos import COMPRADOR, VENDEDOR, oferta

VENCIDO = "clock_timestamp() - interval '1 second'"
EXPIRADA = {
    "outcome": "RELEASED",
    "releaseReason": "HOLD_EXPIRED",
    "lastOffers": [
        {"partyId": COMPRADOR, "offer": oferta("10.10")},
        {"partyId": VENDEDOR, "offer": oferta("11.75")},
    ],
}
REGISTROS = (
    "actos_aceptados",
    "fallos",
    "coerciones",
    "envios_control",
    "registro_peticiones",
)


def sembrar(
    dsn: str, agentes: ServidorHttp, n: int = 1, cambios: str = ""
) -> tuple[Entorno, str, list[str]]:
    """`n` sesiones en `HELD` con el plazo vencido y el arrendamiento libre."""
    ent, request_id, sesiones = test_resolucion.sembrar(dsn, agentes, n=n)
    agentes.rpc = AgenteCierre(dsn)
    with psycopg.connect(dsn) as c:
        c.execute(
            f"UPDATE sesiones SET held_until = {VENCIDO},"
            " instancia = NULL, arrendamiento_hasta = NULL"
        )
        if cambios:
            c.execute(f"UPDATE sesiones SET {cambios}")
    return ent, request_id, sesiones


@pytest.fixture
def cierres(dsn: str, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Sustituye CU-02: guarda, por cada arranque, la sesión y lo que ve en la base de datos."""
    vistos: list[tuple[Any, ...]] = []

    async def cerrar(entorno: Entorno, session_id: str) -> None:
        [visto] = filas(
            dsn,
            "SELECT estado, instancia, arrendamiento_hasta > clock_timestamp()"
            f" FROM sesiones WHERE session_id = '{session_id}'",
        )
        vistos.append((entorno.instancia, session_id, *visto))

    monkeypatch.setattr(caducidad, "cerrar", cerrar)
    return vistos


def contar_registros(dsn: str) -> list[int]:
    return [filas(dsn, f"SELECT count(*) FROM {t}")[0][0] for t in REGISTROS]


# --- La búsqueda (D-119) -----------------------------------------------------------------


@pytest.mark.parametrize("pendientes", [True, False], ids=["con-envios", "sin-envios"])
def test_ac_07_01_la_busqueda_devuelve_la_held_vencida_sin_tomarla(
    dsn: str, agentes: ServidorHttp, pendientes: bool
) -> None:
    """AC-07-01, D-121: en la misma consulta, pero sin tomar el arrendamiento ni subir versión."""
    envios = {COMPRADOR: "PENDIENTE" if pendientes else "ENVIADO", VENDEDOR: "ENVIADO"}
    _, _, [sid] = sembrar(
        dsn, agentes, cambios=f"envios_agreement = '{a_json(envios)}'"
    )
    antes = fila(dsn, sid)

    tomadas = asyncio.run(tomar_pendientes(entorno(dsn, agentes, "instancia-b")))

    assert tomadas == [(sid, "HELD", False)]
    assert fila(dsn, sid) == antes


# --- La transición (D-121) ---------------------------------------------------------------


def test_ac_07_03_04_y_06_pasa_a_closing_con_hold_expired(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]]
) -> None:
    ent, _, [sid] = sembrar(
        dsn,
        agentes,
        cambios=f"envios_agreement = '{a_json({COMPRADOR: 'ENVIADO', VENDEDOR: 'PENDIENTE'})}'",
    )
    version = fila(dsn, sid)["version"]
    registros = contar_registros(dsn)

    asyncio.run(aplicar_caducidad(ent, sid))

    f = fila(dsn, sid)
    assert f["estado"] == "CLOSING"
    assert f["resultado"] == EXPIRADA  # AC-07-03, D-82
    # AC-07-04, D-95: los pendientes, descartados; los ya enviados se quedan.
    assert f["envios_agreement"] == {COMPRADOR: "ENVIADO", VENDEDOR: "DESCARTADO"}
    assert f["envios_close"] == {COMPRADOR: "PENDIENTE", VENDEDOR: "PENDIENTE"}
    assert f["version"] == version + 1
    assert contar_registros(dsn) == registros  # AC-07-06


def test_ac_07_11_arranca_el_cierre_con_el_arrendamiento_de_esta_instancia(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]]
) -> None:
    """AC-07-11, D-65, D-122: la transición toma el arrendamiento y no lo suelta."""
    ent, _, [sid] = sembrar(dsn, agentes)
    asyncio.run(aplicar_caducidad(ent, sid))
    assert cierres == [(ent.instancia, sid, "CLOSING", ent.instancia, True)]


def test_ac_07_03_sin_ofertas_no_hay_last_offers(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]]
) -> None:
    ent, _, [sid] = sembrar(dsn, agentes)
    with psycopg.connect(dsn) as c:
        c.execute("UPDATE actos_aceptados SET oferta = NULL")
    asyncio.run(aplicar_caducidad(ent, sid))
    assert fila(dsn, sid)["resultado"] == {
        "outcome": "RELEASED",
        "releaseReason": "HOLD_EXPIRED",
    }


@pytest.mark.parametrize(
    "cambio",
    [
        pytest.param(
            "held_until = clock_timestamp() + interval '1 hour'", id="sin-vencer"
        ),
        pytest.param("estado = 'CLOSING'", id="fuera-de-held"),
        pytest.param(
            "instancia = 'otra', arrendamiento_hasta = clock_timestamp() + interval '1 hour'",
            id="arrendamiento-vigente-de-otra",
        ),
    ],
)
def test_ac_07_05_si_falla_una_condicion_no_escribe_nada(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]], cambio: str
) -> None:
    ent, _, [sid] = sembrar(dsn, agentes)
    with psycopg.connect(dsn) as c:
        c.execute(f"UPDATE sesiones SET {cambio}")
    antes = fila(dsn, sid)
    asyncio.run(aplicar_caducidad(ent, sid))
    assert fila(dsn, sid) == antes
    assert cierres == []


def test_ac_07_05_version_cambiada_entre_la_lectura_y_la_escritura(
    dsn: str,
    agentes: ServidorHttp,
    cierres: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-121: otra transacción escribe tras la lectura del paso 2; la escritura se rechaza."""
    ent, _, [sid] = sembrar(dsn, agentes)
    leer = caducidad.ultimas_ofertas

    async def y_escribir(c: Any, session_id: str) -> Any:
        with psycopg.connect(dsn) as otra:
            otra.execute("UPDATE sesiones SET version = version + 1")
        return await leer(c, session_id)

    monkeypatch.setattr(caducidad, "ultimas_ofertas", y_escribir)
    asyncio.run(aplicar_caducidad(ent, sid))
    assert fila(dsn, sid)["estado"] == "HELD"
    assert cierres == []


def test_ac_07_07_resolve_holds_antes_de_vencer_conserva_su_resultado(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]]
) -> None:
    ent, request_id, [sid] = test_resolucion.sembrar(dsn, agentes, n=1)
    resolver_(ent, request_id, [sid], [])
    with psycopg.connect(dsn) as c:
        c.execute(f"UPDATE sesiones SET held_until = {VENCIDO}")
    antes = fila(dsn, sid)

    asyncio.run(aplicar_caducidad(entorno(dsn, agentes, "instancia-b"), sid))

    assert fila(dsn, sid) == antes
    assert antes["resultado"]["outcome"] == "AGREEMENT"
    assert cierres == []


def test_ac_07_08_dos_instancias_a_la_vez_solo_una_hace_la_transicion(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]]
) -> None:
    _, _, [sid] = sembrar(dsn, agentes)
    version = fila(dsn, sid)["version"]

    async def a_la_vez() -> None:
        await asyncio.gather(
            *[
                aplicar_caducidad(entorno(dsn, agentes, f"instancia-{n}"), sid)
                for n in "bc"
            ]
        )

    asyncio.run(a_la_vez())
    [(instancia, _, _, dueña, _)] = cierres
    assert dueña == instancia
    assert fila(dsn, sid)["version"] == version + 1


def test_ac_07_10_desde_cu_05_usa_el_arrendamiento_propio(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]]
) -> None:
    """Flujo 1a, D-107: con el arrendamiento de esta instancia se aplica; sin `propia`, no."""
    ent, _, [sid] = sembrar(
        dsn,
        agentes,
        cambios="instancia = 'instancia-a',"
        " arrendamiento_hasta = clock_timestamp() + interval '1 hour'",
    )
    asyncio.run(aplicar_caducidad(ent, sid))
    assert fila(dsn, sid)["estado"] == "HELD"

    asyncio.run(aplicar_caducidad(ent, sid, propia=True))
    assert fila(dsn, sid)["resultado"] == EXPIRADA
    assert cierres == [(ent.instancia, sid, "CLOSING", ent.instancia, True)]


# --- Por la búsqueda, de punta a punta ---------------------------------------------------


def test_ac_07_03_y_11_la_pasada_cierra_con_session_close_hold_expired(
    dsn: str, agentes: ServidorHttp
) -> None:
    _, _, [sid] = sembrar(dsn, agentes)
    agente = agentes.rpc
    pasada(entorno(dsn, agentes, "instancia-b"))
    f = fila(dsn, sid)
    assert f["estado"] == "CLOSED"
    assert f["resultado"] == EXPIRADA
    assert sorted(ll.parte for ll in agente.llamadas) == sorted([COMPRADOR, VENDEDOR])
    for ll in agente.llamadas:
        assert cuerpo_de(ll)["outcome"] == "RELEASED"
        assert cuerpo_de(ll)["releaseReason"] == "HOLD_EXPIRED"


def test_ac_07_09_arrendamiento_vigente_de_otra_se_procesa_cuando_caduca(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]]
) -> None:
    _, _, [sid] = sembrar(
        dsn,
        agentes,
        cambios="instancia = 'instancia-a',"
        " arrendamiento_hasta = clock_timestamp() + interval '1 hour'",
    )
    b = entorno(dsn, agentes, "instancia-b")
    pasada(b)
    assert fila(dsn, sid)["estado"] == "HELD"
    assert cierres == []

    with psycopg.connect(dsn) as c:
        c.execute("UPDATE sesiones SET arrendamiento_hasta = clock_timestamp()")
    pasada(b)
    assert fila(dsn, sid)["estado"] == "CLOSING"
    assert [v[0] for v in cierres] == ["instancia-b"]


def test_ac_07_12_caida_tras_confirmar_otra_instancia_cierra_las_pendientes(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]], monkeypatch: Any
) -> None:
    """La instancia A confirma y cae antes de enviar (su `cerrar` no hace nada); B la retoma
    en `CLOSING` cuando el arrendamiento caduca y envía solo a las partes pendientes."""
    ent, _, [sid] = sembrar(dsn, agentes)
    asyncio.run(aplicar_caducidad(ent, sid))
    monkeypatch.undo()  # B usa el `cerrar` de verdad
    agente = agentes.rpc
    with psycopg.connect(dsn) as c:
        c.execute(
            "UPDATE sesiones SET arrendamiento_hasta = clock_timestamp(),"
            " envios_close = %s::jsonb",
            (a_json({COMPRADOR: "ENVIADO", VENDEDOR: "PENDIENTE"}),),
        )
    pasada(entorno(dsn, agentes, "instancia-b"))
    assert [ll.parte for ll in agente.llamadas] == [VENDEDOR]
    f = fila(dsn, sid)
    assert (f["estado"], f["resultado"]) == ("CLOSED", EXPIRADA)


def test_ac_07_13_caida_antes_de_confirmar_deja_held_y_la_pasada_la_procesa(
    dsn: str, agentes: ServidorHttp, cierres: list[tuple[Any, ...]]
) -> None:
    """El fallo se fuerza con un trigger en la escritura de la transición."""
    _, _, [sid] = sembrar(dsn, agentes)
    antes = fila(dsn, sid)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(
            """
            CREATE FUNCTION fallar() RETURNS trigger LANGUAGE plpgsql AS
            $$ BEGIN RAISE EXCEPTION 'fallo forzado'; END $$;
            CREATE TRIGGER forzar BEFORE UPDATE ON sesiones
            FOR EACH ROW WHEN (NEW.estado = 'CLOSING') EXECUTE FUNCTION fallar();
            """
        )
    b = entorno(dsn, agentes, "instancia-b")
    pasada(b)
    assert fila(dsn, sid) == antes
    assert cierres == []

    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("DROP TRIGGER forzar ON sesiones")
    pasada(b)
    assert fila(dsn, sid)["resultado"] == EXPIRADA


def test_ac_07_14_el_fallo_de_una_sesion_no_para_las_demas(
    dsn: str,
    agentes: ServidorHttp,
    cierres: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, [s0, s1] = sembrar(dsn, agentes, n=2)
    leer = caducidad.ultimas_ofertas

    async def falla_en_s0(c: Any, session_id: str) -> Any:
        if session_id == s0:
            raise RuntimeError("fallo forzado")
        return await leer(c, session_id)

    monkeypatch.setattr(caducidad, "ultimas_ofertas", falla_en_s0)
    pasada(entorno(dsn, agentes, "instancia-b"))
    assert fila(dsn, s0)["estado"] == "HELD"
    assert fila(dsn, s1)["resultado"] == EXPIRADA


# --- Cruce con CU-06 ---------------------------------------------------------------------


def test_ac_06_19_la_caducidad_se_adelanta_y_resolve_holds_da_not_held(
    dsn: str,
    agentes: ServidorHttp,
    cierres: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Flujo 6a: la caducidad se confirma entre la lectura y la escritura de `RESOLVE_HOLDS`;
    la escritura por versión falla, se relee y la sesión ya no está en `HELD`."""
    ent, request_id, [sid] = test_resolucion.sembrar(dsn, agentes, n=1)
    with psycopg.connect(dsn) as c:  # D-108: los envíos ya terminaron
        c.execute("UPDATE sesiones SET instancia = NULL, arrendamiento_hasta = NULL")
    leer = resolucion._sesiones_en_held
    primera = True

    async def y_caducar(c: Any, rid: str, validada: Any) -> Any:
        nonlocal primera
        leidas = await leer(c, rid, validada)
        if primera:
            primera = False
            with psycopg.connect(dsn) as otra:
                otra.execute(f"UPDATE sesiones SET held_until = {VENCIDO}")
            await aplicar_caducidad(entorno(dsn, agentes, "instancia-b"), sid)
        return leidas

    monkeypatch.setattr(resolucion, "_sesiones_en_held", y_caducar)
    task = resolver_(ent, request_id, [sid], []).task

    assert rechazos(task) == [{"code": "NOT_HELD", "field": "body.confirm.0"}]
    assert fila(dsn, sid)["resultado"] == EXPIRADA
