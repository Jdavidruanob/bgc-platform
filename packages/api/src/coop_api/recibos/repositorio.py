"""Persistencia de los archivos de recibo (xlsx + pdf) en Postgres/SQLite."""

from __future__ import annotations

from typing import Literal

from coop_core.db.connection import DbConnection

TipoRecibo = Literal["aporte", "retiro", "pago", "combinado", "salario", "devolucion_total"]


class RecibosArchivosRepository:
    def __init__(self, conn: DbConnection) -> None:
        self._conn = conn

    def guardar(
        self,
        recibo_id: int,
        tipo: TipoRecibo,
        xlsx_bytes: bytes,
        pdf_bytes: bytes,
    ) -> None:
        cursor = self._conn.cursor()
        cursor.execute(
            """
            INSERT INTO recibos_archivos (recibo_id, tipo, xlsx_bytes, pdf_bytes)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (recibo_id) DO UPDATE SET
                tipo = EXCLUDED.tipo,
                xlsx_bytes = EXCLUDED.xlsx_bytes,
                pdf_bytes = EXCLUDED.pdf_bytes,
                created_at = CURRENT_TIMESTAMP
            """,
            (recibo_id, tipo, xlsx_bytes, pdf_bytes),
        )

    def obtener_pdf(self, recibo_id: int) -> bytes | None:
        cursor = self._conn.cursor()
        cursor.execute("SELECT pdf_bytes FROM recibos_archivos WHERE recibo_id = %s", (recibo_id,))
        row = cursor.fetchone()
        # pdf_bytes puede venir NULL: los recibos creados desde la app de
        # escritorio guardan solo el Excel.
        return bytes(row[0]) if row and row[0] is not None else None

    def obtener_xlsx(self, recibo_id: int) -> bytes | None:
        cursor = self._conn.cursor()
        cursor.execute("SELECT xlsx_bytes FROM recibos_archivos WHERE recibo_id = %s", (recibo_id,))
        row = cursor.fetchone()
        return bytes(row[0]) if row and row[0] is not None else None

    def guardar_pdf(self, recibo_id: int, pdf_bytes: bytes) -> None:
        """Completa el PDF de un recibo que solo tenía el Excel (los creados
        desde la app de escritorio). No toca el xlsx."""
        cursor = self._conn.cursor()
        cursor.execute(
            "UPDATE recibos_archivos SET pdf_bytes = %s WHERE recibo_id = %s AND pdf_bytes IS NULL",
            (pdf_bytes, recibo_id),
        )

    def listar(
        self, desde: str | None = None, hasta: str | None = None, limit: int = 100
    ) -> list[dict[str, object]]:
        cursor = self._conn.cursor()
        clauses: list[str] = []
        params: list[object] = []
        if desde:
            clauses.append("created_at >= %s")
            params.append(desde)
        if hasta:
            clauses.append("created_at <= %s")
            params.append(hasta)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        cursor.execute(
            f"""
            SELECT recibo_id, tipo, created_at
            FROM recibos_archivos
            {where}
            ORDER BY recibo_id DESC
            LIMIT %s
            """,
            tuple(params),
        )
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row, strict=False)) for row in cursor.fetchall()]


class LiquidacionesArchivosRepository:
    def __init__(self, conn: DbConnection) -> None:
        self._conn = conn

    def guardar(self, letra_id: int, xlsx_bytes: bytes, pdf_bytes: bytes) -> None:
        cursor = self._conn.cursor()
        cursor.execute(
            """
            INSERT INTO liquidaciones_archivos (letra_id, xlsx_bytes, pdf_bytes)
            VALUES (%s, %s, %s)
            ON CONFLICT (letra_id) DO UPDATE SET
                xlsx_bytes = EXCLUDED.xlsx_bytes,
                pdf_bytes = EXCLUDED.pdf_bytes,
                created_at = CURRENT_TIMESTAMP
            """,
            (letra_id, xlsx_bytes, pdf_bytes),
        )

    def obtener_pdf(self, letra_id: int) -> bytes | None:
        cursor = self._conn.cursor()
        cursor.execute("SELECT pdf_bytes FROM liquidaciones_archivos WHERE letra_id = %s", (letra_id,))
        row = cursor.fetchone()
        return bytes(row[0]) if row and row[0] is not None else None

    def obtener_xlsx(self, letra_id: int) -> bytes | None:
        cursor = self._conn.cursor()
        cursor.execute("SELECT xlsx_bytes FROM liquidaciones_archivos WHERE letra_id = %s", (letra_id,))
        row = cursor.fetchone()
        return bytes(row[0]) if row and row[0] is not None else None
