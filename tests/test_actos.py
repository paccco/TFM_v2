"""Capa 1 de CU-01 y CU-03: validación estricta del acto (pasos 6 a 9).

Los actos llegan como JSON leído con los números exactos (D-37, D-130), así que aquí se
construyen con `json.loads(..., parse_float=Decimal)`.
"""

import json
from decimal import Decimal
from typing import Any

import pytest

from orquestador.actos import MEDIA_ACTO, validar_acto
from orquestador.peticiones import URI_EXTENSION, Fallo

SESION = "11111111-1111-1111-1111-111111111111"
COMPRADOR = "comprador-1"
VENDEDOR = "vendedor-1"
TERMINOS = {"productId": "p1", "unit": "kg", "currency": "EUR"}


def leer(texto: str) -> Any:
    return json.loads(texto, parse_float=Decimal)


def oferta(**cambios: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        **TERMINOS,
        "quantity": 10,
        "unitPrice": Decimal("12.50"),
        "deliveryDays": 30,
        "paymentDays": 60,
    }
    base.update(cambios)
    return {k: v for k, v in base.items() if v is not None}


def sobre(
    tipo: Any = "PROPOSE", turn: Any = 1, sender: Any = COMPRADOR
) -> dict[str, Any]:
    return {"sessionId": SESION, "turn": turn, "type": tipo, "sender": sender}


def task(cuerpo: Any, envelope: Any) -> dict[str, Any]:
    return {
        "id": "t1",
        "artifacts": [
            {
                "artifactId": "a1",
                "extensions": [URI_EXTENSION],
                "metadata": {URI_EXTENSION: envelope},
                "parts": [{"data": cuerpo, "mediaType": MEDIA_ACTO}],
            }
        ],
    }


def validar(t: dict[str, Any], turn: int = 1, sender: str = COMPRADOR) -> Any:
    return validar_acto(t, SESION, turn, sender, TERMINOS)


def fallos(t: dict[str, Any], turn: int = 1, sender: str = COMPRADOR) -> list[Fallo]:
    return validar(t, turn, sender).fallos


# --- Actos válidos ---------------------------------------------------------------------


def test_ac_01_03_propose_valido_sin_fallos() -> None:
    acto = validar(task({"offer": oferta()}, sobre()))
    assert acto.fallos == []
    assert acto.tipo == "PROPOSE"
    assert acto.oferta == oferta()


def test_ac_03_04_counteroffer_valido_en_turno_2() -> None:
    t = task({"offer": oferta()}, sobre("COUNTEROFFER", 2, VENDEDOR))
    acto = validar(t, turn=2, sender=VENDEDOR)
    assert (acto.fallos, acto.tipo) == ([], "COUNTEROFFER")


def test_ac_03_06_accept_valido_sin_campos() -> None:
    acto = validar(task({}, sobre("ACCEPT", 2, VENDEDOR)), turn=2, sender=VENDEDOR)
    assert (acto.fallos, acto.tipo, acto.oferta) == ([], "ACCEPT", None)


@pytest.mark.parametrize("cuerpo", [{}, {"reason": "precio"}])
def test_ac_01_16_withdraw_valido_con_o_sin_reason(cuerpo: dict[str, Any]) -> None:
    acto = validar(task(cuerpo, sobre("WITHDRAW")))
    assert (acto.fallos, acto.tipo, acto.reason) == (
        [],
        "WITHDRAW",
        cuerpo.get("reason"),
    )


def test_d_132_enteros_con_parte_decimal_nula_se_aceptan_como_enteros() -> None:
    """AC-01-33: `a2a-sdk` envía 10 como 10.0; se acepta sin coerción y queda como `int`."""
    o = oferta(
        quantity=leer("10.0"), deliveryDays=leer("30.0"), paymentDays=leer("6E+1")
    )
    acto = validar(task({"offer": o}, sobre(turn=leer("1.0"))))
    assert acto.fallos == []
    assert acto.oferta == oferta()
    assert all(
        type(acto.oferta[c]) is int for c in ("quantity", "deliveryDays", "paymentDays")
    )


def test_d_133_entero_de_4299_cifras_se_acepta() -> None:
    acto = validar(task({"offer": oferta(quantity=leer("1E+4298"))}, sobre()))
    assert acto.fallos == []
    assert acto.oferta is not None and acto.oferta["quantity"] == 10**4298


def test_precio_entero_y_ceros_finales_no_exigen_redondear() -> None:
    assert fallos(task({"offer": oferta(unitPrice=12)}, sobre())) == []
    assert fallos(task({"offer": oferta(unitPrice=leer("12.500"))}, sobre())) == []


def test_un_artifact_ajeno_no_impide_leer_el_acto() -> None:
    t = task({"offer": oferta()}, sobre())
    t["artifacts"].append({"artifactId": "a2", "parts": [{"text": "hola"}]})
    assert fallos(t) == []


# --- Paso 6: Artifact (D-23) -----------------------------------------------------------


def test_sin_artifacts_es_missing_act() -> None:
    assert fallos({"id": "t1"}) == [Fallo("MISSING_ACT", "task")]


def test_part_con_otro_media_type_es_missing_act() -> None:
    t = task({"offer": oferta()}, sobre())
    t["artifacts"][0]["parts"][0]["mediaType"] = "application/json"
    assert fallos(t) == [Fallo("MISSING_ACT", "task")]


def test_dos_artifacts_de_acto_es_multiple_acts() -> None:
    t = task({"offer": oferta()}, sobre())
    t["artifacts"].append(t["artifacts"][0])
    assert fallos(t) == [Fallo("MULTIPLE_ACTS", "task")]


def test_dos_parts_data_es_multiple_acts() -> None:
    t = task({"offer": oferta()}, sobre())
    t["artifacts"][0]["parts"].append({"data": {}, "mediaType": "application/json"})
    assert fallos(t) == [Fallo("MULTIPLE_ACTS", "task")]


@pytest.mark.parametrize(
    "artifacts", [None, "x", [3], [{"parts": "x"}], [{"parts": [3]}]]
)
def test_artifacts_sin_forma_es_missing_act(artifacts: Any) -> None:
    assert fallos({"id": "t1", "artifacts": artifacts}) == [
        Fallo("MISSING_ACT", "task")
    ]


# --- Paso 7: sobre (R-01 a R-05, R-17 en modo estricto) --------------------------------


@pytest.mark.parametrize(
    ("campo", "valor", "esperado"),
    [
        ("sessionId", None, "MISSING_FIELD"),
        ("sessionId", "otra", "STATE_MISMATCH"),
        ("turn", None, "MISSING_FIELD"),
        ("turn", "1", "WRONG_TYPE"),  # R-02
        ("turn", True, "WRONG_TYPE"),
        ("turn", Decimal("2.0"), "STATE_MISMATCH"),  # D-132: 2.0 es el entero 2
        ("turn", Decimal("1.5"), "WRONG_TYPE"),
        ("turn", leer("1E+999999999"), "OUT_OF_RANGE"),  # D-133, sin convertirlo
        ("turn", 2, "STATE_MISMATCH"),
        ("type", None, "MISSING_FIELD"),  # R-17
        ("type", "propose", "INVALID_FORMAT"),  # R-03
        ("type", " pro-pose ", "INVALID_FORMAT"),
        ("type", "HOLA", "UNKNOWN_VALUE"),  # R-17
        ("type", "TURN_REQUEST", "UNKNOWN_VALUE"),
        ("type", 3, "UNKNOWN_VALUE"),
        ("sender", None, "MISSING_FIELD"),  # R-04
        ("sender", VENDEDOR, "STATE_MISMATCH"),
    ],
)
def test_sobre_no_valido(campo: str, valor: Any, esperado: str) -> None:
    envelope = sobre()
    if valor is None:
        del envelope[campo]
    else:
        envelope[campo] = valor
    assert Fallo(esperado, f"envelope.{campo}") in fallos(
        task({"offer": oferta()}, envelope)
    )


def test_campo_no_definido_en_el_sobre() -> None:
    envelope = {**sobre(), "extra": 1}
    assert fallos(task({"offer": oferta()}, envelope)) == [
        Fallo("UNKNOWN_FIELD", "envelope.extra")
    ]


@pytest.mark.parametrize("envelope", [None, "x"])
def test_sobre_ausente_o_sin_forma(envelope: Any) -> None:
    t = task({"offer": oferta()}, envelope)
    if envelope is None:
        del t["artifacts"][0]["metadata"]
    campos = [f.field for f in fallos(t)]
    assert campos == [f"envelope.{c}" for c in ("sessionId", "turn", "type", "sender")]


def test_ruta_de_un_campo_no_definido_sin_caracteres_que_no_se_pueden_guardar() -> None:
    envelope = {**sobre(), "a\x00\ud800": 1}
    assert fallos(task({"offer": oferta()}, envelope)) == [
        Fallo("UNKNOWN_FIELD", "envelope.a?")
    ]


# --- Pasos 8 y 9: encaje, coherencia y cuerpo (R-05 a R-08, R-13 a R-16) --------------


@pytest.mark.parametrize(
    ("cuerpo", "tipo", "turn", "esperado"),
    [
        (
            {"offer": oferta()},
            "COUNTEROFFER",
            1,
            Fallo("ACT_NOT_ALLOWED", "envelope.type"),
        ),
        ({"offer": oferta()}, "PROPOSE", 2, Fallo("ACT_NOT_ALLOWED", "envelope.type")),
        ({}, "ACCEPT", 1, Fallo("ACT_NOT_ALLOWED", "envelope.type")),  # R-16
        (
            {"reason": "x"},
            "PROPOSE",
            1,
            Fallo("ACT_BODY_MISMATCH", "envelope.type"),
        ),  # R-06
        ({"reason": "x"}, "ACCEPT", 2, Fallo("ACT_BODY_MISMATCH", "envelope.type")),
        ({}, "COUNTEROFFER", 2, Fallo("ACT_BODY_MISMATCH", "body")),  # R-16
        (
            {"offer": oferta()},
            "ACCEPT",
            2,
            Fallo("ACT_BODY_MISMATCH", "body.offer"),
        ),  # R-08, R-14
        (
            {"offer": oferta()},
            "WITHDRAW",
            1,
            Fallo("ACT_BODY_MISMATCH", "body.offer"),
        ),  # R-14
        (
            {"offer": oferta(), "reason": "x"},
            "PROPOSE",
            1,
            Fallo("ACT_BODY_MISMATCH", "body"),
        ),
        ("texto", "PROPOSE", 1, Fallo("ACT_BODY_MISMATCH", "body")),
        ({"reason": 3}, "WITHDRAW", 1, Fallo("WRONG_TYPE", "body.reason")),  # R-15
        (
            {"offer": oferta(), "extra": 1},
            "PROPOSE",
            1,
            Fallo("UNKNOWN_FIELD", "body.extra"),
        ),
        ({"offer": "x"}, "PROPOSE", 1, Fallo("WRONG_TYPE", "body.offer")),
        ({"offer": None}, "PROPOSE", 1, Fallo("WRONG_TYPE", "body.offer")),
    ],
)
def test_cuerpo_no_valido(cuerpo: Any, tipo: str, turn: int, esperado: Fallo) -> None:
    sender = COMPRADOR if turn % 2 else VENDEDOR
    assert fallos(task(cuerpo, sobre(tipo, turn, sender)), turn, sender) == [esperado]


@pytest.mark.parametrize(
    ("campo", "valor", "esperado"),
    [
        ("productId", None, "MISSING_FIELD"),  # R-09
        ("unit", "g", "STATE_MISMATCH"),
        ("currency", "eur", "INVALID_FORMAT"),
        ("currency", "USD", "STATE_MISMATCH"),
        ("quantity", "omitir", "MISSING_FIELD"),  # R-13
        ("quantity", "10", "WRONG_TYPE"),  # R-11
        ("quantity", True, "WRONG_TYPE"),
        ("quantity", 0, "OUT_OF_RANGE"),  # R-13
        ("quantity", Decimal("10.5"), "PRECISION_EXCEEDED"),
        ("unitPrice", "omitir", "MISSING_FIELD"),
        ("unitPrice", "12,50 €", "INVALID_FORMAT"),  # R-10
        ("unitPrice", "barato", "WRONG_TYPE"),
        ("unitPrice", 0, "OUT_OF_RANGE"),
        ("unitPrice", Decimal("-1.5"), "OUT_OF_RANGE"),
        ("unitPrice", Decimal("12.505"), "PRECISION_EXCEEDED"),
        ("unitPrice", leer("12.50000000000000001"), "PRECISION_EXCEEDED"),  # D-37
        ("unitPrice", leer("1E+200000"), "OUT_OF_RANGE"),
        ("deliveryDays", "30", "WRONG_TYPE"),  # R-12
        ("deliveryDays", Decimal("30.5"), "WRONG_TYPE"),
        ("deliveryDays", leer("1E+999999999"), "OUT_OF_RANGE"),  # D-133
        ("quantity", leer("1E+4299"), "OUT_OF_RANGE"),  # 4300 cifras (D-133)
        ("quantity", Decimal("0.0"), "OUT_OF_RANGE"),  # D-132: 0.0 es el entero 0
        ("paymentDays", -1, "OUT_OF_RANGE"),
        ("paymentDays", "omitir", "MISSING_FIELD"),
        ("total", 125, "UNKNOWN_FIELD"),  # R-05
    ],
)
def test_oferta_no_valida(campo: str, valor: Any, esperado: str) -> None:
    o = oferta(**{campo: None if valor == "omitir" else valor})
    assert fallos(task({"offer": o}, sobre())) == [
        Fallo(esperado, f"body.offer.{campo}")
    ]


def test_d_61_fallos_en_orden_sobre_cuerpo_coherencia() -> None:
    """Aunque el encaje se evalúa antes, la coherencia se clasifica la última (D-72)."""
    t = task({"offer": oferta(quantity=0)}, sobre("COUNTEROFFER", sender=VENDEDOR))
    assert fallos(t) == [
        Fallo("STATE_MISMATCH", "envelope.sender"),
        Fallo("OUT_OF_RANGE", "body.offer.quantity"),
        Fallo("ACT_NOT_ALLOWED", "envelope.type"),
    ]


# --- Autocorrección: TOLERANT y STRICT (autocorreccion.md, R-01 a R-17) ---------------

VIGENTE = oferta()


def validar_en(
    t: dict[str, Any], turn: int, tolerante: bool, vigente: Any = None
) -> Any:
    sender = COMPRADOR if turn % 2 else VENDEDOR
    return validar_acto(t, SESION, turn, sender, TERMINOS, vigente, tolerante)


def corregibles(turn: int) -> list[Any]:
    """Casos de AC-01-04 a AC-01-10 y AC-01-31 a AC-01-34, en el turno dado (AC-03-15).

    Cada uno: sobre, cuerpo, tipo y oferta tras corregir, y coerciones
    (code, field, original, corregido, regla).
    """
    tipo = "PROPOSE" if turn == 1 else "COUNTEROFFER"
    sender = COMPRADOR if turn % 2 else VENDEDOR
    base = sobre(tipo, turn, sender)
    o = {"offer": oferta()}

    def sin(campo: str) -> dict[str, Any]:
        return {k: v for k, v in base.items() if k != campo}

    return [
        # AC-01-04 (R-02)
        ({**base, "turn": str(turn)}, o, tipo, oferta(),
         [("WRONG_TYPE", "envelope.turn", str(turn), turn, "R-02")]),
        # AC-01-31 (R-02): numérico distinto, o ausente
        ({**base, "turn": turn + 5}, o, tipo, oferta(),
         [("STATE_MISMATCH", "envelope.turn", turn + 5, turn, "R-02")]),
        (sin("turn"), o, tipo, oferta(),
         [("MISSING_FIELD", "envelope.turn", None, turn, "R-02")]),
        # D-136: una cadena con signo se convierte y después se compara con el estado
        ({**base, "turn": "-5"}, o, tipo, oferta(),
         [("WRONG_TYPE", "envelope.turn", "-5", turn, "R-02")]),
        # AC-01-05 (R-01, R-04)
        ({**base, "sessionId": "otra"}, o, tipo, oferta(),
         [("STATE_MISMATCH", "envelope.sessionId", "otra", SESION, "R-01")]),
        (sin("sessionId"), o, tipo, oferta(),
         [("MISSING_FIELD", "envelope.sessionId", None, SESION, "R-01")]),
        ({**base, "sender": "otro"}, o, tipo, oferta(),
         [("STATE_MISMATCH", "envelope.sender", "otro", sender, "R-04")]),
        (sin("sender"), o, tipo, oferta(),
         [("MISSING_FIELD", "envelope.sender", None, sender, "R-04")]),
        # AC-01-06 (R-03)
        ({**base, "type": tipo.lower()}, o, tipo, oferta(),
         [("INVALID_FORMAT", "envelope.type", tipo.lower(), tipo, "R-03")]),
        # AC-01-08 (R-10)
        (base, {"offer": oferta(unitPrice="12,50 €")}, tipo, oferta(),
         [("INVALID_FORMAT", "body.offer.unitPrice", "12,50 €", Decimal("12.50"), "R-10")]),
        # AC-01-09 (R-09)
        (base, {"offer": oferta(productId=None, unit="g")}, tipo, oferta(),
         [("MISSING_FIELD", "body.offer.productId", None, "p1", "R-09"),
          ("STATE_MISMATCH", "body.offer.unit", "g", "kg", "R-09")]),
        # AC-01-32 (R-09)
        (base, {"offer": oferta(currency="eur")}, tipo, oferta(),
         [("INVALID_FORMAT", "body.offer.currency", "eur", "EUR", "R-09")]),
        # AC-01-10 (R-05)
        ({**base, "extra": 1}, {"offer": oferta(total=125), "nota": "x"}, tipo, oferta(),
         [("UNKNOWN_FIELD", "envelope.extra", 1, None, "R-05"),
          ("UNKNOWN_FIELD", "body.nota", "x", None, "R-05"),
          ("UNKNOWN_FIELD", "body.offer.total", 125, None, "R-05")]),
        # AC-01-33 (R-11)
        (base, {"offer": oferta(quantity="10")}, tipo, oferta(),
         [("WRONG_TYPE", "body.offer.quantity", "10", 10, "R-11")]),
        # AC-01-34 (R-12)
        (base, {"offer": oferta(deliveryDays="30", paymentDays="+60")}, tipo, oferta(),
         [("WRONG_TYPE", "body.offer.deliveryDays", "30", 30, "R-12"),
          ("WRONG_TYPE", "body.offer.paymentDays", "+60", 60, "R-12")]),
    ]  # fmt: skip


def coerciones_de(acto: Any) -> list[tuple[Any, ...]]:
    return [
        (c.code, c.field, c.original, c.corregido, c.regla) for c in acto.coerciones
    ]


@pytest.mark.parametrize("turn", [1, 2])
@pytest.mark.parametrize("caso", range(len(corregibles(1))))
def test_ac_01_04_a_10_y_31_a_34_tolerante_corrige_y_registra(
    turn: int, caso: int
) -> None:
    """AC-01-04 a AC-01-10, AC-01-31 a AC-01-34 y, en el turno 2, AC-03-15."""
    envelope, cuerpo, tipo, o, coerciones = corregibles(turn)[caso]
    acto = validar_en(task(cuerpo, envelope), turn, tolerante=True)
    assert acto.fallos == []
    assert (acto.tipo, acto.oferta) == (tipo, o)
    assert coerciones_de(acto) == coerciones


@pytest.mark.parametrize("turn", [1, 2])
@pytest.mark.parametrize("caso", range(len(corregibles(1))))
def test_ac_01_11_estricto_reintenta_sin_corregir(turn: int, caso: int) -> None:
    """AC-01-11 y, en el turno 2, AC-03-15: los mismos fallos, sin acto ni coerciones."""
    envelope, cuerpo, _, _, coerciones = corregibles(turn)[caso]
    acto = validar_en(task(cuerpo, envelope), turn, tolerante=False)
    assert acto.tipo is None
    assert acto.coerciones == []
    assert acto.fallos == [Fallo(c[0], c[1]) for c in coerciones]


def test_ac_01_07_tolerante_counteroffer_en_turno_1_pasa_a_propose() -> None:
    """AC-01-07 (R-07, D-44)."""
    acto = validar_en(task({"offer": oferta()}, sobre("COUNTEROFFER")), 1, True)
    assert (acto.fallos, acto.tipo) == ([], "PROPOSE")
    assert coerciones_de(acto) == [
        ("ACT_NOT_ALLOWED", "envelope.type", "COUNTEROFFER", "PROPOSE", "R-07")
    ]


def test_ac_03_08_tolerante_propose_en_turno_2_pasa_a_counteroffer() -> None:
    """AC-03-08 (R-07). R-03 y R-07 sobre el mismo campo dejan dos coerciones."""
    t = task({"offer": oferta()}, sobre("propose", 2, VENDEDOR))
    acto = validar_en(t, 2, True)
    assert (acto.fallos, acto.tipo) == ([], "COUNTEROFFER")
    assert coerciones_de(acto) == [
        ("INVALID_FORMAT", "envelope.type", "propose", "PROPOSE", "R-03"),
        ("ACT_NOT_ALLOWED", "envelope.type", "PROPOSE", "COUNTEROFFER", "R-07"),
    ]


@pytest.mark.parametrize(
    ("tipo", "turn"), [("PROPOSE", 1), ("COUNTEROFFER", 2), ("ACCEPT", 2)]
)
def test_ac_01_28_y_ac_03_10_cuerpo_reason_pasa_a_withdraw(
    tipo: str, turn: int
) -> None:
    """AC-01-28, AC-03-10 (R-06): nunca se acepta como `ACCEPT` descartando `reason`."""
    sender = COMPRADOR if turn % 2 else VENDEDOR
    acto = validar_en(task({"reason": "caro"}, sobre(tipo, turn, sender)), turn, True)
    assert (acto.fallos, acto.tipo, acto.reason) == ([], "WITHDRAW", "caro")
    assert coerciones_de(acto) == [
        ("ACT_BODY_MISMATCH", "envelope.type", tipo, "WITHDRAW", "R-06")
    ]


@pytest.mark.parametrize(
    "o",
    [
        oferta(unitPrice="12,50 €"),  # AC-03-09: precio textual normalizable
        oferta(productId=None, extra=1),  # D-138: R-05 y R-09 también
        oferta(),
    ],
)
def test_ac_03_09_accept_con_la_oferta_vigente_descarta_la_oferta(o: Any) -> None:
    """AC-03-09 (R-08, D-73, D-138): una sola coerción, con la oferta recibida."""
    t = task({"offer": o}, sobre("ACCEPT", 2, VENDEDOR))
    acto = validar_en(t, 2, True, VIGENTE)
    assert (acto.fallos, acto.tipo, acto.oferta) == ([], "ACCEPT", None)
    assert coerciones_de(acto) == [("ACT_BODY_MISMATCH", "body.offer", o, None, "R-08")]


@pytest.mark.parametrize(
    "o",
    [
        oferta(unitPrice=Decimal("13.00")),  # distinta de la vigente
        oferta(quantity=0),  # D-138: la normalización falla (R-13)
        oferta(unitPrice="12,555 €"),
    ],
)
def test_r_14_accept_con_otra_oferta_no_se_corrige(o: Any) -> None:
    """R-14, D-138."""
    t = task({"offer": o}, sobre("ACCEPT", 2, VENDEDOR))
    acto = validar_en(t, 2, True, VIGENTE)
    assert acto.tipo is None
    assert acto.fallos == [Fallo("ACT_BODY_MISMATCH", "body.offer")]


@pytest.mark.parametrize(
    ("cuerpo", "tipo", "turn", "fallo"),
    [
        ({"offer": oferta()}, "PROPOSE", 2, Fallo("ACT_NOT_ALLOWED", "envelope.type")),
        ({"offer": oferta()}, "ACCEPT", 2, Fallo("ACT_BODY_MISMATCH", "body.offer")),
        ({"reason": "x"}, "ACCEPT", 2, Fallo("ACT_BODY_MISMATCH", "envelope.type")),
    ],
)
def test_ac_03_14_estricto_reintenta_los_casos_de_03_08_a_03_10(
    cuerpo: Any, tipo: str, turn: int, fallo: Fallo
) -> None:
    acto = validar_en(task(cuerpo, sobre(tipo, turn, VENDEDOR)), turn, False, VIGENTE)
    assert (acto.tipo, acto.fallos, acto.coerciones) == (None, [fallo], [])


@pytest.mark.parametrize("tolerante", [True, False])
@pytest.mark.parametrize(
    ("envelope", "cuerpo", "fallo"),
    [
        # AC-01-35 (R-17)
        ({k: v for k, v in sobre().items() if k != "type"}, {"offer": oferta()},
         Fallo("MISSING_FIELD", "envelope.type")),
        (sobre("proponer"), {"offer": oferta()}, Fallo("UNKNOWN_VALUE", "envelope.type")),
        # AC-01-30 (R-15)
        (sobre("WITHDRAW"), {"reason": 3}, Fallo("WRONG_TYPE", "body.reason")),
        # R-16
        (sobre("ACCEPT"), {}, Fallo("ACT_NOT_ALLOWED", "envelope.type")),
        (sobre(), {}, Fallo("ACT_BODY_MISMATCH", "body")),
        # R-13
        (sobre(), {"offer": oferta(quantity=Decimal("10.5"))},
         Fallo("PRECISION_EXCEEDED", "body.offer.quantity")),
    ],
)  # fmt: skip
def test_no_corregibles_reintentan_en_los_dos_modos(
    envelope: Any, cuerpo: Any, fallo: Fallo, tolerante: bool
) -> None:
    """AC-01-30, AC-01-35 y R-13 a R-17 (`autocorreccion.md`, «Reglas no corregibles»)."""
    acto = validar_en(task(cuerpo, envelope), 1, tolerante)
    assert (acto.tipo, acto.fallos) == (None, [fallo])


@pytest.mark.parametrize(
    ("campo", "valor", "tolerante", "estricto"),
    [
        # D-136: no son cadenas numéricas
        ("quantity", "10.0", "WRONG_TYPE", "WRONG_TYPE"),
        ("quantity", " 10 ", "WRONG_TYPE", "WRONG_TYPE"),
        ("deliveryDays", "1e3", "WRONG_TYPE", "WRONG_TYPE"),
        ("quantity", "١٠", "WRONG_TYPE", "WRONG_TYPE"),  # solo dígitos ASCII
        ("quantity", "9" * 4300, "OUT_OF_RANGE", "WRONG_TYPE"),  # D-133
        # D-137: el valor convertido incumple R-13
        ("quantity", "0", "OUT_OF_RANGE", "WRONG_TYPE"),
        ("paymentDays", "-5", "OUT_OF_RANGE", "WRONG_TYPE"),
        ("unitPrice", "12,555 €", "PRECISION_EXCEEDED", "INVALID_FORMAT"),
        ("unitPrice", "0,00 €", "OUT_OF_RANGE", "INVALID_FORMAT"),
    ],
)
def test_d_136_y_d_137_un_fallo_por_ruta(
    campo: str, valor: str, tolerante: str, estricto: str
) -> None:
    t = task({"offer": oferta(**{campo: valor})}, sobre())
    for modo, codigo in ((True, tolerante), (False, estricto)):
        acto = validar_en(t, 1, modo)
        assert (acto.tipo, acto.fallos) == (
            None,
            [Fallo(codigo, f"body.offer.{campo}")],
        )


@pytest.mark.parametrize("tolerante", [False, True])
def test_d_143_precio_con_digitos_no_ascii_no_se_corrige(tolerante: bool) -> None:
    """D-143: «١٢,٥٠ €» es `INVALID_FORMAT` no corregible en los dos modos."""
    t = task({"offer": oferta(unitPrice="١٢,٥٠ €")}, sobre())
    acto = validar_en(t, 1, tolerante)
    assert acto.fallos == [Fallo("INVALID_FORMAT", "body.offer.unitPrice")]
    assert acto.coerciones == []


@pytest.mark.parametrize("campo", ["deliveryDays", "paymentDays"])
def test_d_133_cero_con_exponente_grande_vale_cero(campo: str) -> None:
    """D-133 cuenta cifras enteras: 0E+5000 es 0, que no tiene ninguna de más."""
    acto = validar(task({"offer": oferta(**{campo: leer("0E+5000")})}, sobre()))
    assert acto.fallos == []
    assert acto.oferta is not None and acto.oferta[campo] == 0


def test_d_133_turn_textual_de_4300_cifras_no_se_corrige() -> None:
    acto = validar_en(task({"offer": oferta()}, sobre(turn="1" * 4300)), 1, True)
    assert acto.fallos == [Fallo("OUT_OF_RANGE", "envelope.turn")]


def test_tolerante_con_un_fallo_no_corregible_no_corrige_nada() -> None:
    """`autocorreccion.md`, «Lo común»: se registran todos los fallos y se reintenta."""
    t = task({"offer": oferta(quantity=0, currency="eur")}, sobre("propose"))
    acto = validar_en(t, 1, True)
    assert (acto.tipo, acto.coerciones) == (None, [])
    assert acto.fallos == [
        Fallo("INVALID_FORMAT", "envelope.type"),
        Fallo("INVALID_FORMAT", "body.offer.currency"),
        Fallo("OUT_OF_RANGE", "body.offer.quantity"),
    ]


def test_d_132_tolerante_entero_con_decimal_nulo_sin_coercion() -> None:
    """AC-01-33: 10.0 vale 10 en los dos modos, sin coerción."""
    acto = validar_en(task({"offer": oferta(quantity=leer("10.0"))}, sobre()), 1, True)
    assert (acto.fallos, acto.coerciones, acto.oferta) == ([], [], oferta())


def test_el_valor_original_se_puede_guardar() -> None:
    """Sin NUL ni sustitutos sueltos: PostgreSQL no los admite en `jsonb`."""
    t = task({"offer": oferta(unit="k\x00g\ud800")}, sobre())
    [coercion] = validar_en(t, 1, True).coerciones
    assert coercion.original == "kg?"


def test_d_142_estricto_r_03_y_r_07_en_el_mismo_campo_dejan_dos_fallos() -> None:
    """D-142: «propose» en el turno 2 incumple R-03 y R-07; los dos van a `retryReason`."""
    t = task({"offer": oferta()}, sobre("propose", 2, VENDEDOR))
    assert fallos(t, turn=2, sender=VENDEDOR) == [
        Fallo("INVALID_FORMAT", "envelope.type"),
        Fallo("ACT_NOT_ALLOWED", "envelope.type"),
    ]
