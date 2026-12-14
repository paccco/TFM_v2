"""Índices de `esquema.sql`: el planificador puede usarlos en las consultas para las que se
crearon. Con `enable_seqscan = off`, un índice utilizable aparece en el plan. Prueba que el
índice es utilizable, no que el planificador lo elija siempre con los datos de producción."""

import psycopg
import pytest


def plan(dsn: str, consulta: str) -> str:
    with psycopg.connect(dsn) as c:
        c.execute("SET enable_seqscan = off")
        return "\n".join(f[0] for f in c.execute(f"EXPLAIN {consulta}"))


@pytest.mark.parametrize(
    ("indice", "consulta"),
    [
        # Búsqueda de D-119 (`recuperacion.py`), con su CTE `r`: `r.ahora` llega por un join.
        (
            "sesiones_pendientes",
            """WITH r AS (SELECT clock_timestamp() AS ahora)
            UPDATE sesiones SET version = version + 1, instancia = 'i1'
            FROM r
            WHERE (instancia IS NULL OR arrendamiento_hasta <= r.ahora)
              AND (estado IN ('CREATED', 'NEGOTIATING', 'CLOSING')
                   OR (estado = 'HELD'
                       AND envios_agreement @? '$.* ? (@ == "PENDIENTE")'
                       AND held_until > r.ahora))
            RETURNING session_id""",
        ),
        # Task original de los flujos 2a y 6b (`rondas.task_original`).
        (
            "registro_peticiones_sender",
            """SELECT t.datos FROM registro_peticiones r JOIN tareas t USING (task_id)
            WHERE r.sender = 'comprador' AND r.identidad = r.sender
              AND r.message_id = 'm1'""",
        ),
    ],
)
def test_la_consulta_puede_usar_su_indice(dsn: str, indice: str, consulta: str) -> None:
    assert indice in plan(dsn, consulta)
