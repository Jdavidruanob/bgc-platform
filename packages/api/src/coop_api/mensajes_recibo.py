"""Textos de WhatsApp que acompañan cada comprobante.

Son cortos a propósito: solo cuánto, qué letra y cuota, y el número de recibo.
El detalle completo va en la imagen del encabezado.

`PLANTILLAS` es la fuente única: es el mismo cuerpo que está registrado en Meta
(con sus {{n}}) y el que se usa como texto libre o en el enlace wa.me. Si se
cambia aquí, hay que cambiar también la plantilla en Meta y esperar que la
aprueben: la cantidad y el orden de las variables tienen que coincidir. Meta no
admite saltos de línea dentro de una variable.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from coop_core.utils.formato import format_miles_colombian_int

from coop_api.recibos.generador import LineaAporte, LineaPago

TipoMensaje = Literal["aporte", "pago", "combinado", "retiro", "credito"]

_CIERRE = "\n\n¡Que tengas un excelente día!"

PLANTILLAS: dict[TipoMensaje, str] = {
    "aporte": "Hola {{1}} 👋\n\nRecibimos tu aporte de *{{2}}*.\nEste es tu recibo N.º {{3}}." + _CIERRE,
    "pago": (
        "Hola {{1}} 👋\n\nRecibimos tu pago de *{{2}}* por la {{3}}.\nEste es tu recibo N.º {{4}}." + _CIERRE
    ),
    "combinado": (
        "Hola {{1}} 👋\n\nRecibimos tu aporte de *{{2}}* y tu pago de *{{3}}* por la {{4}}.\n"
        "Este es tu recibo N.º {{5}}." + _CIERRE
    ),
    "retiro": (
        "Hola {{1}} 👋\n\nRegistramos tu retiro de aportes por *{{2}}*.\nEste es tu recibo N.º {{3}}."
        + _CIERRE
    ),
    "credito": (
        "Hola {{1}} 👋\n\nRegistramos tu crédito de *{{2}}* a {{3}}.\n"
        "Esta es la liquidación de tu letra N.º {{4}}." + _CIERRE
    ),
}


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


def _aportes(aportes: Sequence[LineaAporte]) -> str:
    return pesos(sum(a.monto for a in aportes))


def _pagos(pagos: Sequence[LineaPago]) -> str:
    """Todo lo que pagó por sus créditos, con la mora."""
    return pesos(sum(p.abono_capital + p.interes + p.mora for p in pagos))


def _cuotas(pago: LineaPago) -> str:
    inicio, fin, total = pago.nro_cuota_inicio, pago.nro_cuota_fin, pago.total_cuotas_letra
    if isinstance(inicio, str):
        return f"letra {pago.letra_id}, abono a capital"
    if inicio == fin:
        return f"letra {pago.letra_id}, cuota {inicio} de {total}"
    return f"letra {pago.letra_id}, cuotas {inicio} a {fin} de {total}"


def _letras(pagos: Sequence[LineaPago]) -> str:
    """'letra 442, cuota 5 de 12' (la plantilla ya pone el 'por la')."""
    return " y la ".join(_cuotas(p) for p in pagos)


def mensaje_aporte(numero: int, aportes: Sequence[LineaAporte]) -> MensajeRecibo:
    return MensajeRecibo("aporte", (_aportes(aportes), str(numero)))


def mensaje_pago(numero: int, pagos: Sequence[LineaPago]) -> MensajeRecibo:
    return MensajeRecibo("pago", (_pagos(pagos), _letras(pagos), str(numero)))


def mensaje_combinado(
    numero: int, aportes: Sequence[LineaAporte], pagos: Sequence[LineaPago]
) -> MensajeRecibo:
    return MensajeRecibo("combinado", (_aportes(aportes), _pagos(pagos), _letras(pagos), str(numero)))


def mensaje_retiro(numero: int, monto: int) -> MensajeRecibo:
    return MensajeRecibo("retiro", (pesos(monto), str(numero)))


def mensaje_credito(letra_id: int, capital: int, n_cuotas: int) -> MensajeRecibo:
    cuotas = "1 cuota" if n_cuotas == 1 else f"{n_cuotas} cuotas"
    return MensajeRecibo("credito", (pesos(capital), cuotas, str(letra_id)))
