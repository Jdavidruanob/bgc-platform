"""Eliminación de un recibo deshaciendo todo lo que hizo.

Sigue las reglas de `services/reversion_service.py` de la app de escritorio
(BGC-software), con dos restricciones más porque aquí se borra por chat:

- No elimina recibos con abonos a capital: deshacerlos obliga a recalcular el
  plan de cuotas y ese recálculo tiene un error conocido (docs/09-riesgos.md,
  R-13). Se hacen desde el escritorio, donde se puede revisar la liquidación.
- Tampoco elimina el pago de una cuota si después hubo un abono a capital en la
  misma letra: el plan vigente se calculó contando esa cuota como pagada.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from coop_core.db.connection import DbConnection
from coop_core.repositories.config_repo import ConfigRepository
from coop_core.utils.numeracion import numero_de_recibo


def _pesos(monto: int) -> str:
    return f"${monto:,}".replace(",", ".")


class ReversionService:
    def __init__(self, conn: DbConnection, config: ConfigRepository) -> None:
        self._conn = conn
        self._config = config

    def analizar(self, recibo_id: int) -> dict[str, Any] | None:
        """Qué se desharía al eliminar el recibo, sin modificar nada. None si no existe.

        `bloqueos` son los motivos por los que no se puede eliminar. `huella`
        identifica el contenido del recibo: los números se reutilizan, así que
        `eliminar` la exige para no borrar otro recibo que haya tomado el mismo
        número entre la pregunta y la confirmación.
        """
        recibos = self._filas("SELECT id, fecha FROM recibos WHERE id = %s", (recibo_id,))
        if not recibos:
            return None
        detalles = self._detalles(recibo_id)

        lineas: list[str] = []
        bloqueos: list[str] = []
        caja_delta = 0
        saldos: dict[int, int] = {}
        if not detalles:
            bloqueos.append("El recibo no tiene operaciones registradas.")
        if self._tiene_abono_capital(recibo_id, detalles):
            bloqueos.append(
                "El recibo incluye un abono a capital. Ese se elimina desde la aplicación de "
                "escritorio, porque hay que revisar cómo queda el plan de cuotas."
            )

        for d in detalles:
            tipo, monto, socio_id = str(d["tipo_operacion"]), int(d["monto"]), int(d["socio_id"])
            socio = self._nombre_socio(socio_id)
            if tipo == "aporte":
                caja_delta -= monto
                if socio_id not in saldos:
                    saldos[socio_id] = self._saldo_socio(socio_id)
                saldos[socio_id] -= monto
                papeleria = int(d["papeleria"] or 0)
                extra = f" (y {_pesos(papeleria)} de papelería)" if papeleria else ""
                lineas.append(f"Aporte de {socio}: se le restan {_pesos(monto)}{extra}")
            elif tipo == "retiro":
                caja_delta += monto
                lineas.append(f"Retiro de {socio}: se le devuelven {_pesos(monto)} a su saldo")
            elif tipo == "devolucion_total":
                caja_delta += monto
                lineas.append(
                    f"Devolución total de {socio}: se le devuelven {_pesos(monto)} a su saldo "
                    "y vuelve a quedar activo"
                )
            elif tipo == "salario":
                caja_delta += monto
                lineas.append(f"Pago de salario: vuelven {_pesos(monto)} a la caja")
            elif tipo == "pago_credito":
                mora = int(d["abono_mora"] or 0)
                nro = int(d["nro_cuota"] or 0)
                letra = d["credito_letra"]
                caja_delta -= monto - mora
                if nro <= 0:
                    lineas.append(f"Letra {letra}: abono a capital de {_pesos(monto)} de {socio}")
                    continue
                bloqueo = self._bloqueo_de_cuota(int(letra), nro, recibo_id)
                if bloqueo and bloqueo not in bloqueos:
                    bloqueos.append(bloqueo)
                extra = f" (se quitan {_pesos(mora)} de mora)" if mora else ""
                lineas.append(f"Letra {letra}, cuota #{nro} de {socio}: vuelve a quedar pendiente{extra}")
            else:
                bloqueos.append(f"Operación desconocida «{tipo}»: no se sabe cómo deshacerla.")

        for socio_id, saldo in saldos.items():
            if saldo < 0:
                bloqueos.append(
                    f"{self._nombre_socio(socio_id)} quedaría con saldo negativo "
                    f"({_pesos(saldo)}). Es probable que ya haya retirado ese dinero."
                )
        saldo_caja = self._config.get_int("saldo_en_caja")
        if saldo_caja + caja_delta < 0:
            bloqueos.append(f"La caja quedaría en negativo ({_pesos(saldo_caja + caja_delta)}).")

        contenido = json.dumps([recibos[0], detalles], default=str, sort_keys=True)
        return {
            "recibo_id": recibo_id,
            "numero": numero_de_recibo(self._conn, recibo_id),
            "lineas": lineas,
            "bloqueos": bloqueos,
            "caja_delta": caja_delta,
            "avisados": self._socios_avisados(recibo_id),
            "huella": hashlib.sha256(contenido.encode()).hexdigest(),
        }

    def eliminar(self, recibo_id: int, huella: str) -> dict[str, Any]:
        """Elimina el recibo y deshace sus efectos. Lanza ValueError si no se puede.

        NO confirma la transacción: lo hace quien llama, para que la reversión,
        la secuencia de recibos y la idempotencia queden en una sola.
        """
        info = self.analizar(recibo_id)
        if info is None or info["huella"] != huella:
            raise ValueError("El recibo cambió desde que lo revisaste. Vuelve a pedirme que lo elimine.")
        if info["bloqueos"]:
            raise ValueError("\n".join(info["bloqueos"]))

        cursor = self._conn.cursor()
        papeleria = mora = salario = 0
        for d in self._detalles(recibo_id):
            tipo, monto, socio_id = d["tipo_operacion"], int(d["monto"]), d["socio_id"]
            if tipo == "aporte":
                cursor.execute("UPDATE socios SET saldo = saldo - %s WHERE id = %s", (monto, socio_id))
                papeleria += int(d["papeleria"] or 0)
            elif tipo == "retiro":
                cursor.execute("UPDATE socios SET saldo = saldo + %s WHERE id = %s", (monto, socio_id))
            elif tipo == "devolucion_total":
                cursor.execute(
                    "UPDATE socios SET saldo = saldo + %s, activo = 1 WHERE id = %s", (monto, socio_id)
                )
            elif tipo == "salario":
                salario += monto
            elif tipo == "pago_credito":
                # `mora_exenta` no se toca: es una decisión del operador, no un efecto del pago.
                cursor.execute(
                    """
                    UPDATE liquidaciones SET fecha_pago = NULL, interes_mora = 0, mora_aplicada = 0
                    WHERE credito_letra = %s AND nro_cuota = %s
                    """,
                    (d["credito_letra"], d["nro_cuota"]),
                )
                mora += int(d["abono_mora"] or 0)

        nuevo_saldo_caja = self._config.get_int("saldo_en_caja") + int(info["caja_delta"])
        self._config.set("saldo_en_caja", str(nuevo_saldo_caja))
        for clave, monto in (("total_admin", papeleria), ("total_mora", mora), ("total_salarios", salario)):
            if monto:
                self._config.set(clave, str(max(0, self._config.get_int(clave) - monto)))

        # Auxiliar: se quitan las filas del recibo y se corrige el saldo corrido.
        for fila in self._filas("SELECT id, monto FROM auxiliar WHERE recibo = %s ORDER BY id", (recibo_id,)):
            cursor.execute(
                "UPDATE auxiliar SET saldo = saldo - %s WHERE id > %s", (fila["monto"], fila["id"])
            )
        cursor.execute("DELETE FROM auxiliar WHERE recibo = %s", (recibo_id,))

        # Los borradores también se borran: el número se reutiliza y, si no,
        # quedarían colgados del próximo recibo. Lo ya enviado es historial.
        cursor.execute(
            """
            DELETE FROM notificaciones_whatsapp
            WHERE documento_tipo = 'recibo' AND documento_id = %s AND estado IN ('pendiente', 'borrador')
            """,
            (recibo_id,),
        )
        cursor.execute("DELETE FROM recibos_archivos WHERE recibo_id = %s", (recibo_id,))
        cursor.execute("DELETE FROM detalle_recibo WHERE recibo_id = %s", (recibo_id,))
        cursor.execute("DELETE FROM recibos WHERE id = %s", (recibo_id,))
        # Filas del auxiliar que ya apuntaban a recibos inexistentes: se les corta
        # el vínculo para que no se enganchen al recibo que reutilice ese número.
        cursor.execute(
            """
            UPDATE auxiliar SET recibo = NULL
            WHERE recibo IS NOT NULL AND NOT EXISTS (SELECT 1 FROM recibos r WHERE r.id = auxiliar.recibo)
            """
        )
        return {**info, "nuevo_saldo_caja": nuevo_saldo_caja}

    # ── Helpers ──────────────────────────────────────────────────────────────

    def _filas(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        cursor = self._conn.cursor()
        cursor.execute(sql, params)
        cols = [c[0] for c in cursor.description]
        return [dict(zip(cols, fila, strict=False)) for fila in cursor.fetchall()]

    def _detalles(self, recibo_id: int) -> list[dict[str, Any]]:
        return self._filas(
            """
            SELECT id, tipo_operacion, socio_id, credito_letra, nro_cuota, monto, abono_mora, papeleria
            FROM detalle_recibo WHERE recibo_id = %s ORDER BY id
            """,
            (recibo_id,),
        )

    def _tiene_abono_capital(self, recibo_id: int, detalles: list[dict[str, Any]]) -> bool:
        if any(d["tipo_operacion"] == "pago_credito" and not d["nro_cuota"] for d in detalles):
            return True
        # Un abono que solo alcanzó para cuotas vencidas no deja línea con cuota 0.
        return bool(
            self._filas(
                "SELECT id FROM auxiliar WHERE recibo = %s AND tipo = 'Abono Capital' LIMIT 1", (recibo_id,)
            )
        )

    def _bloqueo_de_cuota(self, letra: int, nro_cuota: int, recibo_id: int) -> str | None:
        posterior = self._filas(
            """
            SELECT l.nro_cuota FROM liquidaciones l
            WHERE l.credito_letra = %s AND l.nro_cuota > %s AND l.fecha_pago IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM detalle_recibo d
                  WHERE d.recibo_id = %s AND d.credito_letra = l.credito_letra AND d.nro_cuota = l.nro_cuota
              )
            ORDER BY l.nro_cuota LIMIT 1
            """,
            (letra, nro_cuota, recibo_id),
        )
        if posterior:
            return (
                f"La letra {letra} tiene la cuota #{posterior[0]['nro_cuota']} pagada después de la "
                f"#{nro_cuota}. Elimina primero el recibo más reciente de esa letra."
            )
        abono = self._filas(
            """
            SELECT id FROM detalle_recibo
            WHERE credito_letra = %s AND recibo_id > %s
              AND (tipo_operacion = 'abono_capital'
                   OR (tipo_operacion = 'pago_credito' AND COALESCE(nro_cuota, 0) = 0))
            LIMIT 1
            """,
            (letra, recibo_id),
        )
        if abono:
            return (
                f"La letra {letra} tuvo un abono a capital después de este recibo. "
                "Hay que revisarlo desde la aplicación de escritorio."
            )
        return None

    def _socios_avisados(self, recibo_id: int) -> list[str]:
        filas = self._filas(
            """
            SELECT DISTINCT s.nombres, s.apellidos FROM notificaciones_whatsapp n
            JOIN socios s ON s.id = n.socio_id
            WHERE n.documento_tipo = 'recibo' AND n.documento_id = %s AND n.estado = 'enviada'
              AND n.created_at >= (SELECT r.fecha FROM recibos r WHERE r.id = %s)
            """,
            (recibo_id, recibo_id),
        )
        return [f"{f['nombres']} {f['apellidos']}" for f in filas]

    def _nombre_socio(self, socio_id: int) -> str:
        filas = self._filas("SELECT nombres, apellidos FROM socios WHERE id = %s", (socio_id,))
        return f"{filas[0]['nombres']} {filas[0]['apellidos']}" if filas else f"socio {socio_id}"

    def _saldo_socio(self, socio_id: int) -> int:
        filas = self._filas("SELECT saldo FROM socios WHERE id = %s", (socio_id,))
        return int(filas[0]["saldo"]) if filas else 0
