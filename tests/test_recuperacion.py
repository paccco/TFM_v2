"""Recuperación tras una caída: búsqueda de sesiones con trabajo pendiente (D-63, D-119, D-120).

La instancia A trabaja con el `Entorno` de `instancia-a` y se corta en un punto de espera
(se cancela su tarea); la B la retoma con una pasada de la búsqueda. Para no esperar a que el
arrendamiento caduque solo, `caducar` lo deja vencido según el reloj de la base de datos.
"""

import asyncio
import json
import threading
import time
from typing import Any

import psycopg
import pytest
from a2a.types.a2a_pb2 import TaskState
from starlette.requests import Request
from starlette.responses import Response

from orquestador import servidor, turnos
from orquestador.acuerdo import avisar_acuerdo
from orquestador.cierre import DESCARTADO, ENVIADO, FALLIDO
from orquestador.cliente_agentes import a_json
from orquestador.recuperacion import PERIODO_BUSQUEDA, tomar_pendientes
from orquestador.rondas import Entorno, comprobar_sesion
from orquestador.servidor import Manejador, crear_app
from orquestador.turnos import negociar
from tests import test_acuerdo, test_cierre, test_resolucion
from tests.conftest import ServidorHttp
from tests.test_rondas import (
    COMPRADOR,
    VENDEDOR,
    config,
    entorno,
    filas,
    mensaje,
    recibir,
    task_guardada,
)
from tests.test_turnos import (
    COLGADO,
    TRABAJANDO,
    Agente,
    Llamada,
    Tarea,
    acto,
    oferta_json,
    preparar,
)


def caducar(dsn: str, donde: str = "true") -> None:
    """La instancia A ha caído: su arrendamiento ya ha vencido (D-63)."""
    with psycopg.connect(dsn) as c:
        c.execute(
            f"UPDATE sesiones SET arrendamiento_hasta = clock_timestamp() WHERE {donde}"
        )


def pasada(ent: Entorno) -> None:
    """Una pasada de la búsqueda en la instancia de `ent`, esperando a todo lo que lanza."""

    async def completa() -> None:
        manejador = Manejador(ent)
        await manejador.pasada()
        # Las tareas lanzan otras (comprobar → negociar): se espera hasta que no quede ninguna.
        while manejador._en_curso:
            await asyncio.gather(*manejador._en_curso)

    asyncio.run(completa())


def cortar(ent: Entorno, session_id: str, segundos: float) -> None:
    """La instancia A negocia y cae a los `segundos`: se cancela su tarea."""

    async def hasta_caer() -> None:
        try:
            async with asyncio.timeout(segundos):
                await negociar(ent, session_id)
        except TimeoutError:
            return
        raise AssertionError("la instancia A terminó antes de caer")

    asyncio.run(hasta_caer())


def sesion(dsn: str, campos: str) -> tuple[Any, ...]:
    [fila] = filas(dsn, f"SELECT {campos} FROM sesiones")
    return fila


# --- La búsqueda (D-119) -----------------------------------------------------------------

PENDIENTE_HELD = a_json({COMPRADOR: "PENDIENTE", VENDEDOR: "ENVIADO"})
HECHO_HELD = a_json({COMPRADOR: "ENVIADO", VENDEDOR: "FALLIDO"})
FUTURO = "clock_timestamp() + interval '1 hour'"
PASADO = "clock_timestamp() - interval '1 second'"


def held(hasta: str, envios: str) -> str:
    return f"estado = 'HELD', subestado = NULL, held_until = {hasta}, envios_agreement = '{envios}'"


CASOS = {
    "created": ("estado = 'CREATED', subestado = NULL", True),
    "negotiating": ("estado = 'NEGOTIATING'", True),
    "closing": ("estado = 'CLOSING', subestado = NULL", True),
    "held-con-pendientes": (
        held(FUTURO, PENDIENTE_HELD),
        True,
    ),
    "held-sin-pendientes": (
        held(FUTURO, HECHO_HELD),
        False,
    ),
    # CU-07: la búsqueda la devuelve, pero no la toma (`test_caducidad`, AC-07-01).
    "held-vencido": (
        held(PASADO, PENDIENTE_HELD),
        None,
    ),
    "closed": ("estado = 'CLOSED', subestado = NULL", False),
    "not-started": ("estado = 'NOT_STARTED', subestado = NULL", False),
}


@pytest.mark.parametrize("cambio, tomada", CASOS.values(), ids=CASOS.keys())
@pytest.mark.parametrize("arrendamiento", ["caducado", "libre"])
def test_d_119_toma_las_sesiones_con_trabajo_pendiente_sin_arrendamiento_vigente(
    dsn: str,
    agentes: ServidorHttp,
    cambio: str,
    tomada: bool | None,
    arrendamiento: str,
) -> None:
    _, sid, _ = preparar(dsn, agentes, {})
    libre = (
        "instancia = NULL, arrendamiento_hasta = NULL"
        if arrendamiento == "libre"
        else "arrendamiento_hasta = clock_timestamp()"
    )
    with psycopg.connect(dsn) as c:
        c.execute(f"UPDATE sesiones SET {cambio}, {libre}")
        [(version,)] = c.execute("SELECT version FROM sesiones").fetchall()
    estado = sesion(dsn, "estado")[0]

    tomadas = asyncio.run(tomar_pendientes(entorno(dsn, agentes, "instancia-b")))

    if tomada:
        assert tomadas == [(sid, estado, True)]
        # D-63, D-65: la toma es una escritura por versión que renueva el arrendamiento.
        assert sesion(
            dsn, "instancia, version, arrendamiento_hasta > clock_timestamp()"
        ) == (
            "instancia-b",
            version + 1,
            True,
        )
    else:
        assert tomadas == ([] if tomada is False else [(sid, estado, False)])
        assert sesion(dsn, "version") == (version,)


def test_d_119_no_toma_una_sesion_con_arrendamiento_vigente(
    dsn: str, agentes: ServidorHttp
) -> None:
    preparar(dsn, agentes, {})
    assert asyncio.run(tomar_pendientes(entorno(dsn, agentes, "instancia-b"))) == []
    assert sesion(dsn, "instancia") == ("instancia-a",)


def test_d_119_toma_una_sesion_propia_con_arrendamiento_caducado(
    dsn: str, agentes: ServidorHttp
) -> None:
    """La instancia A rearranca con el mismo nombre: su sesión caducada también es pendiente."""
    _, sid, _ = preparar(dsn, agentes, {})
    caducar(dsn)
    tomadas = asyncio.run(tomar_pendientes(entorno(dsn, agentes, "instancia-a")))
    assert tomadas == [(sid, "NEGOTIATING", True)]
    assert sesion(dsn, "arrendamiento_hasta > clock_timestamp()") == (True,)


def test_d_63_dos_instancias_a_la_vez_toman_cada_sesion_una_sola_vez(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent = entorno(dsn, agentes)
    recibir(ent, mensaje(*[config(agentes)] * 6))
    caducar(dsn)

    async def a_la_vez() -> list[list[tuple[str, str, bool]]]:
        return await asyncio.gather(
            *[tomar_pendientes(entorno(dsn, agentes, f"instancia-{n}")) for n in "bcd"]
        )

    tomadas = [s for lote in asyncio.run(a_la_vez()) for s, _, _ in lote]
    assert len(tomadas) == len(set(tomadas)) == 6


# --- Qué hace la instancia que toma cada sesión (maquina-estados.md §3) ------------------


def test_ac_04_21_created_repite_la_comprobacion_y_completa_la_task(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent = entorno(dsn, agentes)
    recepcion = recibir(ent, mensaje(config(agentes), config(agentes)))
    primera, segunda = recepcion.sesiones
    asyncio.run(comprobar_sesion(ent, primera))
    # A cae con la segunda en `CREATED`; la primera sigue suya, negociando.
    caducar(dsn, f"session_id = '{segunda}'")
    assert task_guardada(dsn, recepcion.task.id).status.state == (
        TaskState.TASK_STATE_WORKING
    )
    agentes.visitas.clear()

    pasada(entorno(dsn, agentes, "instancia-b"))

    assert "GET /con.json" in agentes.visitas  # D-99: repite la comprobación
    [(estado,)] = filas(
        dsn, f"SELECT estado FROM sesiones WHERE session_id = '{segunda}'"
    )
    assert estado != "CREATED"
    assert task_guardada(dsn, recepcion.task.id).status.state == (
        TaskState.TASK_STATE_COMPLETED
    )


# AC-03-19: lo mismo en un turno ≥ 2. A juega el turno 1 entero y cae en el 2.
ANTES = {1: [], 2: [acto("PROPOSE", oferta_json())]}


@pytest.mark.parametrize("turno", [1, 2])
def test_ac_01_26_y_ac_03_19_ready_reenvia_con_el_mismo_message_id(
    dsn: str, agentes: ServidorHttp, turno: int
) -> None:
    ent, sid, agente_a = preparar(dsn, agentes, {1: ANTES[turno] + [COLGADO]})
    if turno == 2:
        agente_a.guion = {1: ANTES[2], 2: [COLGADO]}
    cortar(ent, sid, 1)
    assert sesion(dsn, "turn, subestado") == (turno, "READY")
    [enviado] = [
        ll
        for ll in agente_a.envios()
        if ll.peticion["params"]["message"]["metadata"][servidor.URI_EXTENSION]["turn"]
        == turno
    ]
    caducar(dsn)
    agente_b = Agente(dsn, {turno: [acto("WITHDRAW")]})
    agentes.rpc = agente_b

    pasada(entorno(dsn, agentes, "instancia-b"))

    reenviado = agente_b.envios()[0]
    assert (
        reenviado.peticion["params"]["message"]["messageId"]
        == enviado.peticion["params"]["message"]["messageId"]
    )
    assert sesion(dsn, "estado, instancia") == ("CLOSED", "instancia-b")


def test_ac_01_26_ready_de_un_reintento_reenvia_el_mismo_intento(
    dsn: str, agentes: ServidorHttp
) -> None:
    """Caída en `READY` con `attempt` 2: B reenvía el mismo mensaje, con el mismo `attempt`,
    `retryReason` y Task de referencia, sin abrir un tercer intento (AC-01-26, D-08, D-66)."""
    guion = {(1, 1): [acto("WITHDRAW", '{"reason":5}')], (1, 2): [COLGADO]}
    ent, sid, agente_a = preparar(dsn, agentes, guion, maxRetries=1)
    cortar(ent, sid, 1)
    assert sesion(dsn, "turn, attempt, subestado") == (1, 2, "READY")
    enviado = agente_a.envios()[-1].peticion["params"]["message"]
    caducar(dsn)
    agente_b = Agente(dsn, {1: [acto("WITHDRAW")]})
    agentes.rpc = agente_b

    pasada(entorno(dsn, agentes, "instancia-b"))

    reenviado = agente_b.envios()[0].peticion["params"]["message"]  # luego, los CLOSE
    assert reenviado["messageId"] == enviado["messageId"]
    assert reenviado["referenceTaskIds"] == ["t1"]
    assert reenviado["parts"][0]["data"] == enviado["parts"][0]["data"]
    assert reenviado["parts"][0]["data"]["attempt"] == 2
    assert filas(dsn, "SELECT attempt, code FROM fallos") == [(1, "WRONG_TYPE")]
    assert sesion(dsn, "estado, attempt") == ("CLOSED", 2)


def test_el_turno_siguiente_a_un_reintento_empieza_en_el_intento_1(
    dsn: str, agentes: ServidorHttp
) -> None:
    """Tras aceptar el acto de un reintento, el turno 2 empieza en `READY` con `attempt` 1,
    sin `inicio_intento` ni Task, y su envío no lleva nada del reintento (D-08, D-52)."""
    guion = {
        (1, 1): [acto("WITHDRAW", '{"reason":5}')],
        (1, 2): [acto("PROPOSE", oferta_json())],
        2: [COLGADO],
    }
    ent, sid, agente = preparar(dsn, agentes, guion, maxRetries=1)
    cortar(ent, sid, 1)

    assert sesion(dsn, "turn, attempt, subestado, inicio_intento, task_id") == (
        2,
        1,
        "READY",
        None,
        None,
    )
    mensaje_2 = agente.envios()[-1].peticion["params"]["message"]
    assert mensaje_2["parts"][0]["data"]["attempt"] == 1
    assert "retryReason" not in mensaje_2["parts"][0]["data"]
    assert "referenceTaskIds" not in mensaje_2


@pytest.mark.parametrize("turno", [1, 2])
def test_ac_01_25_y_ac_03_19_awaiting_task_sondea_el_mismo_task_id_con_el_tiempo_restante(
    dsn: str, agentes: ServidorHttp, turno: int
) -> None:
    guion = {1: [TRABAJANDO]} if turno == 1 else {1: ANTES[2], 2: [TRABAJANDO]}
    ent, sid, agente = preparar(
        dsn, agentes, guion, turnTimeoutSeconds=5, pollIntervalSeconds=1
    )
    inicio = time.monotonic()
    cortar(ent, sid, 2)
    (task_id,) = sesion(dsn, "task_id")
    assert sesion(dsn, "turn, subestado") == (turno, "AWAITING_TASK")
    caducar(dsn)
    antes = len(agente.llamadas)

    pasada(entorno(dsn, agentes, "instancia-b"))

    tras_caer = agente.llamadas[antes:]
    sondeos = [ll for ll in tras_caer if ll.metodo == "GetTask"]
    assert sondeos and {ll.peticion["params"]["id"] for ll in sondeos} == {task_id}
    # La primera llamada de B tras caer es un sondeo, no un `SendMessage` nuevo.
    assert tras_caer[0].metodo == "GetTask"
    # El tiempo cuenta desde el inicio del intento de A, no desde que B la toma: con 5 s de
    # plazo, A cae a los 2 s y B agota el turno a los ~5 s del inicio (no a los 2 + 5 s).
    assert time.monotonic() - inicio < 6.5
    assert filas(dsn, "SELECT task_id, code FROM fallos") == [(task_id, "TURN_TIMEOUT")]


@pytest.mark.parametrize("marca", [ENVIADO, FALLIDO])
def test_ac_02_12_closing_solo_envia_a_las_partes_pendientes(
    dsn: str, agentes: ServidorHttp, marca: str
) -> None:
    _, _, agente = test_cierre.sembrar(
        dsn, agentes, {"outcome": "WITHDRAWN", "withdrawnBy": COMPRADOR}
    )
    with psycopg.connect(dsn) as c:
        c.execute(
            "UPDATE sesiones SET envios_close = %s::jsonb",
            (a_json({COMPRADOR: marca, VENDEDOR: "PENDIENTE"}),),
        )
    caducar(dsn)

    pasada(entorno(dsn, agentes, "instancia-b"))

    assert [ll.parte for ll in agente.llamadas] == [VENDEDOR]
    assert sesion(dsn, "estado, envios_close") == (
        "CLOSED",
        {COMPRADOR: marca, VENDEDOR: ENVIADO},
    )


@pytest.mark.parametrize("marca", [ENVIADO, FALLIDO])
def test_ac_05_15_held_solo_envia_a_las_partes_pendientes(
    dsn: str, agentes: ServidorHttp, marca: str
) -> None:
    _, _, agente = test_acuerdo.sembrar(dsn, agentes)
    with psycopg.connect(dsn) as c:
        c.execute(
            "UPDATE sesiones SET envios_agreement = %s::jsonb",
            (a_json({COMPRADOR: marca, VENDEDOR: "PENDIENTE"}),),
        )
    caducar(dsn)

    pasada(entorno(dsn, agentes, "instancia-b"))

    assert [ll.parte for ll in agente.llamadas] == [VENDEDOR]
    assert sesion(dsn, "estado, instancia, envios_agreement") == (
        "HELD",
        None,  # D-108
        {COMPRADOR: marca, VENDEDOR: ENVIADO},
    )


# --- RESOLVE_HOLDS y otra instancia ------------------------------------------------------


def test_ac_05_16_y_ac_06_20_resolve_holds_mientras_otra_instancia_envia_agreement_held(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [sid] = test_resolucion.sembrar(dsn, agentes, n=1)
    agente = test_cierre.AgenteCierre(
        dsn, {p: test_cierre.Tarea(retraso=1) for p in (COMPRADOR, VENDEDOR)}
    )
    agentes.rpc = agente
    # La instancia A envía `AGREEMENT_HELD` en otro hilo, con su arrendamiento.
    envio = threading.Thread(target=lambda: asyncio.run(avisar_acuerdo(ent, sid)))
    envio.start()
    for _ in range(50):
        if len(agente.llamadas) == 2:
            break
        time.sleep(0.05)
    assert len(agente.llamadas) == 2

    # AC-06-20: `RESOLVE_HOLDS` no necesita el arrendamiento de A.
    recepcion = test_resolucion.resolver_(
        entorno(dsn, agentes, "instancia-b"), request_id, [sid], []
    )
    envio.join()

    assert recepcion.task.status.state == TaskState.TASK_STATE_COMPLETED
    # AC-05-16: las marcas de A se rechazan; no vuelve a escribir ni a enviar.
    assert len(agente.llamadas) == 2
    assert sesion(dsn, "estado, envios_agreement") == (
        "CLOSING",
        {COMPRADOR: DESCARTADO, VENDEDOR: DESCARTADO},
    )
    assert filas(dsn, "SELECT count(*) FROM envios_control") == [(0,)]


def test_ac_06_21_otra_instancia_cierra_las_resueltas_sin_esperar_a_ningun_arrendamiento(
    dsn: str, agentes: ServidorHttp
) -> None:
    ent, request_id, [s0, s1] = test_resolucion.sembrar(dsn, agentes)
    # A acepta la petición y cae antes de tomar el arrendamiento de las sesiones (D-115).
    test_resolucion.resolver_(ent, request_id, [s0], [s1])
    agente = test_cierre.AgenteCierre(dsn)
    agentes.rpc = agente

    pasada(entorno(dsn, agentes, "instancia-b"))  # sin `caducar`

    assert (
        filas(dsn, "SELECT estado, instancia FROM sesiones ORDER BY item_id")
        == [("CLOSED", "instancia-b")] * 2
    )
    assert len(agente.llamadas) == 4


# --- Arranque y periodo (D-120) ----------------------------------------------------------


def test_d_120_periodo_fijo_de_5_s() -> None:
    assert PERIODO_BUSQUEDA == 5


def test_d_144_al_apagar_cancela_y_espera_las_tareas_en_curso(
    dsn: str, agentes: ServidorHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-144: con un turno colgado en curso, al salir del lifespan no queda ninguna tarea."""
    _, _, agente = preparar(dsn, agentes, {1: [COLGADO]})
    caducar(dsn)
    monkeypatch.setattr(servidor, "PERIODO_BUSQUEDA", 0.1)
    app = crear_app(
        entorno(dsn, agentes, "instancia-b"), {}, "http://orquestador.test/"
    )
    sueltas: set[asyncio.Task[Any]] = set()

    async def arrancar() -> None:
        async with app.router.lifespan_context(app):
            for _ in range(50):
                if agente.envios():
                    break
                await asyncio.sleep(0.1)
        sueltas.update(asyncio.all_tasks() - {asyncio.current_task()})

    asyncio.run(arrancar())

    assert agente.envios()  # el turno estaba en curso
    assert sueltas == set()


class _AgenteQueNoCancela(Agente):
    """Tarda `retraso` segundos en responder a `CancelTask`."""

    retraso = 10.0  # mucho más que la espera de D-145

    async def __call__(self, request: Request) -> Response:
        if json.loads(await request.body())["method"] == "CancelTask":
            self.llamadas.append(Llamada(request.url.path, "CancelTask", {}, {}, ()))
            await asyncio.sleep(self.retraso)
        return await super().__call__(request)


def vigilar_cancelaciones(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Anota qué tareas terminan canceladas: cada `CancelTask` y `negociar`."""
    canceladas: list[str] = []

    def vigilar(nombre: str, funcion: Any) -> Any:
        async def vigilada(*args: Any) -> None:
            try:
                await funcion(*args)
            except asyncio.CancelledError:
                canceladas.append(nombre)
                raise

        return vigilada

    monkeypatch.setattr(turnos, "_cancelar", vigilar("CancelTask", turnos._cancelar))
    monkeypatch.setattr(servidor, "negociar", vigilar("negociar", servidor.negociar))
    return canceladas


@pytest.mark.parametrize(
    ("guion", "reintentos", "en_curso"),
    [
        pytest.param(
            {(1, 1): [Tarea("TASK_STATE_INPUT_REQUIRED")], 1: [COLGADO]},
            1,
            True,
            id="durante-un-turno",
        ),
        pytest.param(
            {1: [Tarea("TASK_STATE_INPUT_REQUIRED")]},
            0,
            False,
            id="tras-el-ultimo-turno",
        ),
    ],
)
def test_d_145_al_apagar_los_cancel_task_se_esperan_como_mucho_la_espera(
    dsn: str,
    agentes: ServidorHttp,
    monkeypatch: pytest.MonkeyPatch,
    guion: dict[Any, list[Any]],
    reintentos: int,
    en_curso: bool,
) -> None:
    """D-145: el intento 1 deja un `CancelTask` colgado (TASK_INTERRUPTED). Al apagar, o hay
    un intento 2 en curso, o la sesión ya ha terminado y `negociar` solo espera ese
    `CancelTask`. En los dos casos, aunque el plazo del turno es alto, el apagado lo espera
    `ESPERA_CANCELACIONES` (5 s; aquí 1 s), ni más ni menos: después lo corta, `negociar`
    termina cancelada y no quedan tareas sueltas."""
    assert turnos.ESPERA_CANCELACIONES == 5
    preparar(dsn, agentes, guion, maxRetries=reintentos, turnTimeoutSeconds=60)
    agente = _AgenteQueNoCancela(dsn, guion)
    agentes.rpc = agente
    caducar(dsn)
    monkeypatch.setattr(servidor, "PERIODO_BUSQUEDA", 0.1)
    monkeypatch.setattr(turnos, "ESPERA_CANCELACIONES", 1)
    canceladas = vigilar_cancelaciones(monkeypatch)
    app = crear_app(
        entorno(dsn, agentes, "instancia-b"), {}, "http://orquestador.test/"
    )
    sueltas: set[asyncio.Task[Any]] = set()
    duracion = 0.0

    def listo() -> bool:
        if "CancelTask" not in agente.metodos():
            return False
        if en_curso:
            return len(agente.envios()) == 2
        return sesion(dsn, "estado") != ("NEGOTIATING",)

    async def arrancar() -> None:
        nonlocal duracion
        async with app.router.lifespan_context(app):
            for _ in range(100):
                if listo():
                    break
                await asyncio.sleep(0.1)
            else:
                raise AssertionError("no se llegó al punto de apagar en 10 s")
            inicio = time.monotonic()
        duracion = time.monotonic() - inicio
        sueltas.update(asyncio.all_tasks() - {asyncio.current_task()})

    asyncio.run(arrancar())

    # Sin D-145 duraría lo que tarda el `CancelTask` (10 s) o nada.
    assert 1 <= duracion < 5
    assert sorted(canceladas) == ["CancelTask", "negociar"]
    assert sueltas == set()


def test_d_145_fuera_del_apagado_un_cancel_task_se_espera_mas_de_la_espera(
    dsn: str, agentes: ServidorHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-145, D-52, D-60: sin apagado, `negociar` espera el `CancelTask` hasta que responde,
    aunque tarde más que `ESPERA_CANCELACIONES`, y no lo corta."""
    guion = {1: [Tarea("TASK_STATE_INPUT_REQUIRED")]}
    ent, sid, _ = preparar(dsn, agentes, guion, turnTimeoutSeconds=60)
    agente = _AgenteQueNoCancela(dsn, guion)
    agente.retraso = 1.5
    agentes.rpc = agente
    monkeypatch.setattr(turnos, "ESPERA_CANCELACIONES", 0.5)
    canceladas = vigilar_cancelaciones(monkeypatch)
    inicio = time.monotonic()

    asyncio.run(negociar(ent, sid))

    assert "CancelTask" in agente.metodos()
    assert time.monotonic() - inicio >= 1.5
    assert canceladas == []


def test_d_119_el_servidor_busca_al_arrancar_y_sigue_tras_una_pasada_fallida(
    dsn: str, agentes: ServidorHttp, monkeypatch: pytest.MonkeyPatch
) -> None:
    test_cierre.sembrar(
        dsn, agentes, {"outcome": "WITHDRAWN", "withdrawnBy": COMPRADOR}
    )
    caducar(dsn)
    fallos = []
    original = servidor.tomar_pendientes

    async def falla_la_primera(ent: Entorno) -> list[tuple[str, str]]:
        if not fallos:
            fallos.append(1)
            raise RuntimeError("base de datos caída")
        return await original(ent)

    monkeypatch.setattr(servidor, "tomar_pendientes", falla_la_primera)
    monkeypatch.setattr(servidor, "PERIODO_BUSQUEDA", 0.1)
    app = crear_app(
        entorno(dsn, agentes, "instancia-b"), {}, "http://orquestador.test/"
    )

    async def arrancar() -> None:
        async with app.router.lifespan_context(app):
            for _ in range(50):
                if sesion(dsn, "estado") == ("CLOSED",):
                    break
                await asyncio.sleep(0.1)

    asyncio.run(arrancar())

    assert fallos == [1]
    assert sesion(dsn, "estado, instancia") == ("CLOSED", "instancia-b")
