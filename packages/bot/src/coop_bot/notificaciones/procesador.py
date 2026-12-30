"""Procesador de la cola de notificaciones pendientes.

Lee `GET /notificaciones/pendientes`, envía cada una vía `Notificador` y
actualiza su estado con `PATCH /notificaciones/{id}`. Nunca bloquea el flujo
conversacional (ver ADR-010: "las notificaciones nunca son bloqueantes"): se
ejecuta como tarea periódica independiente (ver `main.py`), y el fallo de una
notificación puntual no aborta el procesamiento del resto de la cola.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field

from coop_contracts.notificador import Notificador, ParamsPlantilla, ParamsRecordatorio, PlantillaDetallada
from coop_contracts.respuestas import NotificacionPendiente

from coop_bot.api.cliente import ApiClient, ApiError
from coop_bot.pdf.generador import nombre_archivo_recibo

logger = logging.getLogger(__name__)


@dataclass
class EnvioRealizado:
    """Un envío que salió bien. `canal` distingue el envío real por WhatsApp
    ('cloud_api') del fallback que solo genera un link ('wa_me_link'): en ese
    segundo caso el socio TODAVÍA no recibió nada, hay que abrir el link.

    `documento_tipo` y `detalle` viajan desde la notificación original para
    que el aviso al operador (ver `_texto_aviso_operador` en `telegram.py`)
    pueda redactar un mensaje distinto según de qué se trata — un recordatorio
    de cuota no es un "comprobante", y confundirlos genera confusión real al
    operador (ver feedback del usuario)."""

    socio_nombre: str
    canal: str
    wa_me_url: str | None = None
    documento_tipo: str | None = None
    detalle: str | None = None

    @property
    def entregado(self) -> bool:
        """Solo el mock se da por entregado en el acto. Con Cloud API, Meta
        aceptar el mensaje NO es que llegó: el resultado real lo informa por
        webhook y se avisa aparte (ver `notificaciones.entregas`). Un link
        wa.me tampoco es una entrega, hay que abrirlo."""
        return self.canal not in ("wa_me_link", "cloud_api")

    @property
    def esperando_confirmacion(self) -> bool:
        return self.canal == "cloud_api"


@dataclass
class ResumenProcesamiento:
    enviadas: int = 0
    fallidas: int = 0
    errores: list[str] = field(default_factory=list)
    envios: list[EnvioRealizado] = field(default_factory=list)
    fallos: list[tuple[str, str | None]] = field(default_factory=list)


async def procesar_pendientes(cliente: ApiClient, notificador: Notificador) -> ResumenProcesamiento:
    resumen = ResumenProcesamiento()
    try:
        pendientes = await cliente.get_notificaciones_pendientes()
    except ApiError as exc:
        logger.warning("No se pudo consultar la cola de notificaciones: %s", exc.mensaje)
        resumen.errores.append(exc.mensaje)
        return resumen

    for notificacion in pendientes.notificaciones:
        await _procesar_una(cliente, notificador, notificacion, resumen)

    return resumen


async def _procesar_una(
    cliente: ApiClient,
    notificador: Notificador,
    notificacion: NotificacionPendiente,
    resumen: ResumenProcesamiento,
) -> None:
    documento = await _descargar_documento(cliente, notificacion)

    try:
        if documento is not None:
            contenido, nombre_archivo = documento
            resultado = await asyncio.to_thread(
                notificador.enviar_documento,
                notificacion.numero_e164,
                notificacion.texto,
                contenido,
                nombre_archivo,
                _params_plantilla(notificacion, await _detallada(cliente, notificacion)),
            )
        elif notificacion.documento_tipo == "recordatorio_cuota":
            resultado = await asyncio.to_thread(
                notificador.enviar_recordatorio,
                notificacion.numero_e164,
                notificacion.texto,
                _params_recordatorio(notificacion),
            )
        else:
            resultado = await asyncio.to_thread(
                notificador.enviar, notificacion.numero_e164, notificacion.texto
            )
    except Exception as exc:  # noqa: BLE001 - cualquier fallo del canal es recuperable
        logger.exception("El notificador lanzó una excepción para la notificación %s", notificacion.id)
        resumen.fallos.append((notificacion.socio_nombre, str(exc)))
        await _marcar(cliente, notificacion.id, "fallida", str(exc), resumen)
        return

    if resultado.exitoso:
        resumen.envios.append(
            EnvioRealizado(
                socio_nombre=notificacion.socio_nombre,
                canal=resultado.canal,
                wa_me_url=resultado.wa_me_url,
                documento_tipo=notificacion.documento_tipo,
                detalle=notificacion.detalle,
            )
        )
        await _marcar(cliente, notificacion.id, "enviada", None, resumen, resultado.mensaje_id)
    else:
        resumen.fallos.append((notificacion.socio_nombre, resultado.error))
        await _marcar(cliente, notificacion.id, "fallida", resultado.error, resumen)


_DOCUMENTO_POR_TIPO = {"recibo": "recibo", "liquidacion": "liquidación"}


async def _detallada(cliente: ApiClient, notificacion: NotificacionPendiente) -> PlantillaDetallada | None:
    """Datos e imagen del comprobante. None si el API no los trae
    (notificaciones viejas) o la imagen no se pudo generar: se manda entonces
    la plantilla sencilla, que siempre funciona."""
    try:
        datos = json.loads(notificacion.detalle or "")
        tipo, variables = str(datos["tipo"]), [str(v) for v in datos["variables"]]
    except (ValueError, KeyError, TypeError):
        return None
    if notificacion.documento_tipo is None or notificacion.documento_id is None:
        return None
    try:
        imagen = await cliente.descargar_imagen(notificacion.documento_tipo, notificacion.documento_id)
    except ApiError:
        logger.warning("Sin imagen para la notificación %s", notificacion.id, exc_info=True)
        return None
    if imagen is None:
        return None
    return PlantillaDetallada(
        tipo=tipo, variables=variables, imagen=imagen, boton_payload=f"doc:{notificacion.id}"
    )


def _params_plantilla(
    notificacion: NotificacionPendiente, detallada: PlantillaDetallada | None
) -> ParamsPlantilla | None:
    """Variables de la plantilla de Meta. None si la notificación no trae el
    resumen de una línea (notificaciones viejas, anteriores a la plantilla):
    en ese caso se manda como texto libre."""
    if not notificacion.detalle:
        return None
    partes = notificacion.socio_nombre.strip().split()
    nombre = partes[0].capitalize() if partes else "socio"
    documento = _DOCUMENTO_POR_TIPO.get(notificacion.documento_tipo or "", "recibo")
    return ParamsPlantilla(nombre=nombre, documento=documento, detallada=detallada)


def _params_recordatorio(notificacion: NotificacionPendiente) -> ParamsRecordatorio | None:
    """Variables del recordatorio de mora próxima. `detalle` guarda un JSON
    de una sola línea con los datos de la cuota (ver `recordatorios_wire.py`
    en la API). None si falta o no se puede leer (no debería pasar para este
    tipo, pero así el procesador nunca revienta): en ese caso se manda como
    texto libre."""
    if not notificacion.detalle:
        return None
    try:
        datos = json.loads(notificacion.detalle)
    except ValueError:
        logger.warning("detalle de la notificación %s no es JSON válido", notificacion.id)
        return None
    partes = notificacion.socio_nombre.strip().split()
    nombre = partes[0].capitalize() if partes else "socio"
    return ParamsRecordatorio(
        nombre=nombre,
        numero_cuota=str(datos.get("numero_cuota", "")),
        numero_letra=str(datos.get("numero_letra", "")),
        fecha_pago_cuota=str(datos.get("fecha_pago_cuota", "")),
        fecha_mora=str(datos.get("fecha_mora", "")),
        monto_mora=str(datos.get("monto_mora", "")),
    )


async def _descargar_documento(
    cliente: ApiClient, notificacion: NotificacionPendiente
) -> tuple[bytes, str] | None:
    """Trae el PDF a adjuntar, si la notificación tiene uno. None si es de solo
    texto, o si el documento ya no está disponible (se manda solo el texto)."""
    if notificacion.documento_tipo is None or notificacion.documento_id is None:
        return None

    try:
        if notificacion.documento_tipo == "recibo":
            pdf = await cliente.descargar_pdf_recibo(notificacion.documento_id)
            numero, fecha = await cliente.info_recibo(notificacion.documento_id)
            nombre = nombre_archivo_recibo(numero, fecha)
        elif notificacion.documento_tipo == "liquidacion":
            pdf = await cliente.descargar_pdf_liquidacion(notificacion.documento_id)
            nombre = f"Liquidacion_letra_{notificacion.documento_id}.pdf"
        else:
            return None
    except ApiError:
        logger.warning(
            "No se pudo descargar el documento de la notificación %s", notificacion.id, exc_info=True
        )
        return None

    if pdf is None:
        return None
    return pdf, nombre


async def _marcar(
    cliente: ApiClient,
    notificacion_id: int,
    estado: str,
    error: str | None,
    resumen: ResumenProcesamiento,
    wamid: str | None = None,
) -> None:
    try:
        await cliente.patch_notificacion(notificacion_id, estado, error, wamid)
    except ApiError as exc:
        logger.warning(
            "No se pudo actualizar el estado de la notificación %s: %s",
            notificacion_id,
            exc.mensaje,
        )
        resumen.errores.append(exc.mensaje)
        return

    if estado == "enviada":
        resumen.enviadas += 1
    else:
        resumen.fallidas += 1
        if error:
            resumen.errores.append(error)
