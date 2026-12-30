"""Encola notificaciones de WhatsApp a los socios cuando se registra una
operación. Se llama desde cada endpoint de `operaciones.py` justo antes de
`db.commit()`, en la misma transacción — si la operación falla, no queda una
notificación huérfana.

Cada notificación guarda dos versiones del mismo aviso:

- `detalle`: JSON de una línea con el tipo de plantilla de Meta y sus variables
  en orden (`{"tipo": "aporte", "variables": ["Pedro", "27", ...]}`, ver
  `coop_api.mensajes_recibo`). Si por algo no se pudo armar, queda la palabra
  genérica del documento ("recibo" o "liquidación") y el bot usa la plantilla
  sencilla de siempre.
- `texto`: el mensaje completo ya redactado, que se usa cuando se envía como
  texto libre o cuando se cae al fallback wa.me.

Las notificaciones se crean como BORRADOR: no se envían solas. El bot le
pregunta al administrador si desea mandarle el comprobante al socio y, solo si
confirma, las aprueba (borrador → pendiente) para que el procesador las envíe.

Nunca bloquea ni falla la operación: si un socio no tiene número derivable, se
salta en silencio (no todos los socios tienen WhatsApp registrado aún).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from coop_core.config.papeleria import PAPELERIA_POR_APORTE
from coop_core.db.connection import DbConnection
from coop_core.repositories.notificaciones_repo import NotificacionesRepository
from coop_core.repositories.socios_repo import SociosRepository
from coop_core.utils.numeracion import numero_de_recibo
from coop_core.utils.telefono import derivar_whatsapp_e164

from coop_api import mensajes_recibo
from coop_api.mensajes_recibo import MensajeRecibo
from coop_api.recibos import wire as recibos_wire

logger = logging.getLogger(__name__)

_CIERRE = "¡Que tengas un excelente día!"

# Palabra genérica para {{2}} de la plantilla sencilla ("Aqui tienes tu {{2}}."),
# según el tipo de documento adjunto.
_DOCUMENTO_POR_TIPO = {"recibo": "recibo", "liquidacion": "liquidación"}


def _primer_nombre(nombres: Any) -> str:
    """'Pedro Antonio' → 'Pedro'. El saludo suena más natural con un solo
    nombre; si viene vacío se saluda sin nombre."""
    partes = str(nombres or "").strip().split()
    return partes[0].capitalize() if partes else ""


def _mensaje(nombres: Any, documento: str) -> str:
    """Mensaje sencillo, sin datos: solo si no se pudo armar el detallado."""
    nombre = _primer_nombre(nombres)
    saludo = f"Hola {nombre} 👋" if nombre else "Hola 👋"
    return f"{saludo}\n\nAqui tienes tu {documento}.\n\n{_CIERRE}"


def _numero_de(socio: dict[str, Any]) -> str | None:
    return derivar_whatsapp_e164(
        socio.get("whatsapp_e164") if isinstance(socio, dict) else None,
        socio.get("celular") if isinstance(socio, dict) else None,
    )


def _socio_por_id(db: DbConnection, socio_id: int) -> dict[str, Any] | None:
    return SociosRepository(db).find_by_id(socio_id)


def _encolar(
    repo: NotificacionesRepository,
    socio_id: int,
    socio: dict[str, Any] | None,
    documento_tipo: str,
    documento_id: int,
    mensaje: MensajeRecibo | None,
) -> None:
    if socio is None:
        return
    numero = _numero_de(socio)
    if numero is None:
        return
    documento = _DOCUMENTO_POR_TIPO[documento_tipo]
    if mensaje is None:
        texto, detalle = _mensaje(socio.get("nombres"), documento), documento
    else:
        nombre = _primer_nombre(socio.get("nombres")) or "socio"
        texto = mensaje.texto(nombre)
        detalle = json.dumps(
            {"tipo": mensaje.tipo, "variables": mensaje.con_nombre(nombre)}, ensure_ascii=False
        )
    # Se crea como BORRADOR: no se envía hasta que el administrador lo apruebe
    # desde el chat del bot (ver ADR-010 y el flujo de confirmación).
    repo.create(socio_id, numero, texto, documento_tipo, documento_id, detalle, estado="borrador")


def _armar(constructor: Callable[[], MensajeRecibo]) -> MensajeRecibo | None:
    """La operación ya movió dinero cuando se arma el mensaje: un error aquí
    nunca puede hacerla parecer fallida. Se avisa con el mensaje sencillo."""
    try:
        return constructor()
    except Exception:
        logger.exception("No se pudo armar el mensaje detallado; se usa el sencillo")
        return None


def _notificar_recibo(
    db: DbConnection, recibi_de: dict[str, Any], recibo_id: int, mensaje: MensajeRecibo | None
) -> None:
    """Encola UNA sola notificación por recibo, dirigida únicamente al socio
    que aparece como 'recibí de'. Un recibo puede tener varias líneas (p. ej.
    un aporte familiar registra una por cada miembro), pero solo quien
    entregó el dinero debe recibir el WhatsApp — nunca los demás socios que
    aparecen como líneas del mismo recibo."""
    repo = NotificacionesRepository(db)
    _encolar(repo, int(recibi_de["id"]), recibi_de, "recibo", recibo_id, mensaje)


def notificar_aportes(db: DbConnection, resultado: dict[str, Any], recibi_de: dict[str, Any]) -> None:
    recibo_id = int(resultado["recibo_id"])
    mensaje = _armar(
        lambda: mensajes_recibo.mensaje_aporte(
            numero_de_recibo(db, recibo_id),
            recibos_wire.a_date(resultado["fecha"]),
            [recibos_wire.linea_aporte(a) for a in resultado["aportes"]],
            PAPELERIA_POR_APORTE * int(resultado["count_cobrables"]),
        )
    )
    _notificar_recibo(db, recibi_de, recibo_id, mensaje)


def notificar_retiro(db: DbConnection, resultado: dict[str, Any], socio: dict[str, Any]) -> None:
    recibo_id = int(resultado["recibo_id"])
    mensaje = _armar(
        lambda: mensajes_recibo.mensaje_retiro(
            numero_de_recibo(db, recibo_id),
            recibos_wire.a_date(resultado["fecha"]),
            int(resultado["monto"]),
            int(resultado["saldo_nuevo"]),
        )
    )
    _notificar_recibo(db, socio, recibo_id, mensaje)


def notificar_pagos(db: DbConnection, resultado: dict[str, Any], recibi_de: dict[str, Any]) -> None:
    recibo_id = int(resultado["recibo_id"])
    mensaje = _armar(
        lambda: mensajes_recibo.mensaje_pago(
            numero_de_recibo(db, recibo_id),
            recibos_wire.a_date(resultado["fecha"]),
            recibos_wire.lineas_pago(db, resultado),
        )
    )
    _notificar_recibo(db, recibi_de, recibo_id, mensaje)


def notificar_combinado(
    db: DbConnection, resultado: dict[str, Any], recibi_de: dict[str, Any], n_cobrables: int
) -> None:
    recibo_id = int(resultado["recibo_id"])
    mensaje = _armar(
        lambda: mensajes_recibo.mensaje_combinado(
            numero_de_recibo(db, recibo_id),
            recibos_wire.a_date(resultado["fecha"]),
            [recibos_wire.linea_aporte(a) for a in resultado["aportes"]],
            recibos_wire.lineas_pago(db, resultado),
            PAPELERIA_POR_APORTE * n_cobrables,
        )
    )
    _notificar_recibo(db, recibi_de, recibo_id, mensaje)


def _mensaje_credito(resultado: dict[str, Any]) -> MensajeRecibo:
    primera = resultado["tabla_amortizacion"][0]
    return mensajes_recibo.mensaje_credito(
        int(resultado["letra_id"]),
        recibos_wire.a_date(resultado["fecha"]),
        int(resultado["capital"]),
        int(resultado["n_cuotas"]),
        int(primera["cuota_mensual"]),
        recibos_wire.a_date(primera["fecha_vencimiento"]),
    )


def notificar_credito_nuevo(db: DbConnection, resultado: dict[str, Any]) -> None:
    """El crédito no genera fila en `recibos`, pero sí una liquidación: se
    adjunta esa (documento_tipo='liquidacion', documento_id=letra_id)."""
    repo = NotificacionesRepository(db)
    letra_id = int(resultado["letra_id"])
    mensaje = _armar(lambda: _mensaje_credito(resultado))
    for s in resultado["socios"]:
        socio_id = int(s["id"])
        _encolar(repo, socio_id, _socio_por_id(db, socio_id), "liquidacion", letra_id, mensaje)
