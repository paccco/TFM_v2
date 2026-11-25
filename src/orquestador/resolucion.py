"""Aplicar `RESOLVE_HOLDS`: CU-06."""

from a2a.types.a2a_pb2 import Message

from orquestador.peticiones import PeticionValidada
from orquestador.rondas import Entorno, Recepcion


async def resolver(
    entorno: Entorno, mensaje: Message, validada: PeticionValidada, identidad: str
) -> Recepcion:
    raise NotImplementedError
