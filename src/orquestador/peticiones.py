"""Validación de las peticiones del comprador: forma, sobre, cuerpo y configuración.

Implementa los pasos 1 y 3 a 5 de CU-04 (D-89 a D-93, D-101 a D-103, D-128, D-129).
Es una función pura: no consulta la base de datos ni la red. Lo que necesita de fuera
(identidad autenticada y orígenes permitidos) llega como parámetro.
"""

import string
from dataclasses import dataclass, field
from typing import Any

import httpx
from a2a.types.a2a_pb2 import Message
from google.protobuf.json_format import MessageToDict

URI_EXTENSION = "urn:tfm:negociacion:v1"  # D-27
MEDIA_PETICION = "application/vnd.tfm.negociacion.peticion+json"  # D-92
MEDIA_RESULTADO = "application/vnd.tfm.negociacion.resultado+json"  # D-92

OPEN_ROUND = "OPEN_ROUND"
RESOLVE_HOLDS = "RESOLVE_HOLDS"
TIPOS_PETICION = {OPEN_ROUND, RESOLVE_HOLDS}
# D-141: los UUID de las peticiones se comparan sin distinguir mayúsculas, solo las ASCII.
MINUSCULAS = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)

# D-91: por campo, valor por defecto y mínimo (`maquina-estados.md` §5).
PARAMETROS_NUMERICOS = {
    "maxRetries": (2, 0),
    "turnTimeoutSeconds": (60, 1),
    "pollIntervalSeconds": (1, 1),
    "maxTurns": (10, 2),
    "holdTimeoutSeconds": (1800, 1),
}
CAMPOS_CONFIG = {
    "fixedTerms",
    "parties",
    "openingPartyId",
    "validationMode",
    *PARAMETROS_NUMERICOS,
}

# D-36: códigos de divisa vigentes de ISO 4217.
ISO_4217 = frozenset(
    """AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BOV BRL BSD
    BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUC CUP CVE CZK DJF DKK DOP DZD
    EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR
    ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD
    MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR
    PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB
    TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV WST XAD XAF
    XAG XAU XBA XBB XBC XBD XCD XCG XDR XOF XPD XPF XPT XSU XTS XUA XXX YER ZAR ZMW ZWG""".split()  # noqa: SIM905
)

Origen = tuple[str, str, int | None]


@dataclass(frozen=True)
class Fallo:
    """Un fallo de una petición: código del catálogo y ruta del campo (D-50, D-89)."""

    code: str
    field: str


@dataclass(frozen=True)
class SesionPedida:
    """Una entrada de `sessions`, con la configuración en sus valores efectivos (D-91)."""

    item_id: str
    config: dict[str, Any]


@dataclass(frozen=True)
class PeticionValidada:
    """Resultado de validar. `tipo` y `sender` solo llevan valor si se pudieron leer (D-103)."""

    tipo: str | None
    sender: str | None
    fallos: list[Fallo] = field(default_factory=list)
    sesiones: list[SesionPedida] = field(default_factory=list)
    # `request_id` solo si no tiene fallos ni los tiene `sender` (D-117, D-134); sin
    # comprobar aún contra la base de datos. En las listas de RESOLVE_HOLDS, None marca un
    # elemento que no es cadena.
    request_id: str | None = None
    # OPEN_ROUND: el `itemId` de cada entrada de `sessions` por posición, o None si no se
    # pudo leer; para `ROUND_CONFLICT` en su ruta (D-100, D-105).
    items: list[str | None] = field(default_factory=list)
    confirm: list[str | None] = field(default_factory=list)
    release: list[str | None] = field(default_factory=list)


def origen(url: str) -> Origen | None:
    """Esquema, host y puerto de una URL, o None si no se puede interpretar (D-129).

    Usa el mismo intérprete que hará la petición, para que la comprobación y el GET no
    puedan discrepar sobre cuál es el host.
    """
    try:
        u = httpx.URL(url)
    except httpx.InvalidURL:
        return None
    # httpx solo omite el puerto por defecto si el esquema llega en minúsculas.
    return (u.scheme, u.host, u.port or {"http": 80, "https": 443}.get(u.scheme))


def validar_peticion(
    mensaje: Message,
    extensiones: set[str],
    identidad: str,
    origenes: frozenset[Origen],
) -> PeticionValidada:
    """Valida un Message dirigido al orquestador y recoge todos sus fallos (D-101)."""
    metadatos = MessageToDict(mensaje.metadata)
    sobre = metadatos.get(URI_EXTENSION)
    tipo: str | None = None
    sender: str | None = None
    if isinstance(sobre, dict):
        if isinstance(sobre.get("type"), str) and sobre["type"] in TIPOS_PETICION:
            tipo = sobre["type"]
        if isinstance(sobre.get("sender"), str):
            sender = sobre["sender"]

    if not _tiene_forma_de_peticion(mensaje, extensiones, sobre):
        return PeticionValidada(tipo, sender, [Fallo("INVALID_MESSAGE", "message")])

    fallos: set[Fallo] = set()
    _validar_sobre(sobre, sender, identidad, fallos)
    cuerpo = MessageToDict(mensaje.parts[0].data)
    if tipo == RESOLVE_HOLDS:
        request_id, confirm, release = _validar_resolucion(
            cuerpo, sender, identidad, fallos
        )
        return PeticionValidada(
            tipo,
            sender,
            sorted(fallos, key=clave_de_ruta),
            request_id=request_id,
            confirm=confirm,
            release=release,
        )
    if tipo == OPEN_ROUND:
        sesiones, request_id, items = _validar_cuerpo(
            cuerpo, sender, identidad, origenes, fallos
        )
        return PeticionValidada(
            tipo,
            sender,
            sorted(fallos, key=clave_de_ruta),
            sesiones,
            request_id=request_id,
            items=items,
        )
    return PeticionValidada(tipo, sender, sorted(fallos, key=clave_de_ruta))


def _tiene_forma_de_peticion(
    mensaje: Message, extensiones: set[str], sobre: Any
) -> bool:
    """D-103: cabecera, URI en `extensions`, sobre y una sola Part `data` de petición."""
    return (
        URI_EXTENSION in extensiones
        and URI_EXTENSION in mensaje.extensions
        and isinstance(sobre, dict)
        and len(mensaje.parts) == 1
        and mensaje.parts[0].WhichOneof("content") == "data"
        and mensaje.parts[0].media_type == MEDIA_PETICION
    )


def clave_de_ruta(fallo: Fallo) -> tuple[tuple[int, int, str], ...]:
    """Orden por ruta (D-101), con los índices como números: 2 va antes que 10."""
    return tuple(
        (0, int(parte), "") if parte.isdigit() else (1, 0, parte)
        for parte in fallo.field.split(".")
    )


def _entero(valor: Any) -> int | None:
    """A2A transporta los números como double: 2.0 es 2, y 2.5 o un booleano no son enteros."""
    if isinstance(valor, float) and valor.is_integer():
        return int(valor)
    return None


def _texto(
    objeto: dict[str, Any], campo: str, ruta: str, fallos: set[Fallo]
) -> str | None:
    """Lee un campo de cadena obligatorio; si no lo es, anota el fallo estructural."""
    if campo not in objeto:
        fallos.add(Fallo("MISSING_FIELD", f"{ruta}.{campo}"))
        return None
    if not isinstance(objeto[campo], str):
        fallos.add(Fallo("WRONG_TYPE", f"{ruta}.{campo}"))
        return None
    return objeto[campo]


def _campos_no_definidos(
    objeto: dict[str, Any], permitidos: set[str], ruta: str, fallos: set[Fallo]
) -> None:
    """D-34, D-89: en una petición, un campo no definido la rechaza."""
    for campo in objeto.keys() - permitidos:
        fallos.add(Fallo("UNKNOWN_FIELD", f"{ruta}.{campo}"))


def _validar_sobre(
    sobre: dict[str, Any],
    sender: str | None,
    identidad: str,
    fallos: set[Fallo],
) -> None:
    """D-93: `type` y `sender`, sin `sessionId` ni `turn`. D-128: `sender` es la identidad;
    en `RESOLVE_HOLDS` lo comprueba `_validar_resolucion` (D-113)."""
    _campos_no_definidos(sobre, {"type", "sender"}, "envelope", fallos)
    tipo = _texto(sobre, "type", "envelope", fallos)
    if tipo is not None and tipo not in TIPOS_PETICION:
        fallos.add(Fallo("UNKNOWN_VALUE", "envelope.type"))
    _texto(sobre, "sender", "envelope", fallos)
    if tipo != RESOLVE_HOLDS and sender is not None and sender != identidad:
        fallos.add(Fallo("NOT_AUTHORIZED", "envelope.sender"))


def _validar_resolucion(
    cuerpo: Any, sender: str | None, identidad: str, fallos: set[Fallo]
) -> tuple[str | None, list[str | None], list[str | None]]:
    """Cuerpo de `RESOLVE_HOLDS` (D-88, D-92) e `INVALID_REQUEST` (D-114, D-116).

    Devuelve el `requestId` solo si no tiene fallos (D-117) y `sender` tampoco (D-134). Un
    `sender` que no es la identidad da `UNKNOWN_REQUEST`, nunca `NOT_AUTHORIZED` (D-113,
    D-128); uno que falta o no es cadena no da nada más que su fallo (D-134).
    """
    if not isinstance(cuerpo, dict):
        fallos.add(Fallo("WRONG_TYPE", "body"))
        return None, [], []
    _campos_no_definidos(cuerpo, {"requestId", "confirm", "release"}, "body", fallos)
    request_id = _texto(cuerpo, "requestId", "body", fallos)
    if request_id is not None:
        request_id = request_id.translate(MINUSCULAS)  # D-141
    if request_id is not None and sender != identidad:
        if sender is not None:
            fallos.add(Fallo("UNKNOWN_REQUEST", "body.requestId"))
        request_id = None

    listas: dict[str, list[str | None]] = {}
    for nombre in ("confirm", "release"):
        if nombre not in cuerpo:
            fallos.add(Fallo("MISSING_FIELD", f"body.{nombre}"))
        elif not isinstance(cuerpo[nombre], list):
            fallos.add(Fallo("WRONG_TYPE", f"body.{nombre}"))
        else:
            listas[nombre] = []
            for i, valor in enumerate(cuerpo[nombre]):
                if isinstance(valor, str):
                    listas[nombre].append(valor.translate(MINUSCULAS))  # D-141
                else:
                    listas[nombre].append(None)
                    fallos.add(Fallo("WRONG_TYPE", f"body.{nombre}.{i}"))
    confirm = listas.get("confirm", [])
    release = listas.get("release", [])

    if len(listas) == 2 and not confirm and not release:
        fallos.add(Fallo("INVALID_REQUEST", "body"))
    # D-116: en las dos listas, todas sus apariciones; si no, D-114: las posteriores.
    en_las_dos = (set(confirm) & set(release)) - {None}
    for nombre, lista in (("confirm", confirm), ("release", release)):
        vistos: set[str] = set()
        for i, valor in enumerate(lista):
            if valor is None:
                continue
            if valor in en_las_dos or valor in vistos:
                fallos.add(Fallo("INVALID_REQUEST", f"body.{nombre}.{i}"))
            vistos.add(valor)
    return request_id, confirm, release


def _validar_cuerpo(
    cuerpo: Any,
    sender: str | None,
    identidad: str,
    origenes: frozenset[Origen],
    fallos: set[Fallo],
) -> tuple[list[SesionPedida], str | None, list[str | None]]:
    """Cuerpo de `OPEN_ROUND` (D-88, D-92) y restricciones entre sesiones (D-102)."""
    if not isinstance(cuerpo, dict):
        fallos.add(Fallo("WRONG_TYPE", "body"))
        return [], None, []
    _campos_no_definidos(cuerpo, {"requestId", "sessions"}, "body", fallos)
    # Ronda ≥ 2: el `requestId` se comprueba contra la base de datos (CU-04 paso 4), solo si
    # `sender` no tiene fallo (D-134, D-128).
    request_id: str | None = None
    if "requestId" in cuerpo:
        request_id = _texto(cuerpo, "requestId", "body", fallos)
        if sender != identidad:
            request_id = None
        elif request_id is not None:
            request_id = request_id.translate(MINUSCULAS)  # D-141

    if "sessions" not in cuerpo:
        fallos.add(Fallo("MISSING_FIELD", "body.sessions"))
        return [], request_id, []
    entradas = cuerpo["sessions"]
    if not isinstance(entradas, list):
        fallos.add(Fallo("WRONG_TYPE", "body.sessions"))
        return [], request_id, []
    if not entradas:
        fallos.add(Fallo("INVALID_CONFIG", "body.sessions"))
        return [], request_id, []

    sesiones: list[SesionPedida] = []
    items: set[str] = set()
    por_posicion: list[str | None] = []
    compradores: list[tuple[str, str]] = []
    for i, entrada in enumerate(entradas):
        ruta = f"body.sessions.{i}"
        if not isinstance(entrada, dict):
            fallos.add(Fallo("WRONG_TYPE", ruta))
            por_posicion.append(None)
            continue
        _campos_no_definidos(entrada, {"itemId", "config"}, ruta, fallos)
        item_id = _texto(entrada, "itemId", ruta, fallos)
        por_posicion.append(item_id)
        if item_id in items:
            fallos.add(Fallo("INVALID_CONFIG", f"{ruta}.itemId"))
        elif item_id is not None:
            items.add(item_id)
        if "config" not in entrada:
            fallos.add(Fallo("MISSING_FIELD", f"{ruta}.config"))
            continue
        efectiva = _validar_config(
            entrada["config"], f"{ruta}.config", origenes, compradores, fallos
        )
        if item_id is not None and efectiva is not None:
            sesiones.append(SesionPedida(item_id, efectiva))

    if compradores:
        primero = compradores[0][1]
        distintos = [ruta for ruta, party in compradores if party != primero]
        for ruta in distintos:
            fallos.add(Fallo("INVALID_CONFIG", ruta))
        if not distintos and sender is not None and primero != sender:
            fallos.add(Fallo("NOT_AUTHORIZED", "envelope.sender"))  # D-102
    return sesiones, request_id, por_posicion


def _validar_config(
    config: Any,
    ruta: str,
    origenes: frozenset[Origen],
    compradores: list[tuple[str, str]],
    fallos: set[Fallo],
) -> dict[str, Any] | None:
    """Configuración de una sesión (`configuracion-sesion.md`, D-90, D-91).

    Devuelve los valores efectivos y añade a `compradores` la ruta y el `partyId` del `BUYER`.
    """
    if not isinstance(config, dict):
        fallos.add(Fallo("WRONG_TYPE", ruta))
        return None
    _campos_no_definidos(config, CAMPOS_CONFIG, ruta, fallos)
    _validar_terminos(config, ruta, fallos)
    ids = _validar_partes(config, ruta, origenes, compradores, fallos)

    apertura = _texto(config, "openingPartyId", ruta, fallos)
    if apertura is not None and ids is not None and apertura not in ids:
        fallos.add(Fallo("INVALID_CONFIG", f"{ruta}.openingPartyId"))

    modo = _texto(config, "validationMode", ruta, fallos)
    if modo is not None and modo not in ("STRICT", "TOLERANT"):  # D-11
        fallos.add(Fallo("UNKNOWN_VALUE", f"{ruta}.validationMode"))

    efectiva = {
        k: config[k] for k in CAMPOS_CONFIG - PARAMETROS_NUMERICOS.keys() if k in config
    }
    for campo, (defecto, minimo) in PARAMETROS_NUMERICOS.items():
        if campo not in config:
            efectiva[campo] = defecto
            continue
        numero = _entero(config[campo])
        if numero is None:
            fallos.add(Fallo("WRONG_TYPE", f"{ruta}.{campo}"))
        elif numero < minimo:
            fallos.add(Fallo("INVALID_CONFIG", f"{ruta}.{campo}"))
        else:
            efectiva[campo] = numero

    # D-59, D-91: sobre los valores efectivos, solo si los dos son válidos.
    sondeo = efectiva.get("pollIntervalSeconds")
    turno = efectiva.get("turnTimeoutSeconds")
    if sondeo is not None and turno is not None and sondeo >= turno:
        fallos.add(Fallo("INVALID_CONFIG", f"{ruta}.pollIntervalSeconds"))
    return efectiva


def _validar_terminos(config: dict[str, Any], ruta: str, fallos: set[Fallo]) -> None:
    """D-36, D-90: `fixedTerms`, con `productId` y `unit` no vacíos y divisa ISO 4217."""
    if "fixedTerms" not in config:
        fallos.add(Fallo("MISSING_FIELD", f"{ruta}.fixedTerms"))
        return
    terminos = config["fixedTerms"]
    ruta_terminos = f"{ruta}.fixedTerms"
    if not isinstance(terminos, dict):
        fallos.add(Fallo("WRONG_TYPE", ruta_terminos))
        return
    _campos_no_definidos(
        terminos, {"productId", "unit", "currency"}, ruta_terminos, fallos
    )
    for campo in ("productId", "unit"):
        if _texto(terminos, campo, ruta_terminos, fallos) == "":
            fallos.add(Fallo("INVALID_CONFIG", f"{ruta_terminos}.{campo}"))
    divisa = _texto(terminos, "currency", ruta_terminos, fallos)
    if divisa is not None and divisa not in ISO_4217:
        fallos.add(Fallo("INVALID_CONFIG", f"{ruta_terminos}.currency"))


def _validar_partes(
    config: dict[str, Any],
    ruta: str,
    origenes: frozenset[Origen],
    compradores: list[tuple[str, str]],
    fallos: set[Fallo],
) -> list[str] | None:
    """D-30, D-41, D-90, D-129. Devuelve los `partyId`, o None si alguno no se pudo leer."""
    ruta_partes = f"{ruta}.parties"
    if "parties" not in config:
        fallos.add(Fallo("MISSING_FIELD", ruta_partes))
        return None
    partes = config["parties"]
    if not isinstance(partes, list):
        fallos.add(Fallo("WRONG_TYPE", ruta_partes))
        return None

    ids: list[str] | None = []
    papeles: list[str] | None = []
    comprador: tuple[str, str] | None = None
    for j, parte in enumerate(partes):
        ruta_parte = f"{ruta_partes}.{j}"
        if not isinstance(parte, dict):
            fallos.add(Fallo("WRONG_TYPE", ruta_parte))
            ids = papeles = None
            continue
        _campos_no_definidos(
            parte, {"partyId", "role", "agentCardUrl"}, ruta_parte, fallos
        )
        party_id = _texto(parte, "partyId", ruta_parte, fallos)
        papel = _texto(parte, "role", ruta_parte, fallos)
        url = _texto(parte, "agentCardUrl", ruta_parte, fallos)
        if url is not None and origen(url) not in origenes:
            fallos.add(Fallo("INVALID_CONFIG", f"{ruta_parte}.agentCardUrl"))
        if papel is not None and papel not in ("BUYER", "SELLER"):
            fallos.add(Fallo("UNKNOWN_VALUE", f"{ruta_parte}.role"))
            papel = None
        if party_id is None or ids is None:
            ids = None
        else:
            ids.append(party_id)
        if papel is None or papeles is None:
            papeles = None
        else:
            papeles.append(papel)
        if papel == "BUYER" and party_id is not None and comprador is None:
            comprador = (f"{ruta_parte}.partyId", party_id)

    if comprador is not None:
        compradores.append(comprador)
    if (
        len(partes) != 2
        or (ids is not None and len(set(ids)) != 2)
        or (papeles is not None and set(papeles) != {"BUYER", "SELLER"})
    ):
        fallos.add(Fallo("INVALID_CONFIG", ruta_partes))
    return ids
