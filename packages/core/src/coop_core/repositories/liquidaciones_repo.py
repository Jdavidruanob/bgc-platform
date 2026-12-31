from datetime import date, datetime, timedelta
from typing import Any

from dateutil.relativedelta import relativedelta

from coop_core.db.connection import DbConnection
from coop_core.utils.fecha import fecha_limite_vencida, get_hoy


class LiquidacionesRepository:
    def __init__(self, conn: DbConnection) -> None:
        self._conn = conn

    def save_all(self, cuotas: list[tuple[Any, ...]]) -> None:
        cursor = self._conn.cursor()
        cursor.executemany(
            """
            INSERT INTO liquidaciones
                (credito_letra, nro_cuota, fecha_vencimiento, valor_cuota,
                 interes_mes, cuota_mensual, saldo_capital)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            cuotas,
        )

    def get_total_cuotas(self, credito_letra: int) -> int:
        cursor = self._conn.cursor()
        cursor.execute("SELECT no_cuotas FROM creditos WHERE letra = %s", (credito_letra,))
        row = cursor.fetchone()
        return int(row[0]) if row else 0

    def find_pending(self, letra_id: int) -> list[dict[str, Any]]:
        cursor = self._conn.cursor()
        cursor.execute(
            """
            SELECT nro_cuota, fecha_vencimiento, valor_cuota,
                   interes_mes, cuota_mensual, saldo_capital,
                   COALESCE(mora_exenta, 0) AS mora_exenta
            FROM liquidaciones
            WHERE credito_letra = %s AND fecha_pago IS NULL
            ORDER BY nro_cuota ASC
            """,
            (letra_id,),
        )
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row, strict=False)) for row in cursor.fetchall()]

    def find_pending_with_reference(self, letra_id: int) -> list[dict[str, Any]]:
        """Como `find_pending`, con `fecha_referencia`: el vencimiento de la
        cuota ANTERIOR (o el inicio del crédito si es la #1). Los días de plazo
        para tomar una cuota como vencida se cuentan desde esa fecha."""
        cursor = self._conn.cursor()
        cursor.execute(
            """
            SELECT l.nro_cuota, l.fecha_vencimiento, l.valor_cuota, l.interes_mes,
                   l.cuota_mensual, l.saldo_capital, COALESCE(l.mora_exenta, 0) AS mora_exenta,
                   COALESCE(prev.fecha_vencimiento, c.fecha_inicio) AS fecha_referencia
            FROM liquidaciones l
            JOIN creditos c ON c.letra = l.credito_letra
            LEFT JOIN liquidaciones prev
              ON prev.credito_letra = l.credito_letra AND prev.nro_cuota = l.nro_cuota - 1
            WHERE l.credito_letra = %s AND l.fecha_pago IS NULL
            ORDER BY l.nro_cuota ASC
            """,
            (letra_id,),
        )
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row, strict=False)) for row in cursor.fetchall()]

    def find_all_by_letra(self, letra_id: int) -> list[dict[str, Any]]:
        """Todas las cuotas (pagadas y pendientes) con su fecha_pago, para la
        liquidación actual que muestra el estado del crédito."""
        cursor = self._conn.cursor()
        cursor.execute(
            """
            SELECT nro_cuota, fecha_vencimiento, valor_cuota,
                   interes_mes, cuota_mensual, saldo_capital, fecha_pago
            FROM liquidaciones
            WHERE credito_letra = %s
            ORDER BY nro_cuota ASC
            """,
            (letra_id,),
        )
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row, strict=False)) for row in cursor.fetchall()]

    def find_cuotas_por_avisar_mora(self, hoy: date, dias_gracia: int) -> list[dict[str, Any]]:
        """Cuotas pendientes que ya vencieron (o vencen hoy) pero siguen dentro
        de los `dias_gracia` días de gracia antes de que se les cobre mora
        (ver `calculate_mora`), y que aún no fueron avisadas. Una cuota que ya
        pasó esos días de gracia no aparece aquí: ya entró en mora, avisarla
        ahora llegaría tarde.

        Corriendo a diario, cada cuota entra en este rango una sola vez (el
        día que vence), así que en régimen normal el aviso sale justo ese
        día; si el job arranca por primera vez con cuotas que vencieron hace
        pocos días pero aún no entran en mora, también las alcanza a avisar
        (barrido inicial)."""
        limite_inferior = (hoy - timedelta(days=dias_gracia)).strftime("%Y-%m-%d")
        cursor = self._conn.cursor()
        cursor.execute(
            """
            SELECT id, credito_letra, nro_cuota, fecha_vencimiento, valor_cuota
            FROM liquidaciones
            WHERE fecha_pago IS NULL
              AND notif_prev_enviada = 0
              AND fecha_vencimiento > %s
              AND fecha_vencimiento <= %s
            ORDER BY fecha_vencimiento ASC
            """,
            (limite_inferior, hoy.strftime("%Y-%m-%d")),
        )
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row, strict=False)) for row in cursor.fetchall()]

    def marcar_notif_prev_enviada(self, liquidacion_id: int) -> None:
        cursor = self._conn.cursor()
        cursor.execute(
            "UPDATE liquidaciones SET notif_prev_enviada = 1 WHERE id = %s",
            (liquidacion_id,),
        )

    def get_current_debt(self, letra_id: int) -> int:
        cursor = self._conn.cursor()
        cursor.execute(
            """
            SELECT valor_cuota, saldo_capital FROM liquidaciones
            WHERE credito_letra = %s AND fecha_pago IS NULL
            ORDER BY nro_cuota ASC LIMIT 1
            """,
            (letra_id,),
        )
        row = cursor.fetchone()
        if row:
            return int(row[0]) + int(row[1])
        cursor.execute(
            "SELECT saldo_capital FROM liquidaciones WHERE credito_letra = %s "
            "ORDER BY nro_cuota DESC LIMIT 1",
            (letra_id,),
        )
        last = cursor.fetchone()
        return int(last[0]) if last else 0

    def recalculate_amortization(self, letra_id: int, abono_capital: int) -> None:
        cursor = self._conn.cursor()
        limite = fecha_limite_vencida(get_hoy())

        cursor.execute(
            "SELECT capital, interes, no_cuotas, fecha_inicio FROM creditos WHERE letra = %s",
            (letra_id,),
        )
        credito = cursor.fetchone()
        if credito is None:
            return

        capital_original, tasa_interes, no_cuotas_originales, fecha_inicio_str = (
            int(credito[0]),
            float(credito[1]),
            int(credito[2]),
            str(credito[3]),
        )

        cursor.execute(
            "SELECT SUM(valor_cuota) FROM liquidaciones WHERE credito_letra = %s AND fecha_pago IS NOT NULL",
            (letra_id,),
        )
        pagado_cuotas = int(cursor.fetchone()[0] or 0)

        cursor.execute(
            """
            SELECT SUM(monto) FROM detalle_recibo
            WHERE credito_letra = %s AND (
                (tipo_operacion = 'pago_credito' AND nro_cuota = 0)
                OR tipo_operacion = 'abono_capital'
            )
            """,
            (letra_id,),
        )
        pagado_abonos = int(cursor.fetchone()[0] or 0)

        saldo_real_nuevo = capital_original - pagado_cuotas - pagado_abonos

        if saldo_real_nuevo <= 0:
            cursor.execute(
                "DELETE FROM liquidaciones WHERE credito_letra = %s AND fecha_pago IS NULL",
                (letra_id,),
            )
            self._sync_no_cuotas(cursor, letra_id)
            return

        cursor.execute(
            "SELECT valor_cuota FROM liquidaciones WHERE credito_letra = %s AND nro_cuota = 1",
            (letra_id,),
        )
        row_base = cursor.fetchone()
        amortizacion_fija = int(row_base[0]) if row_base else (capital_original // no_cuotas_originales)

        # El plazo de vencida se cuenta desde el vencimiento de la cuota ANTERIOR
        # (o el inicio del crédito si es la #1), igual que en BGC-software.
        cursor.execute(
            """
            SELECT l.id, l.valor_cuota,
                   COALESCE(prev.fecha_vencimiento, c.fecha_inicio) AS fecha_referencia
            FROM liquidaciones l
            JOIN creditos c ON c.letra = l.credito_letra
            LEFT JOIN liquidaciones prev
              ON prev.credito_letra = l.credito_letra AND prev.nro_cuota = l.nro_cuota - 1
            WHERE l.credito_letra = %s AND l.fecha_pago IS NULL
            ORDER BY l.nro_cuota
            """,
            (letra_id,),
        )
        pendientes_ref = cursor.fetchall()
        vencidas = [r for r in pendientes_ref if str(r[2])[:10] <= limite]
        futuras_ids = [int(r[0]) for r in pendientes_ref if str(r[2])[:10] > limite]
        capital_en_vencidas = sum(int(v[1]) for v in vencidas)
        capital_para_futuro = max(saldo_real_nuevo - capital_en_vencidas, 0)

        # Las vencidas que siguen sin pagar (p. ej. marcadas a mano, que el abono
        # no cobra) conservan su capital e interés, pero su saldo baja con el abono.
        restante = saldo_real_nuevo
        for v in vencidas:
            capital = min(int(v[1]), restante)
            restante -= capital
            if capital == 0:
                cursor.execute("DELETE FROM liquidaciones WHERE id = %s", (int(v[0]),))
            else:
                cursor.execute(
                    "UPDATE liquidaciones SET valor_cuota = %s, cuota_mensual = interes_mes + %s, "
                    "saldo_capital = %s WHERE id = %s",
                    (capital, capital, restante, int(v[0])),
                )

        if futuras_ids:
            marcas = ", ".join(["%s"] * len(futuras_ids))
            cursor.execute(f"DELETE FROM liquidaciones WHERE id IN ({marcas})", tuple(futuras_ids))

        if capital_para_futuro == 0:
            self._sync_no_cuotas(cursor, letra_id)
            return

        cursor.execute(
            "SELECT nro_cuota, fecha_vencimiento FROM liquidaciones "
            "WHERE credito_letra = %s ORDER BY nro_cuota DESC LIMIT 1",
            (letra_id,),
        )
        ultimo_reg = cursor.fetchone()

        nro_start = int(ultimo_reg[0]) + 1 if ultimo_reg else 1
        fecha_start = (
            datetime.strptime(str(ultimo_reg[1]), "%Y-%m-%d")
            if ultimo_reg
            else datetime.strptime(fecha_inicio_str[:10], "%Y-%m-%d")
        )

        nuevas_cuotas: list[tuple[Any, ...]] = []
        saldo_iter = capital_para_futuro
        while saldo_iter > 0:
            fecha_start = fecha_start + relativedelta(months=+1)
            cap_pago = min(saldo_iter, amortizacion_fija)
            # Como en el plan original: cada cuota supone pagadas las anteriores.
            # Sumar aquí las vencidas dejaba saldo e interés de más al pagarlas.
            int_mes = int(saldo_iter * tasa_interes)
            cuota_total = cap_pago + int_mes
            saldo_final_row = saldo_iter - cap_pago
            nuevas_cuotas.append(
                (
                    letra_id,
                    nro_start,
                    fecha_start.strftime("%Y-%m-%d"),
                    int(cap_pago),
                    int(int_mes),
                    int(cuota_total),
                    int(saldo_final_row),
                )
            )
            saldo_iter -= cap_pago
            nro_start += 1

        cursor.executemany(
            """
            INSERT INTO liquidaciones
                (credito_letra, nro_cuota, fecha_vencimiento, valor_cuota, interes_mes,
                 cuota_mensual, saldo_capital, interes_mora, mora_aplicada,
                 notif_prev_enviada, notif_venc_enviada, fecha_pago)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 0, 0, 0, NULL)
            """,
            nuevas_cuotas,
        )
        self._sync_no_cuotas(cursor, letra_id)

    def _sync_no_cuotas(self, cursor: Any, letra_id: int) -> None:
        cursor.execute(
            "SELECT MAX(nro_cuota) FROM liquidaciones WHERE credito_letra = %s",
            (letra_id,),
        )
        nueva_ultima = cursor.fetchone()[0]
        if nueva_ultima:
            cursor.execute(
                "UPDATE creditos SET no_cuotas = %s WHERE letra = %s",
                (int(nueva_ultima), letra_id),
            )
