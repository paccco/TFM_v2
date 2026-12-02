"""Aviso del acuerdo provisional en `HELD`: CU-05 (D-49, D-85, D-86, D-107, D-108).

Envía `AGREEMENT_HELD` a las partes pendientes con el mismo mecanismo que `SESSION_CLOSE`
(`maquina-estados.md` §4). La sesión sigue en `HELD`; la marca del último envío pendiente
libera el arrendamiento.
"""

from datetime import UTC

from orquestador.caducidad import aplicar_caducidad  # noqa: F401
from orquestador.cierre import AGREEMENT_HELD, Lote, enviar_lote, pendientes_de
from orquestador.rondas import FIN_ARRENDAMIENTO, Entorno
from orquestador.turnos import conexion_exacta


async def avisar_acuerdo(entorno: Entorno, session_id: str) -> None:
    """Pasos 1 a 6 de CU-05. No hace nada si la sesión no está en `HELD` con envíos pendientes
    y el arrendamiento de esta instancia (D-63)."""
    async with await conexion_exacta(entorno.dsn) as c:
        # Paso 2 y AC-05-13: renueva el arrendamiento y, en la misma operación, mira con el
        # reloj de la base de datos si `heldUntil` ha vencido (D-69, D-107).
        # shortcut: con el plazo vencido (2a) solo suelta el arrendamiento y no envía nada;
        # `feature/caducidad-plazo` lo sustituye por CU-07 sin soltarlo.
        cursor = await c.execute(
            f"""
            UPDATE sesiones s
            SET version = version + 1,
                instancia = CASE WHEN s.held_until > r.ahora THEN instancia END,
                arrendamiento_hasta = CASE WHEN s.held_until > r.ahora
                                           THEN {FIN_ARRENDAMIENTO} END
            FROM (SELECT clock_timestamp() AS ahora) r
            WHERE session_id = %s AND instancia = %s AND estado = 'HELD'
              AND envios_agreement @? '$.* ? (@ == "PENDIENTE")'
            RETURNING s.held_until > r.ahora, version, config, turn, oferta_acordada,
                      held_until, urls_servicio, context_ids, envios_agreement
            """,
            (session_id, entorno.instancia),
        )
        fila = await cursor.fetchone()
    if fila is None or not fila[0]:
        return
    _, version, config, turn, oferta, held_until, urls, contextos, envios = fila
    # Paso 3 y AC-05-03: solo la oferta acordada y `heldUntil` en UTC (D-42, D-86).
    cuerpo = {
        "heldOffer": oferta,
        "heldUntil": held_until.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }
    lote = Lote(AGREEMENT_HELD, session_id, version, turn, pendientes_de(envios))
    await enviar_lote(
        entorno, lote, cuerpo, config["turnTimeoutSeconds"], urls, contextos
    )
