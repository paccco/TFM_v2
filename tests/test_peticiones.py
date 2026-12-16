"""Capa 1 de CU-04: forma, sobre, cuerpo y configuración de una petición (D-89 a D-93, D-101 a D-103).

Sin base de datos ni red: validar es una función pura sobre el Message.
"""

from copy import deepcopy
from typing import Any

import pytest
from a2a.types.a2a_pb2 import Message, Part
from google.protobuf.json_format import ParseDict
from google.protobuf.struct_pb2 import Value

from orquestador.peticiones import (
    MEDIA_PETICION,
    URI_EXTENSION,
    Fallo,
    PeticionValidada,
    origen,
    validar_peticion,
)

ORIGENES = frozenset({origen("http://agentes.test:8000")})
COMPRADOR = "comprador-1"


def config(**cambios: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "fixedTerms": {"productId": "p1", "unit": "kg", "currency": "EUR"},
        "parties": [
            {
                "partyId": COMPRADOR,
                "role": "BUYER",
                "agentCardUrl": "http://agentes.test:8000/comprador.json",
            },
            {
                "partyId": "vendedor-1",
                "role": "SELLER",
                "agentCardUrl": "http://agentes.test:8000/vendedor.json",
            },
        ],
        "openingPartyId": COMPRADOR,
        "validationMode": "STRICT",
        "maxRetries": 0,
    }
    base.update(cambios)
    return base


def cuerpo(*configs: dict[str, Any]) -> dict[str, Any]:
    return {
        "sessions": [
            {"itemId": f"item-{i}", "config": c}
            for i, c in enumerate(configs or [config()])
        ]
    }


def mensaje(
    datos: Any = None,
    sobre: Any = None,
    extensiones: tuple[str, ...] = (URI_EXTENSION,),
    media: str = MEDIA_PETICION,
) -> Message:
    m = Message(message_id="m1", extensions=extensiones)
    ParseDict(
        {
            URI_EXTENSION: {"type": "OPEN_ROUND", "sender": COMPRADOR}
            if sobre is None
            else sobre
        },
        m.metadata,
    )
    valor = Value()
    ParseDict(cuerpo() if datos is None else datos, valor)
    m.parts.append(Part(data=valor, media_type=media))
    return m


def validar(m: Message, identidad: str = COMPRADOR) -> PeticionValidada:
    return validar_peticion(m, {URI_EXTENSION}, identidad, ORIGENES)


def fallos_de(*a: Any, **k: Any) -> list[tuple[str, str]]:
    return [(f.code, f.field) for f in validar(mensaje(*a, **k)).fallos]


def test_peticion_valida_no_tiene_fallos() -> None:
    v = validar(mensaje())
    assert v.fallos == []
    assert v.tipo == "OPEN_ROUND"
    assert v.sender == COMPRADOR
    assert [s.item_id for s in v.sesiones] == ["item-0"]


def test_ac_04_02_valores_efectivos_con_los_por_defecto() -> None:
    """AC-04-02, D-91: un parámetro ausente toma su valor por defecto, como entero."""
    efectiva = validar(mensaje()).sesiones[0].config
    assert efectiva["turnTimeoutSeconds"] == 60
    assert efectiva["pollIntervalSeconds"] == 1
    assert efectiva["maxTurns"] == 10
    assert efectiva["holdTimeoutSeconds"] == 1800
    assert efectiva["maxRetries"] == 0
    assert isinstance(efectiva["maxTurns"], int)


@pytest.mark.parametrize(
    ("cambios", "campo"),
    [
        ({"maxTurns": 1}, "maxTurns"),
        ({"maxRetries": -1}, "maxRetries"),
        ({"turnTimeoutSeconds": 0}, "turnTimeoutSeconds"),
        ({"pollIntervalSeconds": 0}, "pollIntervalSeconds"),
        ({"holdTimeoutSeconds": 0}, "holdTimeoutSeconds"),
        # AC-04-12: solo aparece con los valores efectivos (el sondeo por defecto vale 1).
        ({"turnTimeoutSeconds": 1}, "pollIntervalSeconds"),
        ({"openingPartyId": "otro"}, "openingPartyId"),
        (
            {"fixedTerms": {"productId": "", "unit": "kg", "currency": "EUR"}},
            "fixedTerms.productId",
        ),
        (
            {"fixedTerms": {"productId": "p", "unit": "", "currency": "EUR"}},
            "fixedTerms.unit",
        ),
        (
            {"fixedTerms": {"productId": "p", "unit": "kg", "currency": "XXZ"}},
            "fixedTerms.currency",
        ),
    ],
)
def test_ac_04_12_restriccion_incumplida(cambios: dict[str, Any], campo: str) -> None:
    assert fallos_de(cuerpo(config(**cambios))) == [
        ("INVALID_CONFIG", f"body.sessions.0.config.{campo}")
    ]


@pytest.mark.parametrize("modo", ["STRICT", "TOLERANT"])
def test_d_11_los_dos_modos_se_aceptan(modo: str) -> None:
    """D-11, D-90: `feature/autocorreccion` levanta el límite de `TOLERANT` de v0.1.0."""
    v = validar(mensaje(cuerpo(config(validationMode=modo))))
    assert v.fallos == []
    assert v.sesiones[0].config["validationMode"] == modo


@pytest.mark.parametrize(("valor", "efectivo"), [(1, 1), (None, 2)])
def test_d_51_maxretries_mayor_que_0_se_acepta(
    valor: int | None, efectivo: int
) -> None:
    """D-51, D-91: `maxRetries ≥ 0`; si falta, su valor efectivo es 2."""
    c = config(maxRetries=valor)
    if valor is None:
        del c["maxRetries"]
    v = validar(mensaje(cuerpo(c)))
    assert v.fallos == []
    assert v.sesiones[0].config["maxRetries"] == efectivo


@pytest.mark.parametrize(
    "partes",
    [
        [],
        [
            {
                "partyId": COMPRADOR,
                "role": "BUYER",
                "agentCardUrl": "http://agentes.test:8000/c",
            }
        ],
        [
            {
                "partyId": COMPRADOR,
                "role": "BUYER",
                "agentCardUrl": "http://agentes.test:8000/c",
            },
            {
                "partyId": COMPRADOR,
                "role": "SELLER",
                "agentCardUrl": "http://agentes.test:8000/v",
            },
        ],
        [
            {
                "partyId": COMPRADOR,
                "role": "BUYER",
                "agentCardUrl": "http://agentes.test:8000/c",
            },
            {
                "partyId": "otro",
                "role": "BUYER",
                "agentCardUrl": "http://agentes.test:8000/v",
            },
        ],
    ],
)
def test_partes_exactamente_dos_distintas_y_un_papel_de_cada(
    partes: list[dict[str, str]],
) -> None:
    """D-90: dos partes con `partyId` distintos, un `BUYER` y un `SELLER`."""
    assert (
        "INVALID_CONFIG",
        "body.sessions.0.config.parties",
    ) in fallos_de(cuerpo(config(parties=partes)))


def test_ac_04_11_todos_los_fallos_ordenados_por_ruta() -> None:
    """AC-04-11, D-101: una sola pasada; el índice 10 va después del 2."""
    buenas = [config() for _ in range(11)]
    buenas[10]["maxTurns"] = 1
    buenas[2]["maxTurns"] = 1
    buenas[2]["validationMode"] = "RARO"
    datos = cuerpo(*buenas)
    assert fallos_de(
        datos, sobre={"type": "OPEN_ROUND", "sender": COMPRADOR, "x": 1}
    ) == [
        ("INVALID_CONFIG", "body.sessions.2.config.maxTurns"),
        ("UNKNOWN_VALUE", "body.sessions.2.config.validationMode"),
        ("INVALID_CONFIG", "body.sessions.10.config.maxTurns"),
        ("UNKNOWN_FIELD", "envelope.x"),
    ]


@pytest.mark.parametrize(
    ("cambio", "esperado"),
    [
        ({"maxTurns": "10"}, ("WRONG_TYPE", "maxTurns")),
        ({"maxTurns": 2.5}, ("WRONG_TYPE", "maxTurns")),
        ({"maxTurns": True}, ("WRONG_TYPE", "maxTurns")),
        ({"validationMode": 3}, ("WRONG_TYPE", "validationMode")),
        ({"raro": 1}, ("UNKNOWN_FIELD", "raro")),
        ({"fixedTerms": "p1"}, ("WRONG_TYPE", "fixedTerms")),
        ({"parties": "p"}, ("WRONG_TYPE", "parties")),
    ],
)
def test_fallo_estructural_en_la_configuracion(
    cambio: dict[str, Any], esperado: tuple[str, str]
) -> None:
    """D-101: un fallo estructural no añade otros sobre ese campo."""
    assert fallos_de(cuerpo(config(**cambio))) == [
        (esperado[0], f"body.sessions.0.config.{esperado[1]}")
    ]


def test_campo_obligatorio_ausente() -> None:
    c = config()
    del c["validationMode"]
    assert fallos_de(cuerpo(c)) == [
        ("MISSING_FIELD", "body.sessions.0.config.validationMode")
    ]


def test_cuerpo_sin_sessions_o_con_lista_vacia() -> None:
    assert fallos_de({}) == [("MISSING_FIELD", "body.sessions")]
    assert fallos_de({"sessions": "x"}) == [("WRONG_TYPE", "body.sessions")]
    assert fallos_de({"sessions": []}) == [("INVALID_CONFIG", "body.sessions")]
    assert fallos_de([1]) == [("WRONG_TYPE", "body")]


def test_ronda_2_requestid_se_comprueba_despues_contra_la_base_de_datos() -> None:
    """CU-04 paso 4: la validación no rechaza un `requestId` cadena; lo pasa para AC-04-14."""
    v = validar(mensaje({**cuerpo(), "requestId": "cualquiera"}))
    assert v.fallos == []
    assert v.request_id == "cualquiera"
    assert fallos_de({**cuerpo(), "requestId": 1}) == [("WRONG_TYPE", "body.requestId")]


def test_ronda_2_sin_sender_valido_no_hay_requestid_que_comprobar() -> None:
    """D-134: con `sender` fallido no se comprueba el `requestId` (ni UNKNOWN_REQUEST)."""
    v = validar(mensaje({**cuerpo(), "requestId": "r"}, sobre={"type": "OPEN_ROUND"}))
    assert v.request_id is None
    assert ("UNKNOWN_REQUEST", "body.requestId") not in [
        (f.code, f.field) for f in v.fallos
    ]


def test_ac_04_13_item_repetido_rechaza_cada_aparicion_posterior() -> None:
    datos = cuerpo(config(), config())
    datos["sessions"][1]["itemId"] = "item-0"
    assert fallos_de(datos) == [("INVALID_CONFIG", "body.sessions.1.itemId")]


def test_ac_04_13_buyer_distinto_entre_sesiones_sin_not_authorized() -> None:
    otra = deepcopy(config())
    otra["parties"][0]["partyId"] = "comprador-2"
    otra["openingPartyId"] = "comprador-2"
    assert fallos_de(cuerpo(config(), otra)) == [
        ("INVALID_CONFIG", "body.sessions.1.config.parties.0.partyId")
    ]


@pytest.mark.parametrize(
    "sobre",
    [
        {"type": "OPEN_ROUND", "sender": COMPRADOR, "sessionId": "s"},
        {"type": "OPEN_ROUND", "sender": COMPRADOR, "turn": 1},
        {"type": "OPEN_ROUND", "sender": COMPRADOR, "otro": "x"},
    ],
)
def test_ac_04_17_sobre_con_campo_no_definido(sobre: dict[str, Any]) -> None:
    campo = next(k for k in sobre if k not in ("type", "sender"))
    assert fallos_de(sobre=sobre) == [("UNKNOWN_FIELD", f"envelope.{campo}")]


def test_sobre_con_type_o_sender_no_validos() -> None:
    assert fallos_de(sobre={"sender": COMPRADOR}) == [
        ("MISSING_FIELD", "envelope.type")
    ]
    assert fallos_de(sobre={"type": 1, "sender": COMPRADOR}) == [
        ("WRONG_TYPE", "envelope.type")
    ]
    assert fallos_de(sobre={"type": "PROPOSE", "sender": COMPRADOR}) == [
        ("UNKNOWN_VALUE", "envelope.type")
    ]
    assert fallos_de(sobre={"type": "OPEN_ROUND"}) == [
        ("MISSING_FIELD", "envelope.sender")
    ]
    assert fallos_de(sobre={"type": "OPEN_ROUND", "sender": 1}) == [
        ("WRONG_TYPE", "envelope.sender")
    ]


def test_ac_04_23_buyer_igual_en_todas_pero_distinto_del_sender() -> None:
    assert validar(
        mensaje(sobre={"type": "OPEN_ROUND", "sender": "otro"}), identidad="otro"
    ).fallos == [Fallo("NOT_AUTHORIZED", "envelope.sender")]


def test_ac_04_29_sender_distinto_de_la_identidad_aunque_coincida_con_el_buyer() -> (
    None
):
    """AC-04-29, D-128: suplantar al comprador."""
    assert validar(mensaje(), identidad="atacante").fallos == [
        Fallo("NOT_AUTHORIZED", "envelope.sender")
    ]


def test_ac_04_29_un_solo_fallo_por_ruta() -> None:
    """D-128: `sender` ajeno al `BUYER` y a la identidad da un solo fallo."""
    v = validar(mensaje(sobre={"type": "OPEN_ROUND", "sender": "x"}), identidad="y")
    assert v.fallos == [Fallo("NOT_AUTHORIZED", "envelope.sender")]


@pytest.mark.parametrize(
    "url",
    [
        "http://otro.test:8000/c",
        "http://agentes.test:8001/c",
        "https://agentes.test:8000/c",
        "http://agentes.test/c",
        "http://agentes.test:8000@otro.test/c",
        "file:///etc/passwd",
        "no es una url",
        "",
    ],
)
def test_ac_04_31_origen_no_permitido(url: str) -> None:
    c = config()
    c["parties"][1]["agentCardUrl"] = url
    assert fallos_de(cuerpo(c)) == [
        ("INVALID_CONFIG", "body.sessions.0.config.parties.1.agentCardUrl")
    ]


def test_ac_04_31_origen_permitido_no_distingue_mayusculas_ni_puerto_por_defecto() -> (
    None
):
    assert origen("HTTP://Agentes.Test:80/x") == origen("http://agentes.test/y")


def test_ac_04_24_sin_cabecera_de_extension() -> None:
    v = validar_peticion(mensaje(), set(), COMPRADOR, ORIGENES)
    assert v.fallos == [Fallo("INVALID_MESSAGE", "message")]
    # D-103: la entrada lleva type y sender si se pudieron leer.
    assert (v.tipo, v.sender) == ("OPEN_ROUND", COMPRADOR)


def test_ac_04_24_sin_uri_en_extensions() -> None:
    assert fallos_de(extensiones=()) == [("INVALID_MESSAGE", "message")]


def test_ac_04_24_sin_sobre() -> None:
    m = mensaje()
    m.metadata.Clear()
    v = validar(m)
    assert v.fallos == [Fallo("INVALID_MESSAGE", "message")]
    assert (v.tipo, v.sender) == (None, None)


def test_ac_04_24_sin_part_con_varias_parts_o_de_otro_tipo() -> None:
    sin = mensaje()
    del sin.parts[:]
    varias = mensaje()
    varias.parts.append(varias.parts[0])
    texto = mensaje()
    del texto.parts[:]
    texto.parts.append(Part(text="hola", media_type=MEDIA_PETICION))
    for m in (sin, varias, texto, mensaje(media="application/json")):
        assert validar(m).fallos == [Fallo("INVALID_MESSAGE", "message")]


def test_ac_04_27_tipo_no_legible_queda_sin_tipo() -> None:
    """AC-04-27, D-106: sin `type` de petición válido, el rechazo irá sin sobre."""
    v = validar_peticion(
        mensaje(sobre={"type": "PROPOSE", "sender": COMPRADOR}),
        set(),
        COMPRADOR,
        ORIGENES,
    )
    assert v.tipo is None
    assert v.sender == COMPRADOR


@pytest.mark.parametrize("raro", [{"a": 1}, [1], 1, True])
def test_type_que_no_es_cadena_es_wrong_type(raro: Any) -> None:
    """D-89: un `type` de cualquier forma se rechaza; no es un error interno."""
    v = validar(mensaje(sobre={"type": raro, "sender": COMPRADOR}))
    assert v.fallos == [Fallo("WRONG_TYPE", "envelope.type")]
    assert v.tipo is None


# --- RESOLVE_HOLDS (CU-06, pasos 3 y 4 sin base de datos) ---

SOBRE_RESOLVER = {"type": "RESOLVE_HOLDS", "sender": COMPRADOR}
PETICION = "11111111-1111-1111-1111-111111111111"
S1 = "22222222-2222-2222-2222-222222222222"
S2 = "33333333-3333-3333-3333-333333333333"


def resolver(**cuerpo: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"requestId": PETICION, "confirm": [S1], "release": [S2]}
    base.update(cuerpo)
    return {k: v for k, v in base.items() if v is not None}


def fallos_resolver(datos: dict[str, Any], identidad: str = COMPRADOR) -> list[Fallo]:
    return validar(mensaje(datos, SOBRE_RESOLVER), identidad).fallos


def test_resolve_holds_valido() -> None:
    """CU-06 paso 3: sin fallos, con el `requestId` y las dos listas tal como llegan."""
    v = validar(mensaje(resolver(), SOBRE_RESOLVER))
    assert v.fallos == []
    assert v.tipo == "RESOLVE_HOLDS"
    assert v.request_id == PETICION
    assert v.confirm == [S1]
    assert v.release == [S2]


def test_ac_06_08_fallos_estructurales_ordenados_por_ruta() -> None:
    """AC-06-08, D-101: todos los fallos del cuerpo, ordenados por ruta."""
    fallos = fallos_resolver(
        {"requestId": PETICION, "confirm": [S1, 7], "release": "x", "extra": 1}
    )
    assert fallos == [
        Fallo("WRONG_TYPE", "body.confirm.1"),
        Fallo("UNKNOWN_FIELD", "body.extra"),
        Fallo("WRONG_TYPE", "body.release"),
    ]


def test_ac_06_08_campos_ausentes_y_requestid_sin_valor() -> None:
    """AC-06-08, D-117: con `requestId` fallido no hay `requestId` que comprobar."""
    v = validar(mensaje({}, SOBRE_RESOLVER))
    assert v.fallos == [
        Fallo("MISSING_FIELD", "body.confirm"),
        Fallo("MISSING_FIELD", "body.release"),
        Fallo("MISSING_FIELD", "body.requestId"),
    ]
    assert v.request_id is None


def test_ac_06_08_sobre_con_session_id_o_turn() -> None:
    """AC-06-08, D-93: el sobre de una petición no lleva `sessionId` ni `turn`."""
    sobre = {**SOBRE_RESOLVER, "sessionId": S1, "turn": 1}
    assert fallos_de(resolver(), sobre) == [
        ("UNKNOWN_FIELD", "envelope.sessionId"),
        ("UNKNOWN_FIELD", "envelope.turn"),
    ]


def test_ac_06_13_sender_distinto_de_la_identidad_es_unknown_request() -> None:
    """AC-06-13, D-113, D-128: nunca `NOT_AUTHORIZED`; el `requestId` queda sin comprobar."""
    v = validar(mensaje(resolver(), SOBRE_RESOLVER), "otro")
    assert v.fallos == [Fallo("UNKNOWN_REQUEST", "body.requestId")]
    assert v.request_id is None


def test_ac_06_14_dos_listas_vacias_un_solo_fallo_en_body() -> None:
    """AC-06-14, D-116."""
    assert fallos_resolver(resolver(confirm=[], release=[])) == [
        Fallo("INVALID_REQUEST", "body")
    ]


def test_ac_06_14_sesion_en_las_dos_listas_marca_cada_aparicion() -> None:
    """AC-06-14, D-116."""
    assert fallos_resolver(resolver(confirm=[S2, S1], release=[S2])) == [
        Fallo("INVALID_REQUEST", "body.confirm.0"),
        Fallo("INVALID_REQUEST", "body.release.0"),
    ]


def test_ac_06_15_repetida_en_una_lista_marca_las_apariciones_posteriores() -> None:
    """AC-06-15, D-114."""
    assert fallos_resolver(resolver(confirm=[S1, S1, S1], release=[])) == [
        Fallo("INVALID_REQUEST", "body.confirm.1"),
        Fallo("INVALID_REQUEST", "body.confirm.2"),
    ]


def test_ac_06_16_sobre_con_campo_no_definido() -> None:
    """AC-06-16, D-89: nada se corrige en ningún modo."""
    assert fallos_de(resolver(), {**SOBRE_RESOLVER, "otro": "x"}) == [
        ("UNKNOWN_FIELD", "envelope.otro")
    ]


def test_ac_06_22_repetida_en_una_lista_y_presente_en_la_otra() -> None:
    """AC-06-22, D-116: un fallo por aparición, sin rutas duplicadas."""
    assert fallos_resolver(resolver(confirm=[S1, S1], release=[S1])) == [
        Fallo("INVALID_REQUEST", "body.confirm.0"),
        Fallo("INVALID_REQUEST", "body.confirm.1"),
        Fallo("INVALID_REQUEST", "body.release.0"),
    ]


# --- D-134: sin comprobaciones del comprador si el `sender` falla ---


@pytest.mark.parametrize(
    "sobre, fallo",
    [
        ({"type": "OPEN_ROUND"}, "MISSING_FIELD"),
        ({"type": "OPEN_ROUND", "sender": 1}, "WRONG_TYPE"),
    ],
)
def test_ac_04_32_sender_fallido_sin_unknown_request_ni_not_authorized(
    sobre: dict[str, Any], fallo: str
) -> None:
    """AC-04-32, D-134: sí los demás fallos estructurales y los `INVALID_CONFIG`."""
    datos = {**cuerpo(config(maxTurns=1.0)), "requestId": PETICION, "otro": 1}
    assert fallos_de(datos, sobre) == [
        ("UNKNOWN_FIELD", "body.otro"),
        ("INVALID_CONFIG", "body.sessions.0.config.maxTurns"),
        (fallo, "envelope.sender"),
    ]


@pytest.mark.parametrize(
    "sobre, fallo",
    [
        ({"type": "RESOLVE_HOLDS"}, "MISSING_FIELD"),
        ({"type": "RESOLVE_HOLDS", "sender": 1}, "WRONG_TYPE"),
    ],
)
def test_ac_06_25_sender_fallido_sin_unknown_request(
    sobre: dict[str, Any], fallo: str
) -> None:
    """AC-06-25, D-134: sí los `INVALID_REQUEST`; el `requestId` queda sin comprobar."""
    v = validar(mensaje(resolver(confirm=[S1, S1], release=[]), sobre))
    assert v.fallos == [
        Fallo("INVALID_REQUEST", "body.confirm.1"),
        Fallo(fallo, "envelope.sender"),
    ]
    assert v.request_id is None


# --- D-141: los UUID de las peticiones no distinguen mayúsculas ---


def test_d_141_request_id_de_open_round_en_minusculas() -> None:
    v = validar(mensaje({**cuerpo(), "requestId": PETICION.upper().replace("1", "A")}))
    assert v.fallos == []
    assert v.request_id == PETICION.replace("1", "a")


def test_d_141_resolve_holds_en_minusculas() -> None:
    v = validar(
        mensaje(
            resolver(requestId="ABCDEF00-" + PETICION[9:], confirm=[S1.upper()]),
            SOBRE_RESOLVER,
        )
    )
    assert v.fallos == []
    assert v.request_id == "abcdef00-" + PETICION[9:]
    assert v.confirm == [S1]


def test_d_141_solo_difieren_en_mayusculas_cuentan_como_repetidas() -> None:
    """D-114, D-116: `Ab` y `ab` son la misma sesión."""
    s = "abcdef00-" + S1[9:]
    assert fallos_resolver(resolver(confirm=[s, s.upper()], release=[])) == [
        Fallo("INVALID_REQUEST", "body.confirm.1")
    ]
    assert fallos_resolver(resolver(confirm=[s.upper()], release=[s])) == [
        Fallo("INVALID_REQUEST", "body.confirm.0"),
        Fallo("INVALID_REQUEST", "body.release.0"),
    ]


def test_d_141_solo_mayusculas_ascii() -> None:
    """Ninguna otra forma se normaliza: ni otros alfabetos, ni guiones, ni llaves."""
    v = validar(
        mensaje(resolver(requestId="ÀB", confirm=["{" + S1 + "}"]), SOBRE_RESOLVER)
    )
    assert v.request_id == "Àb"
    assert v.confirm == ["{" + S1 + "}"]
