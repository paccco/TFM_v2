"""Índices de `esquema.sql`: el planificador puede usarlos en las consultas para las que se
crearon. Con `enable_seqscan = off`, un índice utilizable aparece en el plan."""

import psycopg
import pytest


def plan(dsn: str, consulta: str) -> str:
    with psycopg.connect(dsn) as c:
        c.execute("SET enable_seqscan = off")
        return "\n".join(f[0] for f in c.execute(f"EXPLAIN {consulta}"))


@pytest.mark.parametrize(
    ("indice", "consulta"),
    [
        # Búsqueda de D-119 (`recuperacion.py`), con el reloj en lugar de la CTE `r`.
        (
            "sesiones_pendientes",
            """SELECT session_id FROM sesiones
            WHERE (instancia IS NULL OR arrendamiento_hasta <= clock_timestamp())
              AND (estado IN ('CREATED', 'NEGOTIATING', 'CLOSING')
                   OR (estado = 'HELD'
                       AND envios_agreement @? '$.* ? (@ == "PENDIENTE")'
                       AND held_until > clock_timestamp()))""",
        ),
        # Task original de los flujos 2a y 6b (`rondas.task_original`).
        (
            "registro_peticiones_sender",
            """SELECT task_id FROM registro_peticiones r
            WHERE r.sender = 'comprador' AND r.identidad = r.sender
              AND r.message_id = 'm1'""",
        ),
    ],
)
def test_la_consulta_puede_usar_su_indice(dsn: str, indice: str, consulta: str) -> None:
    assert indice in plan(dsn, consulta)
