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
    dinero_abono: int,
    hoy: date,
    tasa_mora: float,
    cobrar_mora: bool = True,
) -> dict[str, Any]:
    nombre = f"{socio_data['nombres']} {socio_data['apellidos']}"
    pendientes = liquidaciones.find_pending_with_reference(letra_id)
    vencidas: list[dict[str, Any]] = []
    for cuota in pendientes:
        # Una cuota marcada a mano en la liquidación NO es vencida, sin importar
        # la fecha: la marca del operador es la que manda.
        if cuota["mora_exenta"]:
            continue
        if not esta_vencida(cuota["fecha_referencia"], hoy):
            break
        base = int(cuota["valor_cuota"]) + int(cuota["interes_mes"])
        mora = (
            calculate_mora(str(cuota["fecha_vencimiento"]), hoy, int(cuota["valor_cuota"]), tasa_mora)
            if cobrar_mora
            else 0
        )
        vencidas.append({"data": cuota, "costo_total": base + mora, "monto_base": base, "mora": mora})

    # El abono a capital dicho nunca se reduce: primero salda el CAPITAL de las
    # cuotas vencidas (en orden, porque ya se deben) y lo que sobra es el abono
    # real a cuotas futuras. El interés (y la mora) de cada vencida se cobra
    # aparte, encima, jamás restado de lo dicho.
    temp_capital = dinero_abono
    for i, v in enumerate(vencidas):
        capital_cuota = int(v["data"]["valor_cuota"])
        if temp_capital < capital_cuota:
            if i == 0:
                raise ValueError(
                    f"Abono insuficiente para {nombre} (Letra {letra_id}): "
                    f"no cubre el capital (${capital_cuota:,}) de la cuota "
                    f"vencida #{v['data']['nro_cuota']}."
                )
            raise ValueError(
                f"Abono incompleto en letra {letra_id} para {nombre}. "
                f"No alcanza para cubrir el capital de la cuota vencida #{v['data']['nro_cuota']}."
            )
        temp_capital -= capital_cuota

    deuda = liquidaciones.get_current_debt(letra_id)
    cap_vencidas = sum(int(v["data"]["valor_cuota"]) for v in vencidas)
    capital_puro = min(temp_capital, deuda - cap_vencidas)

    cap_total_aplicado = capital_puro + cap_vencidas
    mensajes: list[str] = []
    if cap_total_aplicado > 0:
        mensajes.append(f"Abono Capital: ${cap_total_aplicado:,}")
    for v in vencidas:
        interes = int(v["data"]["interes_mes"])
        etiqueta = f"Cuota #{v['data']['nro_cuota']} vencida: se cobra su interés ${interes:,}"
        if v["mora"] > 0:
            etiqueta += f" + ${v['mora']:,} de mora"
        mensajes.append(etiqueta)
    return {
        "tipo": "ABONO_CASCADA",
        "socio_data": socio_data,
        "letra_id": letra_id,
        "vencidas": vencidas,
        "capital_puro": capital_puro,
        "mensajes": mensajes,
    }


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
