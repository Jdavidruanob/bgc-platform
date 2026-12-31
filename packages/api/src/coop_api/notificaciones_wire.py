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

from coop_core.db.connection import DbConnection
from coop_core.repositories.notificaciones_repo import NotificacionesRepository
from coop_core.repositories.socios_repo import SociosRepository
from coop_core.utils.numeracion import numero_de_recibo
from coop_core.utils.telefono import derivar_whatsapp_e164

from coop_api import mensajes_recibo
from coop_api.mensajes_recibo import MensajeRecibo
from coop_api.recibos import wire as recibos_wire
from coop_api.recibos.generador import LineaAporte, LineaPago, SocioBasico

logger = logging.getLogger(__name__)

_CIERRE = "¡Que tengas un excelente día!"

# Palabra genérica para {{2}} de la plantilla sencilla ("Aqui tienes tu {{2}}."),
# según el tipo de documento adjunto.
_DOCUMENTO_POR_TIPO = {"recibo": "recibo", "liquidacion": "liquidación"}

_SIN_SOCIO = SocioBasico("", "")  # el mensaje no nombra a los socios de cada línea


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
        detalle = _detalle(mensaje, nombre)
    # Se crea como BORRADOR: no se envía hasta que el administrador lo apruebe
    # desde el chat del bot (ver ADR-010 y el flujo de confirmación).
    repo.create(socio_id, numero, texto, documento_tipo, documento_id, detalle, estado="borrador")


def _detalle(mensaje: MensajeRecibo, nombre: str) -> str:
    return json.dumps({"tipo": mensaje.tipo, "variables": mensaje.con_nombre(nombre)}, ensure_ascii=False)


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
            [recibos_wire.linea_aporte(a) for a in resultado["aportes"]],
        )
    )
    _notificar_recibo(db, recibi_de, recibo_id, mensaje)


def notificar_retiro(db: DbConnection, resultado: dict[str, Any], socio: dict[str, Any]) -> None:
    recibo_id = int(resultado["recibo_id"])
    mensaje = _armar(
        lambda: mensajes_recibo.mensaje_retiro(
            numero_de_recibo(db, recibo_id),
            int(resultado["monto"]),
        )
    )
    _notificar_recibo(db, socio, recibo_id, mensaje)


def notificar_pagos(db: DbConnection, resultado: dict[str, Any], recibi_de: dict[str, Any]) -> None:
    recibo_id = int(resultado["recibo_id"])
    mensaje = _armar(
        lambda: mensajes_recibo.mensaje_pago(
            numero_de_recibo(db, recibo_id),
            recibos_wire.lineas_pago(db, resultado),
        )
    )
    _notificar_recibo(db, recibi_de, recibo_id, mensaje)


def notificar_combinado(db: DbConnection, resultado: dict[str, Any], recibi_de: dict[str, Any]) -> None:
    recibo_id = int(resultado["recibo_id"])
    mensaje = _armar(
        lambda: mensajes_recibo.mensaje_combinado(
            numero_de_recibo(db, recibo_id),
            [recibos_wire.linea_aporte(a) for a in resultado["aportes"]],
            recibos_wire.lineas_pago(db, resultado),
        )
    )
    _notificar_recibo(db, recibi_de, recibo_id, mensaje)


def notificar_credito_nuevo(db: DbConnection, resultado: dict[str, Any]) -> None:
    """El crédito no genera fila en `recibos`, pero sí una liquidación: se
    adjunta esa (documento_tipo='liquidacion', documento_id=letra_id)."""
    repo = NotificacionesRepository(db)
    letra_id = int(resultado["letra_id"])
    mensaje = _armar(
        lambda: mensajes_recibo.mensaje_credito(
            letra_id, int(resultado["capital"]), int(resultado["n_cuotas"])
        )
    )
    for s in resultado["socios"]:
        socio_id = int(s["id"])
        _encolar(repo, socio_id, _socio_por_id(db, socio_id), "liquidacion", letra_id, mensaje)


def completar(db: DbConnection, notificacion: dict[str, Any]) -> dict[str, Any]:
    """Los recibos que se envían desde la app de escritorio se encolan sin los
    datos de la plantilla (`detalle` = "recibo"): se arman aquí con lo guardado,
    para que también lleguen con la imagen. Si no se puede, queda como estaba y
    se manda la plantilla sencilla con el PDF. Las liquidaciones no se tocan:
    van solo en PDF."""
    if notificacion.get("detalle") != "recibo" or notificacion.get("documento_id") is None:
        return notificacion
    try:
        mensaje = _mensaje_de_recibo_guardado(db, int(notificacion["documento_id"]))
    except Exception:
        logger.exception("No se pudieron armar los datos de la notificación %s", notificacion["id"])
        return notificacion
    if mensaje is None:
        return notificacion
    nombre = _primer_nombre(notificacion.get("nombres")) or "socio"
    return {**notificacion, "texto": mensaje.texto(nombre), "detalle": _detalle(mensaje, nombre)}


def _mensaje_de_recibo_guardado(db: DbConnection, recibo_id: int) -> MensajeRecibo | None:
    cursor = db.cursor()
    cursor.execute(
        """
        SELECT d.tipo_operacion, d.monto, d.credito_letra, d.nro_cuota, c.no_cuotas
        FROM detalle_recibo d
        LEFT JOIN creditos c ON c.letra = d.credito_letra
        WHERE d.recibo_id = %s
        ORDER BY d.id
        """,
        (recibo_id,),
    )
    aportes: list[LineaAporte] = []
    retiros: list[int] = []
    letras: dict[int, dict[str, Any]] = {}
    for tipo, monto, letra, nro_cuota, no_cuotas in cursor.fetchall():
        if tipo == "aporte":
            aportes.append(LineaAporte(_SIN_SOCIO, int(monto), 0, 0))
        elif tipo == "retiro":
            retiros.append(int(monto))
        elif tipo in ("pago_credito", "abono_capital"):
            datos = letras.setdefault(int(letra), {"total": 0, "cuotas": [], "de": int(no_cuotas or 0)})
            datos["total"] += int(monto)
            if tipo == "pago_credito" and nro_cuota:
                datos["cuotas"].append(int(nro_cuota))
        else:
            return None  # salario o devolución total: no tienen plantilla propia

    # El mensaje solo usa el total de cada letra (capital + interés + mora), que
    # es lo que guarda `monto`; por eso va completo en un solo campo.
    pagos = [
        LineaPago(
            socio=_SIN_SOCIO,
            letra_id=letra,
            nro_cuota_inicio=min(d["cuotas"], default="ABONO"),
            nro_cuota_fin=max(d["cuotas"], default="ABONO"),
            total_cuotas_letra=d["de"],
            saldo_capital_antes=0,
            abono_capital=d["total"],
            interes=0,
            saldo_capital_despues=0,
        )
        for letra, d in letras.items()
    ]
    numero = numero_de_recibo(db, recibo_id)
    if retiros:
        return None if aportes or pagos else mensajes_recibo.mensaje_retiro(numero, sum(retiros))
    if aportes and pagos:
        return mensajes_recibo.mensaje_combinado(numero, aportes, pagos)
    if aportes:
        return mensajes_recibo.mensaje_aporte(numero, aportes)
    return mensajes_recibo.mensaje_pago(numero, pagos) if pagos else None
