"""Validación y autocorrección de un acto: pasos 6 a 9 de CU-01 y CU-03 (D-23, D-26, D-34, D-72).

Detecta todos los fallos y, de los corregibles (R-01 a R-12 de `autocorreccion.md`), anota la
corrección. En `STRICT` no se corrige nada (D-11). En `TOLERANT`, si todos los fallos del intento
son corregibles, el acto sigue con las correcciones aplicadas y cada una queda como coerción.
La Task llega como JSON con los números exactos: los enteros como `int` y el resto como
`Decimal` (D-37, D-130); un `Decimal` con parte decimal nula vale como entero (D-132). Es una
función pura, sin base de datos ni red.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from orquestador.peticiones import URI_EXTENSION, Fallo

MEDIA_ACTO = "application/vnd.tfm.negociacion.acto+json"  # D-19
ACTOS = ("PROPOSE", "COUNTEROFFER", "ACCEPT", "WITHDRAW")  # D-32
CON_OFERTA = ("PROPOSE", "COUNTEROFFER")
CAMPOS_SOBRE = ("sessionId", "turn", "type", "sender")
CAMPOS_CUERPO = ("offer", "reason")
TERMINOS_FIJOS = ("productId", "unit", "currency")  # D-36
DIAS = ("deliveryDays", "paymentDays")
CAMPOS_OFERTA = (*TERMINOS_FIJOS, "quantity", "unitPrice", *DIAS)
ENTEROS = ("quantity", *DIAS)  # D-132
# R-10: precio en forma textual que se podría normalizar, y lo que se quita al normalizarlo.
PRECIO_TEXTUAL = re.compile(r"[\s€$£]*\d+(?:[.,]\d+)?[\s€$£]*")
ADORNOS_PRECIO = re.compile(r"[\s€$£]")
# D-136: cadena numérica de R-02, R-11 y R-12.
CADENA_NUMERICA = re.compile(r"[+-]?[0-9]+")
# Máximo de cifras enteras de `numeric` en PostgreSQL: un precio mayor no se puede guardar.
MAX_CIFRAS_PRECIO = 131072
# D-133: el mismo límite con el que `json` rechaza un entero literal; convertir más agota memoria.
MAX_CIFRAS_ENTERO = 4300


@dataclass(frozen=True)
class Coercion:
    """Una corrección aplicada (`maquina-estados.md` §3, D-123). `regla` es su `R-xx`."""

    code: str
    field: str
    original: Any
    corregido: Any
    regla: str


@dataclass
class _Revision:
    """Fallos en orden de detección y, para cada corregible, su coerción."""

    tolerante: bool
    fallos: list[Fallo] = field(default_factory=list)
    coerciones: list[Coercion] = field(default_factory=list)

    def fallo(
        self,
        code: str,
        ruta: str,
        regla: str | None = None,
        original: Any = None,
        corregido: Any = None,
    ) -> None:
        """Sin `regla`, el fallo no es corregible."""
        self.fallos.append(Fallo(code, ruta))
        if regla is not None:
            self.coerciones.append(
                Coercion(code, ruta, _guardable(original), corregido, regla)
            )

    def corregible(self) -> bool:
        return len(self.coerciones) == len(self.fallos)


@dataclass(frozen=True)
class Acto:
    """Resultado de validar. `tipo` solo lleva valor si el acto se acepta (sin fallos)."""

    tipo: str | None
    oferta: dict[str, Any] | None = None
    reason: str | None = None
    fallos: list[Fallo] = field(default_factory=list)
    coerciones: list[Coercion] = field(default_factory=list)


def texto_seguro(texto: str) -> str:
    """Quita lo que PostgreSQL no puede guardar en texto: NUL y sustitutos sueltos."""
    return texto.encode("utf-8", "replace").decode().replace("\x00", "")


def validar_acto(
    task: dict[str, Any],
    session_id: str,
    turn: int,
    sender: str,
    terminos: dict[str, str],
    oferta_vigente: dict[str, Any] | None = None,
    tolerante: bool = False,
) -> Acto:
    """Fallos en el orden de D-61: Task, sobre, cuerpo y coherencia.

    `autocorreccion.md`, «Lo común»: en `TOLERANT`, si todos son corregibles, el acto
    corregido y sus coerciones; si alguno no lo es, todos los fallos y ninguna coerción.
    """
    parte = _parte_de_acto(task)
    if isinstance(parte, Fallo):
        return Acto(None, fallos=[parte])
    envelope, cuerpo = parte
    r = _Revision(tolerante)
    tipo = _validar_sobre(envelope, session_id, turn, sender, r)
    if tipo is None:  # R-17: sin tipo no hay esquema con el que comparar el cuerpo.
        return Acto(None, fallos=r.fallos)
    if not isinstance(cuerpo, dict):
        return Acto(None, fallos=[*r.fallos, Fallo("ACT_BODY_MISMATCH", "body")])

    # D-72: el encaje, sobre el cuerpo tal como llega; el resto, con el tipo ya corregido.
    coherencia = _Revision(tolerante)
    tipo = _coherencia(cuerpo, tipo, turn, terminos, oferta_vigente, coherencia)
    for campo in cuerpo:
        if campo not in CAMPOS_CUERPO:
            ruta = f"body.{texto_seguro(campo)}"
            r.fallo("UNKNOWN_FIELD", ruta, "R-05", cuerpo[campo], None)
    reason = cuerpo.get("reason")
    if "reason" in cuerpo and not isinstance(reason, str):
        r.fallo("WRONG_TYPE", "body.reason")  # R-15
    oferta = None
    if tipo in CON_OFERTA and "offer" in cuerpo:
        oferta = _validar_oferta(cuerpo["offer"], terminos, r)

    fallos = r.fallos + coherencia.fallos
    if fallos and not (tolerante and r.corregible() and coherencia.corregible()):
        return Acto(None, fallos=fallos)
    return Acto(tipo, oferta, reason, coerciones=r.coerciones + coherencia.coerciones)


def _guardable(valor: Any) -> Any:
    """El valor original sin lo que `jsonb` no admite: NUL y sustitutos sueltos."""
    if isinstance(valor, str):
        return texto_seguro(valor)
    if isinstance(valor, dict):
        return {texto_seguro(k): _guardable(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_guardable(v) for v in valor]
    return valor


def _cadena_numerica(valor: Any) -> str | None:
    """D-136: la cadena, si tiene solo dígitos ASCII con un signo delante como mucho."""
    if isinstance(valor, str) and CADENA_NUMERICA.fullmatch(valor):
        return valor
    return None


def _cifras(texto: str) -> int:
    return len(texto.lstrip("+-"))


def _entero(valor: Any) -> int | None:
    """D-132: un `int`, o un número con parte decimal nula (10.0 vale 10). Nunca bool."""
    if type(valor) is int:
        return valor
    if (
        isinstance(valor, Decimal)
        and valor.is_finite()
        and valor == valor.to_integral_value()
    ):
        return int(valor)
    return None


def _demasiado_grande(valor: Any) -> bool:
    """D-133: 4300 cifras enteras o más. Se mira el exponente, sin convertir a entero.
    Un cero no tiene cifras de más aunque su exponente sea grande (0E+5000 es 0)."""
    return (
        isinstance(valor, Decimal)
        and valor.is_finite()
        and not valor.is_zero()
        and valor.adjusted() + 1 >= MAX_CIFRAS_ENTERO
    )


def _parte_de_acto(task: dict[str, Any]) -> tuple[Any, Any] | Fallo:
    """Paso 6 (D-23): exactamente un Artifact de acto, con exactamente una Part `data`."""
    artifacts = task.get("artifacts")
    de_acto: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for artefacto in artifacts if isinstance(artifacts, list) else []:
        partes = artefacto.get("parts") if isinstance(artefacto, dict) else None
        datos = [p for p in partes or [] if isinstance(p, dict) and "data" in p]
        if any(p.get("mediaType") == MEDIA_ACTO for p in datos):
            de_acto.append((artefacto, datos))
    if not de_acto:
        return Fallo("MISSING_ACT", "task")
    if len(de_acto) > 1 or len(de_acto[0][1]) > 1:
        return Fallo("MULTIPLE_ACTS", "task")
    artefacto, [parte] = de_acto[0]
    metadatos = artefacto.get("metadata")
    envelope = metadatos.get(URI_EXTENSION) if isinstance(metadatos, dict) else None
    return envelope, parte["data"]


def _validar_sobre(
    envelope: Any, session_id: str, turn: int, sender: str, r: _Revision
) -> str | None:
    """Paso 7: R-01 a R-05 y R-17. Devuelve el tipo, normalizado si se puede."""
    sobre = envelope if isinstance(envelope, dict) else {}

    def comprobar(campo: str, esperado: Any, regla: str) -> None:
        ruta = f"envelope.{campo}"
        if campo not in sobre:
            r.fallo("MISSING_FIELD", ruta, regla, None, esperado)
            return
        valor = sobre[campo]
        if campo == "turn" and _demasiado_grande(valor):
            r.fallo("OUT_OF_RANGE", ruta)  # R-02, D-133
        elif campo == "turn" and _entero(valor) is None:
            texto = _cadena_numerica(valor) if r.tolerante else None
            if texto is None:
                r.fallo("WRONG_TYPE", ruta)  # R-02, D-132, D-136
            elif _cifras(texto) >= MAX_CIFRAS_ENTERO:
                r.fallo("OUT_OF_RANGE", ruta)  # D-133, D-136
            else:  # R-02: convertida, y si no coincide, la del estado
                r.fallo("WRONG_TYPE", ruta, regla, valor, esperado)
        elif valor != esperado:
            r.fallo("STATE_MISMATCH", ruta, regla, valor, esperado)

    comprobar("sessionId", session_id, "R-01")
    comprobar("turn", turn, "R-02")
    tipo = None
    valor = sobre.get("type")
    if "type" not in sobre:
        r.fallo("MISSING_FIELD", "envelope.type")  # R-17
    else:
        normalizado = (
            re.sub(r"[\s-]", "", valor).upper() if isinstance(valor, str) else None
        )
        if normalizado not in ACTOS:
            r.fallo("UNKNOWN_VALUE", "envelope.type")  # R-17
        else:
            tipo = normalizado
            if normalizado != valor:
                r.fallo("INVALID_FORMAT", "envelope.type", "R-03", valor, normalizado)
    comprobar("sender", sender, "R-04")
    for campo in sobre:
        if campo not in CAMPOS_SOBRE:
            ruta = f"envelope.{texto_seguro(campo)}"
            r.fallo("UNKNOWN_FIELD", ruta, "R-05", sobre[campo], None)
    return tipo


def _coherencia(
    cuerpo: dict[str, Any],
    tipo: str,
    turn: int,
    terminos: dict[str, str],
    vigente: dict[str, Any] | None,
    r: _Revision,
) -> str:
    """Paso 8 (D-72): encaje del cuerpo tal como llega con el tipo del sobre.

    Devuelve el tipo, corregido por R-06 o R-07 si hace falta.
    """
    con_oferta, con_reason = "offer" in cuerpo, "reason" in cuerpo
    if con_oferta and con_reason:
        r.fallo("ACT_BODY_MISMATCH", "body")  # R-16: ningún acto lleva los dos
        return tipo
    if con_reason and tipo != "WITHDRAW":
        # R-06: `{reason}` solo encaja con `WITHDRAW`.
        r.fallo("ACT_BODY_MISMATCH", "envelope.type", "R-06", tipo, "WITHDRAW")
        return "WITHDRAW"
    if tipo in CON_OFERTA:
        if not con_oferta:
            r.fallo("ACT_BODY_MISMATCH", "body")  # R-16: encaje múltiple
            return tipo
        correcto = "PROPOSE" if turn == 1 else "COUNTEROFFER"
        if tipo != correcto:
            r.fallo("ACT_NOT_ALLOWED", "envelope.type", "R-07", tipo, correcto)
        return correcto
    if con_oferta:
        if (
            tipo == "ACCEPT"
            and r.tolerante
            and _repite(cuerpo["offer"], terminos, vigente)
        ):
            r.fallo("ACT_BODY_MISMATCH", "body.offer", "R-08", cuerpo["offer"], None)
        else:
            r.fallo("ACT_BODY_MISMATCH", "body.offer")  # R-08 en STRICT, R-14
        return tipo
    if tipo == "ACCEPT" and turn == 1:
        r.fallo("ACT_NOT_ALLOWED", "envelope.type")  # R-16
    return tipo


def _repite(
    oferta: Any, terminos: dict[str, str], vigente: dict[str, Any] | None
) -> bool:
    """R-08, D-138: la oferta, con todas las correcciones de la oferta, es la vigente."""
    r = _Revision(tolerante=True)
    normalizada = _validar_oferta(oferta, terminos, r)
    return vigente is not None and r.corregible() and normalizada == vigente


def _validar_oferta(
    oferta: Any, terminos: dict[str, str], r: _Revision
) -> dict[str, Any] | None:
    """Paso 9: tabla «Oferta» de `protocolo.md` (D-39, R-05, R-09 a R-13).

    Devuelve la oferta con las correcciones aplicadas y los enteros como `int` (D-132);
    solo vale si todos los fallos son corregibles.
    """
    if not isinstance(oferta, dict):
        r.fallo("WRONG_TYPE", "body.offer")
        return None
    corregida: dict[str, Any] = {}
    for campo in CAMPOS_OFERTA:
        ruta = f"body.offer.{campo}"
        if campo not in oferta:
            if campo in TERMINOS_FIJOS:
                r.fallo("MISSING_FIELD", ruta, "R-09", None, terminos[campo])
                corregida[campo] = terminos[campo]
            else:
                r.fallo("MISSING_FIELD", ruta)  # R-13: nunca se rellena (D-39)
            continue
        valor = oferta[campo]
        if campo in TERMINOS_FIJOS:
            if valor != terminos[campo]:
                en_mayusculas = (
                    campo == "currency"
                    and isinstance(valor, str)
                    and valor.upper() == terminos[campo]
                )
                codigo = "INVALID_FORMAT" if en_mayusculas else "STATE_MISMATCH"
                r.fallo(codigo, ruta, "R-09", valor, terminos[campo])
            corregida[campo] = terminos[campo]
        elif campo == "unitPrice":
            corregida[campo] = _validar_precio(valor, ruta, r)
        elif (
            campo == "quantity"
            and isinstance(valor, Decimal)
            and valor != valor.to_integral_value()
        ):
            r.fallo("PRECISION_EXCEEDED", ruta)  # R-13: cantidad no entera
        elif _demasiado_grande(valor):
            r.fallo("OUT_OF_RANGE", ruta)  # R-13, D-133
        elif (numero := _entero(valor)) is None:
            corregida[campo] = _entero_textual(campo, valor, ruta, r)
        elif numero < _minimo(campo):
            r.fallo("OUT_OF_RANGE", ruta)  # R-13
        else:
            corregida[campo] = numero
    for campo in oferta:
        if campo not in CAMPOS_OFERTA:
            ruta = f"body.offer.{texto_seguro(campo)}"
            r.fallo("UNKNOWN_FIELD", ruta, "R-05", oferta[campo], None)
    return corregida


def _minimo(campo: str) -> int:
    return 1 if campo == "quantity" else 0  # R-13


def _entero_textual(campo: str, valor: Any, ruta: str, r: _Revision) -> int | None:
    """R-11, R-12: en `TOLERANT`, una cadena numérica se convierte (D-136); si el entero
    incumple R-13, la ruta lleva solo ese fallo (D-137)."""
    texto = _cadena_numerica(valor) if r.tolerante else None
    if texto is None:
        r.fallo("WRONG_TYPE", ruta)  # R-11, R-12, D-132
        return None
    if _cifras(texto) >= MAX_CIFRAS_ENTERO:
        r.fallo("OUT_OF_RANGE", ruta)  # D-133, D-136
        return None
    numero = int(texto)
    if numero < _minimo(campo):
        r.fallo("OUT_OF_RANGE", ruta)  # D-137
        return None
    r.fallo(
        "WRONG_TYPE", ruta, "R-11" if campo == "quantity" else "R-12", valor, numero
    )
    return numero


def _validar_precio(valor: Any, ruta: str, r: _Revision) -> Any:
    """D-37, R-10, R-13. En `TOLERANT`, el precio textual se normaliza; si el resultado
    incumple R-13, la ruta lleva solo ese fallo (D-137)."""
    codigo = _fallo_precio(valor)
    cifras = ADORNOS_PRECIO.sub("", valor) if isinstance(valor, str) else ""
    # D-143: solo con dígitos ASCII; sin adornos, solo quedan cifras y el separador.
    if codigo == "INVALID_FORMAT" and r.tolerante and cifras.isascii():
        normalizado = Decimal(cifras.replace(",", "."))
        codigo_r13 = _fallo_precio(normalizado)
        if codigo_r13:
            r.fallo(codigo_r13, ruta)  # D-137
        else:
            r.fallo("INVALID_FORMAT", ruta, "R-10", valor, normalizado)
        return normalizado
    if codigo:
        r.fallo(codigo, ruta)
    return valor


def _fallo_precio(valor: Any) -> str | None:
    """D-37: decimal exacto, > 0 y con 2 decimales como máximo."""
    if isinstance(valor, str):
        return (
            "INVALID_FORMAT" if PRECIO_TEXTUAL.fullmatch(valor) else "WRONG_TYPE"
        )  # R-10
    if type(valor) not in (int, Decimal):
        return "WRONG_TYPE"
    exacto = Decimal(valor)
    if exacto <= 0 or exacto.adjusted() >= MAX_CIFRAS_PRECIO:
        return "OUT_OF_RANGE"  # R-13
    _, digitos, exponente = exacto.as_tuple()
    cifras = "".join(map(str, digitos))
    ceros_finales = len(cifras) - len(cifras.rstrip("0"))
    if int(exponente) + ceros_finales < -2:
        return "PRECISION_EXCEEDED"  # R-13: exigiría redondear
    return None
