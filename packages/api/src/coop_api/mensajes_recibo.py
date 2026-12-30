"""Textos de WhatsApp que acompañan cada comprobante, con sus datos.

`PLANTILLAS` es la fuente única: es el mismo cuerpo que está registrado en Meta
(con sus {{n}}) y el que se usa como texto libre o en el enlace wa.me. Si se
cambia aquí, hay que cambiar también la plantilla en Meta y esperar que la
aprueben: la cantidad y el orden de las variables tienen que coincidir.

Meta no admite saltos de línea dentro de una variable, por eso cada dato va en
la suya, y no permite partes opcionales: lo que solo aparece a veces (la mora)
se agrega dentro de la variable del total.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from coop_core.utils.formato import format_miles_colombian_int

from coop_api.recibos.generador import LineaAporte, LineaPago

TipoMensaje = Literal["aporte", "pago", "combinado", "retiro", "credito"]

_CIERRE = "El documento completo está en la imagen. Si lo necesitas en PDF, toca el botón de abajo."

PLANTILLAS: dict[TipoMensaje, str] = {
    "aporte": (
        "Hola {{1}} 👋\n\nRegistramos tu aporte. Estos son los datos de tu recibo:\n\n"
        "*Recibo N.º:* {{2}}\n*Fecha:* {{3}}\n*Aportes:* {{4}}\n"
        "*Gastos de administración:* {{5}}\n*Total recibido:* {{6}}\n\n" + _CIERRE
    ),
    "pago": (
        "Hola {{1}} 👋\n\nRegistramos tu pago de crédito. Estos son los datos de tu recibo:\n\n"
        "*Recibo N.º:* {{2}}\n*Fecha:* {{3}}\n*Pago:* {{4}}\n"
        "*Total recibido:* {{5}}\n*Saldo del crédito:* {{6}}\n\n" + _CIERRE
    ),
    "combinado": (
        "Hola {{1}} 👋\n\nRegistramos tu aporte y tu pago de crédito. "
        "Estos son los datos de tu recibo:\n\n"
        "*Recibo N.º:* {{2}}\n*Fecha:* {{3}}\n*Aportes:* {{4}}\n*Pago de crédito:* {{5}}\n"
        "*Gastos de administración:* {{6}}\n*Total recibido:* {{7}}\n*Saldo del crédito:* {{8}}\n\n" + _CIERRE
    ),
    "retiro": (
        "Hola {{1}} 👋\n\nRegistramos tu retiro de aportes. Estos son los datos de tu recibo:\n\n"
        "*Recibo N.º:* {{2}}\n*Fecha:* {{3}}\n*Valor retirado:* {{4}}\n"
        "*Saldo de aportes:* {{5}}\n\n" + _CIERRE
    ),
    "credito": (
        "Hola {{1}} 👋\n\nRegistramos tu crédito. Estos son los datos de tu liquidación:\n\n"
        "*Letra N.º:* {{2}}\n*Fecha:* {{3}}\n*Valor del crédito:* {{4}}\n"
        "*Número de cuotas:* {{5}}\n*Primera cuota:* {{6}}\n\n" + _CIERRE
    ),
}

_MESES = [
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
]


@dataclass(frozen=True)
class MensajeRecibo:
    """Tipo de plantilla y sus variables, en orden y SIN el nombre ({{1}}),
    que depende de a quién se le manda."""

    tipo: TipoMensaje
    variables: tuple[str, ...]

    def con_nombre(self, nombre: str) -> list[str]:
        return [nombre, *self.variables]

    def texto(self, nombre: str) -> str:
        valores = self.con_nombre(nombre)
        return re.sub(r"\{\{(\d+)\}\}", lambda m: valores[int(m.group(1)) - 1], PLANTILLAS[self.tipo])


def pesos(valor: int) -> str:
    return f"${format_miles_colombian_int(valor)}"


def fecha_larga(fecha: date) -> str:
    return f"{fecha.day} de {_MESES[fecha.month - 1]} de {fecha.year}"


def _y(partes: Sequence[str]) -> str:
    """['a', 'b', 'c'] → 'a, b y c'."""
    return partes[0] if len(partes) == 1 else f"{', '.join(partes[:-1])} y {partes[-1]}"


def _aportes(aportes: Sequence[LineaAporte]) -> str:
    """'$50.000' o, si es de varios, '$100.000 ($50.000 de Jose y $50.000 de Ana)'."""
    total = pesos(sum(a.monto for a in aportes))
    if len(aportes) == 1:
        return total
    partes = [f"{pesos(a.monto)} de {a.socio.nombres.split()[0].capitalize()}" for a in aportes]
    return f"{total} ({_y(partes)})"


def _cuotas(pago: LineaPago) -> str:
    inicio, fin, total = pago.nro_cuota_inicio, pago.nro_cuota_fin, pago.total_cuotas_letra
    if isinstance(inicio, str):
        return f"letra {pago.letra_id}, abono a capital"
    if inicio == fin:
        return f"letra {pago.letra_id}, cuota {inicio} de {total}"
    return f"letra {pago.letra_id}, cuotas {inicio} a {fin} de {total}"


def _pagos(pagos: Sequence[LineaPago]) -> str:
    """'$116.000 (letra 442, cuota 5 de 12)'. La mora no va aquí sino en el total."""
    return _y([f"{pesos(p.abono_capital + p.interes)} ({_cuotas(p)})" for p in pagos])


def _saldos(pagos: Sequence[LineaPago]) -> str:
    if len(pagos) == 1:
        return pesos(pagos[0].saldo_capital_despues)
    return _y([f"{pesos(p.saldo_capital_despues)} (letra {p.letra_id})" for p in pagos])


def _total(subtotal: int, pagos: Sequence[LineaPago]) -> str:
    mora = sum(p.mora for p in pagos)
    total = subtotal + sum(p.abono_capital + p.interes for p in pagos) + mora
    return f"{pesos(total)} (incluye {pesos(mora)} de mora)" if mora else pesos(total)


def mensaje_aporte(numero: int, fecha: date, aportes: Sequence[LineaAporte], gastos: int) -> MensajeRecibo:
    total = sum(a.monto for a in aportes) + gastos
    return MensajeRecibo(
        "aporte", (str(numero), fecha_larga(fecha), _aportes(aportes), pesos(gastos), pesos(total))
    )


def mensaje_pago(numero: int, fecha: date, pagos: Sequence[LineaPago]) -> MensajeRecibo:
    return MensajeRecibo(
        "pago", (str(numero), fecha_larga(fecha), _pagos(pagos), _total(0, pagos), _saldos(pagos))
    )


def mensaje_combinado(
    numero: int, fecha: date, aportes: Sequence[LineaAporte], pagos: Sequence[LineaPago], gastos: int
) -> MensajeRecibo:
    return MensajeRecibo(
        "combinado",
        (
            str(numero),
            fecha_larga(fecha),
            _aportes(aportes),
            _pagos(pagos),
            pesos(gastos),
            _total(sum(a.monto for a in aportes) + gastos, pagos),
            _saldos(pagos),
        ),
    )


def mensaje_retiro(numero: int, fecha: date, monto: int, saldo: int) -> MensajeRecibo:
    return MensajeRecibo("retiro", (str(numero), fecha_larga(fecha), pesos(monto), pesos(saldo)))


def mensaje_credito(
    letra_id: int, fecha: date, capital: int, n_cuotas: int, valor_primera: int, vence_primera: date
) -> MensajeRecibo:
    return MensajeRecibo(
        "credito",
        (
            str(letra_id),
            fecha_larga(fecha),
            pesos(capital),
            str(n_cuotas),
            f"{pesos(valor_primera)}, vence el {fecha_larga(vence_primera)}",
        ),
    )
