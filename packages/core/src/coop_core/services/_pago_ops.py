"""Helpers compartidos por PagoService y CombinadoService."""

from datetime import date
from typing import Any

from coop_core.db.connection import DbConnection, DbCursor
from coop_core.repositories.auxiliar_repo import AuxiliarRepository
from coop_core.repositories.liquidaciones_repo import LiquidacionesRepository
from coop_core.services.amortization import calculate_mora
from coop_core.utils.fecha import esta_vencida


def prepare_cuotas(
    conn: DbConnection,
    socio_data: dict[str, Any],
    letra_id: int,
    n_cuotas: int,
    hoy: date,
    tasa_mora: float,
    cobrar_mora: bool = True,
) -> dict[str, Any]:
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT nro_cuota, valor_cuota, interes_mes, cuota_mensual,
               saldo_capital, fecha_vencimiento, COALESCE(mora_exenta, 0) AS mora_exenta
        FROM liquidaciones
        WHERE credito_letra = %s AND fecha_pago IS NULL
        ORDER BY nro_cuota LIMIT %s
        """,
        (letra_id, n_cuotas),
    )
    filas = cursor.fetchall()
    cols = [d[0] for d in cursor.description]
    nombre = f"{socio_data['nombres']} {socio_data['apellidos']}"
    if len(filas) < n_cuotas:
        raise ValueError(f"No hay suficientes cuotas pendientes en la letra {letra_id} para {nombre}.")
    items: list[dict[str, Any]] = []
    mensajes: list[str] = []
    for raw in filas:
        fila = dict(zip(cols, raw, strict=False))
        mora = 0
        # Una cuota que el operador marcó a mano como pendiente (`mora_exenta`)
        # no cobra mora, y "sin mora" (cobrar_mora=False) apaga la mora de todas.
        if cobrar_mora and not fila["mora_exenta"]:
            mora = calculate_mora(str(fila["fecha_vencimiento"]), hoy, int(fila["valor_cuota"]), tasa_mora)
        costo_base = int(fila["valor_cuota"]) + int(fila["interes_mes"])
        items.append(
            {
                "nro": int(fila["nro_cuota"]),
                "monto_total": costo_base + mora,
                "monto_base": costo_base,
                "mora": mora,
                "cap": int(fila["valor_cuota"]),
                "int": int(fila["interes_mes"]),
            }
        )
        etiqueta = f"Cuota #{fila['nro_cuota']}"
        if mora > 0:
            etiqueta += f" (+ ${mora:,} de mora)"
        mensajes.append(etiqueta)
    return {
        "tipo": "CUOTAS_MANUAL",
        "socio_data": socio_data,
        "letra_id": letra_id,
        "items": items,
        "mensajes": mensajes,
    }


def prepare_abono(
    liquidaciones: LiquidacionesRepository,
    socio_data: dict[str, Any],
    letra_id: int,
    monto: int,
    hoy: date,
    tasa_mora: float,
    cobrar_mora: bool = True,
    es_total: bool = False,
) -> dict[str, Any]:
    """Calcula un abono a capital. Las cuotas vencidas se pagan antes, completas
    (capital + interés + mora).

    `es_total=False`: `monto` es el abono NETO y las vencidas se cobran aparte.
    `es_total=True`: `monto` es todo lo que entrega el socio; se pagan las
    vencidas que alcance, de la más vieja a la más nueva, y el resto es el abono.
    """
    nombre = f"{socio_data['nombres']} {socio_data['apellidos']}"
    vencidas: list[dict[str, Any]] = []
    for cuota in liquidaciones.find_pending(letra_id):
        # Una cuota marcada a mano en la liquidación NO es vencida, sin importar
        # la fecha: la marca del operador es la que manda.
        if cuota["mora_exenta"]:
            continue
        if not esta_vencida(cuota["fecha_vencimiento"], hoy):
            break
        base = int(cuota["valor_cuota"]) + int(cuota["interes_mes"])
        mora = (
            calculate_mora(str(cuota["fecha_vencimiento"]), hoy, int(cuota["valor_cuota"]), tasa_mora)
            if cobrar_mora
            else 0
        )
        vencidas.append({"data": cuota, "costo_total": base + mora, "monto_base": base, "mora": mora})

    deuda = liquidaciones.get_current_debt(letra_id)
    # El abono solo baja lo que no está vencido: así una vencida que quede sin
    # pagar conserva su capital, su interés y su mora.
    deuda_futura = max(deuda - sum(int(v["data"]["valor_cuota"]) for v in vencidas), 0)

    disponible = monto
    sin_pagar: list[dict[str, Any]] = []
    if es_total and vencidas:
        n = 0
        while n < len(vencidas) and int(vencidas[n]["costo_total"]) <= disponible:
            disponible -= int(vencidas[n]["costo_total"])
            n += 1
        if n == 0:
            raise ValueError(
                f"Abono insuficiente para {nombre} (Letra {letra_id}): entrega {_pesos(monto)} y la "
                f"cuota vencida más vieja (#{vencidas[0]['data']['nro_cuota']}) vale "
                f"{_pesos(vencidas[0]['costo_total'])}. Hay que pagarla antes de abonar."
            )
        vencidas, sin_pagar = vencidas[:n], vencidas[n:]

    total_vencidas = sum(int(v["costo_total"]) for v in vencidas)
    capital_puro = min(disponible, deuda_futura)
    deuda_despues = deuda - sum(int(v["data"]["valor_cuota"]) for v in vencidas) - capital_puro

    mensajes: list[str] = []
    for v in vencidas:
        detalle = f"{_pesos(v['data']['valor_cuota'])} + {_pesos(v['data']['interes_mes'])} de interés"
        if v["mora"] > 0:
            detalle += f" + {_pesos(v['mora'])} de mora"
        mensajes.append(f"Cuota #{v['data']['nro_cuota']} vencida: {_pesos(v['costo_total'])} ({detalle})")
    mensajes.append(f"Abono a capital: {_pesos(capital_puro)}")
    if sin_pagar:
        mensajes.append(f"Cuotas vencidas que siguen pendientes: {len(sin_pagar)}")
    return {
        "tipo": "ABONO_CASCADA",
        "socio_data": socio_data,
        "letra_id": letra_id,
        "vencidas": vencidas,
        "capital_puro": capital_puro,
        "total": total_vencidas + capital_puro,
        "deuda_despues": deuda_despues,
        "mensajes": mensajes,
    }


def validar_sin_cuotas_repetidas(ops: list[dict[str, Any]]) -> None:
    """Un abono ya cobra las vencidas: si otra fila del mismo recibo también las
    paga, el socio las pagaría dos veces."""
    vistas: set[tuple[int, int]] = set()
    for op in ops:
        if op["tipo"] == "ABONO_CASCADA":
            numeros = [int(v["data"]["nro_cuota"]) for v in op["vencidas"]]
        else:
            numeros = [int(it["nro"]) for it in op["items"]]
        for nro in numeros:
            if (op["letra_id"], nro) in vistas:
                raise ValueError(
                    f"La cuota #{nro} de la letra {op['letra_id']} se está cobrando dos veces en este "
                    "recibo. Si es un abono a capital, él mismo ya cobra las cuotas vencidas."
                )
            vistas.add((op["letra_id"], nro))


def _pesos(monto: int) -> str:
    return f"${int(monto):,}".replace(",", ".")


def execute_pago_op(
    cursor: DbCursor,
    liquidaciones: LiquidacionesRepository,
    auxiliar: AuxiliarRepository,
    op: dict[str, Any],
    recibo_id: int,
    fecha: str,
    saldo_caja: int,
    mora_total: int,
    pagos_para_recibo: dict[int, dict[str, Any]],
    reporte_global: dict[str, list[str]],
) -> tuple[int, int]:
    letra_id: int = op["letra_id"]
    socio_data: dict[str, Any] = op["socio_data"]
    nombre = f"{socio_data['nombres']} {socio_data['apellidos']}"
    if nombre not in reporte_global:
        reporte_global[nombre] = []
    reporte_global[nombre].extend(op["mensajes"])

    dict_recibo = pagos_para_recibo[letra_id]

    if op["tipo"] == "CUOTAS_MANUAL":
        items: list[dict[str, Any]] = op["items"]
        dict_recibo["nro_cuotas_pagadas_start"] = items[0]["nro"]
        dict_recibo["nro_cuotas_pagadas_end"] = items[-1]["nro"]
        for it in items:
            dict_recibo.setdefault("cuotas_pagadas", []).append(it["nro"])
            cursor.execute(
                """
                INSERT INTO detalle_recibo
                    (recibo_id, tipo_operacion, socio_id, credito_letra, nro_cuota, monto, abono_mora)
                VALUES (%s, 'pago_credito', %s, %s, %s, %s, %s)
                """,
                (recibo_id, socio_data["id"], letra_id, it["nro"], it["monto_total"], it["mora"]),
            )
            cursor.execute(
                """
                UPDATE liquidaciones SET fecha_pago = %s, interes_mora = %s, mora_aplicada = %s
                WHERE credito_letra = %s AND nro_cuota = %s
                """,
                (fecha, it["mora"], 1 if it["mora"] > 0 else 0, letra_id, it["nro"]),
            )
            saldo_caja += it["monto_base"]
            mora_total += it["mora"]
            dict_recibo["valor_capital_consolidado"] += it["cap"]
            dict_recibo["interes_consolidado"] += it["int"]
            dict_recibo["mora_consolidada"] += it["mora"]
            auxiliar.add(
                fecha=fecha,
                tipo="Pago Credito",
                socio=nombre,
                monto=it["monto_base"],
                saldo=saldo_caja,
                recibo=recibo_id,
                cuota=it["nro"],
                id_credito=str(letra_id),
            )

    elif op["tipo"] == "ABONO_CASCADA":
        vencidas: list[dict[str, Any]] = op["vencidas"]
        capital_puro: int = op["capital_puro"]
        for v in vencidas:
            nro = int(v["data"]["nro_cuota"])
            dict_recibo.setdefault("cuotas_pagadas", []).append(nro)
            cursor.execute(
                """
                INSERT INTO detalle_recibo
                    (recibo_id, tipo_operacion, socio_id, credito_letra, nro_cuota, monto, abono_mora)
                VALUES (%s, 'pago_credito', %s, %s, %s, %s, %s)
                """,
                (recibo_id, socio_data["id"], letra_id, nro, v["costo_total"], v["mora"]),
            )
            cursor.execute(
                """
                UPDATE liquidaciones SET fecha_pago = %s, interes_mora = %s, mora_aplicada = %s
                WHERE credito_letra = %s AND nro_cuota = %s
                """,
                (fecha, v["mora"], 1 if v["mora"] > 0 else 0, letra_id, nro),
            )
            saldo_caja += v["monto_base"]
            mora_total += v["mora"]
            dict_recibo["valor_capital_consolidado"] += int(v["data"]["valor_cuota"])
            dict_recibo["interes_consolidado"] += int(v["data"]["interes_mes"])
            dict_recibo["mora_consolidada"] += v["mora"]
        if capital_puro > 0:
            cursor.execute(
                """
                INSERT INTO detalle_recibo
                    (recibo_id, tipo_operacion, socio_id, credito_letra, nro_cuota, monto)
                VALUES (%s, 'pago_credito', %s, %s, 0, %s)
                """,
                (recibo_id, socio_data["id"], letra_id, capital_puro),
            )
            saldo_caja += capital_puro
            liquidaciones.recalculate_amortization(letra_id, capital_puro)
            dict_recibo["valor_capital_consolidado"] += capital_puro
        # Un solo movimiento de caja "Abono Capital" con todo sumado (capital de
        # vencidas + capital a futuro + interés de las vencidas); la mora no va a caja.
        monto_abono_total = capital_puro + sum(int(v["monto_base"]) for v in vencidas)
        if monto_abono_total > 0:
            auxiliar.add(
                fecha=fecha,
                tipo="Abono Capital",
                socio=nombre,
                monto=monto_abono_total,
                saldo=saldo_caja,
                recibo=recibo_id,
                cuota=0,
                id_credito=str(letra_id),
            )

        if vencidas:
            dict_recibo["nro_cuotas_pagadas_start"] = int(vencidas[0]["data"]["nro_cuota"])
            dict_recibo["nro_cuotas_pagadas_end"] = (
                "ABONO" if capital_puro > 0 else int(vencidas[-1]["data"]["nro_cuota"])
            )
        else:
            dict_recibo["nro_cuotas_pagadas_start"] = "ABONO"
            dict_recibo["nro_cuotas_pagadas_end"] = "CAPITAL"

    deuda = dict_recibo["saldo_capital_antes_pago"] - dict_recibo["valor_capital_consolidado"]
    dict_recibo["saldo_capital_despues_pago"] = max(0, int(deuda))
    return saldo_caja, mora_total
