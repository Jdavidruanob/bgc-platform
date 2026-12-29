"""Numeración de recibos por año fiscal, igual que BGC-software (`config.numero_de_recibo`).

En la base cada recibo tiene un id único para siempre. Lo que ven el operador y
los socios (número en el Excel/PDF, nombre del archivo, mensajes) arranca en 1
cada año fiscal desde 2027: número = id − (id del último recibo del año
anterior). Hasta 2026 el número es el id. El año fiscal va del 1 de diciembre al
30 de noviembre, y lleva el nombre del año en que termina.
"""

from __future__ import annotations

from datetime import date

from coop_core.db.connection import DbConnection
from coop_core.utils.fecha import get_hoy

PRIMER_ANIO_NUMERACION = 2027

# Fecha de un recibo: la del primer movimiento del auxiliar (la que ve el
# operador) y, si no tiene, la de creación. `substr` sirve en Postgres y SQLite.
_FECHA_RECIBO_SQL = (
    "COALESCE((SELECT MIN(a.fecha) FROM auxiliar a WHERE a.recibo = r.id), "
    "substr(CAST(r.fecha AS TEXT), 1, 10))"
)


def anio_fiscal(hoy: date) -> int:
    return hoy.year + 1 if hoy.month == 12 else hoy.year


def base_recibos(conn: DbConnection, hoy: date | None = None) -> int:
    """Id del último recibo de los años anteriores al año fiscal en curso (0 si
    todavía no aplica la numeración por año)."""
    anio = anio_fiscal(hoy or get_hoy())
    if anio < PRIMER_ANIO_NUMERACION:
        return 0
    cursor = conn.cursor()
    cursor.execute(
        f"SELECT COALESCE(MAX(r.id), 0) FROM recibos r WHERE {_FECHA_RECIBO_SQL} < %s",
        (f"{anio - 1}-12-01",),
    )
    return int(cursor.fetchone()[0])


def numero_de_recibo(conn: DbConnection, recibo_id: int, hoy: date | None = None) -> int:
    """Número que se muestra de un recibo (los de años anteriores conservan su id)."""
    base = base_recibos(conn, hoy)
    return recibo_id - base if recibo_id > base else recibo_id


def fecha_de_recibo(conn: DbConnection, recibo_id: int) -> str | None:
    """'YYYY-MM-DD' del recibo, o None si no existe."""
    cursor = conn.cursor()
    cursor.execute(f"SELECT {_FECHA_RECIBO_SQL} FROM recibos r WHERE r.id = %s", (recibo_id,))
    fila = cursor.fetchone()
    return str(fila[0])[:10] if fila and fila[0] else None


def id_de_recibo(conn: DbConnection, numero: int, hoy: date | None = None) -> int | None:
    """Id del recibo que hoy se muestra con ese número, solo del año fiscal en curso.

    Inverso de `numero_de_recibo`. Los recibos de años anteriores devuelven None
    a propósito: su número se repite cada año y se prestaría a confusión.
    """
    hoy = hoy or get_hoy()
    if numero <= 0:
        return None
    recibo_id = base_recibos(conn, hoy) + numero
    fecha = fecha_de_recibo(conn, recibo_id)
    if fecha is None or fecha < f"{anio_fiscal(hoy) - 1}-12-01":
        return None
    return recibo_id
