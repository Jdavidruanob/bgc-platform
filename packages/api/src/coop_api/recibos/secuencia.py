"""Bloqueo y numeración de `recibos` en Postgres al eliminar un recibo.

SQLite (tests) no tiene secuencias ni bloqueo por tabla: ahí no hace nada.
"""

from __future__ import annotations

import psycopg
from coop_core.db.connection import DbConnection


def bloquear_recibos(db: DbConnection) -> bool:
    """Impide crear recibos hasta el fin de la transacción (leer sí se puede).

    False si otra conexión, p. ej. la app de escritorio, no suelta la tabla a
    tiempo. El límite es menor que el timeout del bot (10 s).
    """
    if not isinstance(db, psycopg.Connection):
        return True
    try:
        db.execute("SET LOCAL lock_timeout = '4s'")
        db.execute("LOCK TABLE recibos IN SHARE ROW EXCLUSIVE MODE")
    except psycopg.errors.LockNotAvailable:
        return False
    return True


def liberar_numero(db: DbConnection) -> None:
    """Reapunta la secuencia al número siguiente al último recibo que queda, para
    no dejar huecos cuando se elimina el más reciente (igual que el escritorio)."""
    if not isinstance(db, psycopg.Connection):
        return
    db.execute(
        """
        SELECT setval(pg_get_serial_sequence('recibos', 'id'),
                      COALESCE((SELECT MAX(id) FROM recibos), 0) + 1, false)
        """
    )
