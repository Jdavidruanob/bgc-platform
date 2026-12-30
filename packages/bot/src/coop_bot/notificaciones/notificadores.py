"""Implementaciones de `Notificador` (ver ADR-010 y `coop_contracts.notificador`).

`MockNotificador` ya viene implementado en `coop_contracts.notificador` y se
usa tal cual en tests. Aquí solo viven las dos implementaciones que le
corresponden a Dev B: el canal real (Meta Cloud API) y su fallback (wa.me).

`Notificador.enviar` es síncrono por contrato (así lo define `coop_contracts`),
así que estas implementaciones usan clientes HTTP síncronos. El procesador de
la cola (`notificaciones.procesador`) es quien se encarga de no bloquear el
event loop al llamarlas.
"""

from __future__ import annotations

import logging
import urllib.parse
from typing import Any

import httpx
from coop_contracts.notificador import (
    Notificador,
    ParamsPlantilla,
    ParamsRecordatorio,
    PlantillaDetallada,
    ResultadoEnvio,
)

from coop_bot.config import Config

logger = logging.getLogger(__name__)


class CloudApiNotificador:
    """Envía mensajes de texto vía Meta WhatsApp Cloud API.

    Nota: los mensajes proactivos fuera de la ventana de servicio al cliente
    de 24h requieren plantillas de utilidad aprobadas por Meta (ver
    ADR-010). Esta implementación envía texto libre; si Meta la rechaza por
    no usar plantilla, `enviar` devuelve `exitoso=False` y el procesador de
    la cola recurre al fallback wa.me.
    """

    _BASE_URL = "https://graph.facebook.com"
    _VERSION = "v20.0"

    def __init__(
        self,
        token: str,
        phone_number_id: str,
        *,
        plantilla: str | None = None,
        plantilla_idioma: str = "es",
        plantilla_recordatorio: str | None = None,
        plantillas_recibo: dict[str, str] | None = None,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._phone_number_id = phone_number_id
        self._plantilla = plantilla
        self._plantilla_idioma = plantilla_idioma
        self._plantilla_recordatorio = plantilla_recordatorio
        self._plantillas_recibo = plantillas_recibo or {}
        self._client = httpx.Client(
            base_url=self._BASE_URL,
            timeout=timeout,
            transport=transport,
            headers={"Authorization": f"Bearer {token}"},
        )

    def enviar(self, numero_e164: str, texto: str) -> ResultadoEnvio:
        payload = {
            "messaging_product": "whatsapp",
            "to": numero_e164.removeprefix("+"),
            "type": "text",
            "text": {"body": texto},
        }
        try:
            respuesta = self._client.post(f"/{self._VERSION}/{self._phone_number_id}/messages", json=payload)
        except httpx.HTTPError as exc:
            return ResultadoEnvio(exitoso=False, canal="cloud_api", error=str(exc))

        if respuesta.is_error:
            return ResultadoEnvio(exitoso=False, canal="cloud_api", error=_extraer_error_meta(respuesta))
        return _resultado_aceptado(respuesta, numero_e164)

    def enviar_documento(
        self,
        numero_e164: str,
        texto: str,
        contenido: bytes,
        nombre_archivo: str,
        plantilla: ParamsPlantilla | None = None,
    ) -> ResultadoEnvio:
        """Sube el PDF a Meta (endpoint /media) y lo manda adjunto. Dos llamadas
        HTTP porque Cloud API no acepta el binario inline en el mensaje.

        Si hay plantilla configurada se envía como `type: template` con el PDF
        en el encabezado, que es lo único que Meta permite para escribirle a un
        socio que no ha escrito en las últimas 24h. Si no, se manda como
        documento con texto libre (solo llega dentro de esa ventana de 24h).

        Si hay una plantilla con los datos del recibo para esa operación se
        intenta primero esa; si Meta la rechaza, se sigue con la sencilla.
        """
        if plantilla is not None and plantilla.detallada is not None:
            detallada = plantilla.limpiar().detallada
            nombre_plantilla = self._plantillas_recibo.get(plantilla.detallada.tipo)
            if detallada is not None and nombre_plantilla:
                resultado = self._enviar_detallada(numero_e164, nombre_plantilla, detallada)
                if resultado is not None:
                    return resultado

        try:
            subida = self._client.post(
                f"/{self._VERSION}/{self._phone_number_id}/media",
                data={"messaging_product": "whatsapp", "type": "application/pdf"},
                files={"file": (nombre_archivo, contenido, "application/pdf")},
            )
        except httpx.HTTPError as exc:
            return ResultadoEnvio(exitoso=False, canal="cloud_api", error=str(exc))

        if subida.is_error:
            return ResultadoEnvio(exitoso=False, canal="cloud_api", error=_extraer_error_meta(subida))

        media_id = subida.json().get("id")
        if not media_id:
            return ResultadoEnvio(exitoso=False, canal="cloud_api", error="Meta no devolvió media id")

        destino = numero_e164.removeprefix("+")
        if self._plantilla and plantilla is not None:
            payload = self._payload_plantilla(destino, media_id, nombre_archivo, plantilla.limpiar())
        else:
            payload = {
                "messaging_product": "whatsapp",
                "to": destino,
                "type": "document",
                "document": {"id": media_id, "filename": nombre_archivo, "caption": texto},
            }

        try:
            respuesta = self._client.post(f"/{self._VERSION}/{self._phone_number_id}/messages", json=payload)
        except httpx.HTTPError as exc:
            return ResultadoEnvio(exitoso=False, canal="cloud_api", error=str(exc))

        if respuesta.is_error:
            return ResultadoEnvio(exitoso=False, canal="cloud_api", error=_extraer_error_meta(respuesta))
        return _resultado_aceptado(respuesta, numero_e164)

    def _enviar_detallada(
        self, numero_e164: str, nombre_plantilla: str, params: PlantillaDetallada
    ) -> ResultadoEnvio | None:
        """Imagen del recibo + datos + botón. None si se puede intentar con la
        plantilla sencilla sin riesgo de duplicar: falló la subida, o Meta
        rechazó el mensaje (4xx). Ante un error de red o un 5xx al mandar el
        mensaje no se sabe si salió, así que se reporta como fallo."""
        try:
            subida = self._client.post(
                f"/{self._VERSION}/{self._phone_number_id}/media",
                data={"messaging_product": "whatsapp", "type": "image/png"},
                files={"file": ("recibo.png", params.imagen, "image/png")},
            )
        except httpx.HTTPError as exc:
            logger.warning("No se pudo subir la imagen del recibo (%s); uso la plantilla sencilla", exc)
            return None
        media_id = None if subida.is_error else subida.json().get("id")
        if not media_id:
            logger.warning("Meta no aceptó la imagen del recibo; uso la plantilla sencilla")
            return None

        payload = {
            "messaging_product": "whatsapp",
            "to": numero_e164.removeprefix("+"),
            "type": "template",
            "template": {
                "name": nombre_plantilla,
                "language": {"code": self._plantilla_idioma},
                "components": [
                    {"type": "header", "parameters": [{"type": "image", "image": {"id": media_id}}]},
                    {
                        "type": "body",
                        "parameters": [{"type": "text", "text": v} for v in params.variables],
                    },
                    {
                        "type": "button",
                        "sub_type": "quick_reply",
                        "index": "0",
                        "parameters": [{"type": "payload", "payload": params.boton_payload}],
                    },
                ],
            },
        }
        try:
            respuesta = self._client.post(f"/{self._VERSION}/{self._phone_number_id}/messages", json=payload)
        except httpx.HTTPError as exc:
            return ResultadoEnvio(exitoso=False, canal="cloud_api", error=str(exc))
        if respuesta.is_client_error:
            logger.warning(
                "Meta rechazó la plantilla %s (%s); uso la sencilla",
                nombre_plantilla,
                _extraer_error_meta(respuesta),
            )
            return None
        if respuesta.is_error:
            return ResultadoEnvio(exitoso=False, canal="cloud_api", error=_extraer_error_meta(respuesta))
        return _resultado_aceptado(respuesta, numero_e164)

    def enviar_recordatorio(
        self, numero_e164: str, texto: str, plantilla: ParamsRecordatorio | None = None
    ) -> ResultadoEnvio:
        """Recordatorio de mora próxima (cuota que vence hoy): sin documento
        adjunto, así que la plantilla (si hay una configurada) solo tiene
        componente de cuerpo, sin encabezado. Sin plantilla configurada
        intenta texto libre, que Meta rechazará fuera de la ventana de 24h —
        el procesador de la cola cae entonces al fallback wa.me.
        """
        destino = numero_e164.removeprefix("+")
        if self._plantilla_recordatorio and plantilla is not None:
            payload = self._payload_plantilla_recordatorio(destino, plantilla.limpiar())
            try:
                respuesta = self._client.post(
                    f"/{self._VERSION}/{self._phone_number_id}/messages", json=payload
                )
            except httpx.HTTPError as exc:
                return ResultadoEnvio(exitoso=False, canal="cloud_api", error=str(exc))
            if respuesta.is_error:
                return ResultadoEnvio(exitoso=False, canal="cloud_api", error=_extraer_error_meta(respuesta))
            return _resultado_aceptado(respuesta, numero_e164)
        return self.enviar(numero_e164, texto)

    def _payload_plantilla_recordatorio(self, destino: str, params: ParamsRecordatorio) -> dict[str, Any]:
        return {
            "messaging_product": "whatsapp",
            "to": destino,
            "type": "template",
            "template": {
                "name": self._plantilla_recordatorio,
                "language": {"code": self._plantilla_idioma},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": params.nombre},
                            {"type": "text", "text": params.numero_cuota},
                            {"type": "text", "text": params.numero_letra},
                            {"type": "text", "text": params.fecha_pago_cuota},
                            {"type": "text", "text": params.fecha_mora},
                            {"type": "text", "text": params.monto_mora},
                        ],
                    },
                ],
            },
        }

    def _payload_plantilla(
        self, destino: str, media_id: str, nombre_archivo: str, params: ParamsPlantilla
    ) -> dict[str, Any]:
        return {
            "messaging_product": "whatsapp",
            "to": destino,
            "type": "template",
            "template": {
                "name": self._plantilla,
                "language": {"code": self._plantilla_idioma},
                "components": [
                    {
                        "type": "header",
                        "parameters": [
                            {
                                "type": "document",
                                "document": {"id": media_id, "filename": nombre_archivo},
                            }
                        ],
                    },
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": params.nombre},
                            {"type": "text", "text": params.documento},
                        ],
                    },
                ],
            },
        }

    def cerrar(self) -> None:
        self._client.close()


class WaMeLinkNotificador:
    """Fallback sin cuenta de Meta: genera un enlace wa.me con el texto
    precargado para que el tesorero lo abra y lo envíe manualmente. No
    envía nada por sí mismo: `exitoso=True` significa que el enlace se
    generó correctamente, no que el mensaje ya llegó al socio.
    """

    def enviar(self, numero_e164: str, texto: str) -> ResultadoEnvio:
        numero = numero_e164.removeprefix("+").strip()
        if not numero:
            return ResultadoEnvio(exitoso=False, canal="wa_me_link", error="Número de WhatsApp vacío")
        url = f"https://wa.me/{numero}?text={urllib.parse.quote(texto)}"
        return ResultadoEnvio(exitoso=True, canal="wa_me_link", wa_me_url=url)

    def enviar_documento(
        self,
        numero_e164: str,
        texto: str,
        contenido: bytes,
        nombre_archivo: str,
        plantilla: ParamsPlantilla | None = None,
    ) -> ResultadoEnvio:
        """El link wa.me no puede adjuntar archivos: se degrada a un enlace de
        texto que avisa del documento, para que el tesorero lo abra y lo envíe
        manualmente (o lo reenvíe desde Telegram)."""
        aviso = f"{texto}\n\n(Documento: {nombre_archivo} — pídemelo en el bot si lo necesitas)"
        return self.enviar(numero_e164, aviso)

    def enviar_recordatorio(
        self, numero_e164: str, texto: str, plantilla: ParamsRecordatorio | None = None
    ) -> ResultadoEnvio:
        return self.enviar(numero_e164, texto)


class NotificadorConFallback:
    """Intenta con el notificador primario; si falla, recurre al fallback.

    Implementa el flujo de ADR-010: "Si falla → WaMeLinkNotificador.enviar(...)
    o registra error".
    """

    def __init__(self, primario: Notificador, fallback: Notificador) -> None:
        self._primario = primario
        self._fallback = fallback

    def enviar(self, numero_e164: str, texto: str) -> ResultadoEnvio:
        resultado = self._primario.enviar(numero_e164, texto)
        if resultado.exitoso:
            return resultado
        return self._fallback.enviar(numero_e164, texto)

    def enviar_documento(
        self,
        numero_e164: str,
        texto: str,
        contenido: bytes,
        nombre_archivo: str,
        plantilla: ParamsPlantilla | None = None,
    ) -> ResultadoEnvio:
        resultado = self._primario.enviar_documento(numero_e164, texto, contenido, nombre_archivo, plantilla)
        if resultado.exitoso:
            return resultado
        return self._fallback.enviar_documento(numero_e164, texto, contenido, nombre_archivo, plantilla)

    def enviar_recordatorio(
        self, numero_e164: str, texto: str, plantilla: ParamsRecordatorio | None = None
    ) -> ResultadoEnvio:
        resultado = self._primario.enviar_recordatorio(numero_e164, texto, plantilla)
        if resultado.exitoso:
            return resultado
        return self._fallback.enviar_recordatorio(numero_e164, texto, plantilla)


def construir_notificador(config: Config) -> Notificador:
    """Cloud API + fallback wa.me si hay credenciales de Meta; solo wa.me si no."""
    fallback = WaMeLinkNotificador()
    if config.whatsapp_cloud_api_token and config.whatsapp_phone_number_id:
        primario = CloudApiNotificador(
            token=config.whatsapp_cloud_api_token,
            phone_number_id=config.whatsapp_phone_number_id,
            plantilla=config.whatsapp_plantilla,
            plantilla_idioma=config.whatsapp_plantilla_idioma,
            plantilla_recordatorio=config.whatsapp_plantilla_recordatorio,
            plantillas_recibo=config.whatsapp_plantillas_recibo,
        )
        logger.info(
            "Notificador WhatsApp: Cloud API + fallback wa.me "
            "(phone_number_id=%s, plantilla=%s, plantilla_recordatorio=%s, plantillas_recibo=%s)",
            config.whatsapp_phone_number_id,
            config.whatsapp_plantilla or "(ninguna, texto libre)",
            config.whatsapp_plantilla_recordatorio or "(ninguna, texto libre)",
            config.whatsapp_plantillas_recibo or "(ninguna, uso la sencilla)",
        )
        return NotificadorConFallback(primario, fallback)
    logger.warning(
        "Notificador WhatsApp: SOLO fallback wa.me (no envía nada por sí solo) — "
        "faltan credenciales Meta. token=%s, phone_number_id=%s",
        "presente" if config.whatsapp_cloud_api_token else "FALTANTE",
        "presente" if config.whatsapp_phone_number_id else "FALTANTE",
    )
    return fallback


def _resultado_aceptado(respuesta: httpx.Response, numero_e164: str) -> ResultadoEnvio:
    """Meta respondió 2xx: aceptó el mensaje, lo que NO garantiza que se
    entregue (eso lo dicen los `statuses` del webhook). Se registra el wamid
    para poder cruzarlo con ese evento."""
    mensaje_id = _extraer_mensaje_id(respuesta)
    logger.info("Meta aceptó el mensaje wamid=%s destino=***%s", mensaje_id, numero_e164[-4:])
    return ResultadoEnvio(exitoso=True, canal="cloud_api", mensaje_id=mensaje_id)


def _extraer_mensaje_id(respuesta: httpx.Response) -> str | None:
    try:
        cuerpo = respuesta.json()
    except ValueError:
        return None
    mensajes = cuerpo.get("messages") if isinstance(cuerpo, dict) else None
    if isinstance(mensajes, list) and mensajes and isinstance(mensajes[0], dict):
        mensaje_id = mensajes[0].get("id")
        return str(mensaje_id) if mensaje_id else None
    return None


def _extraer_error_meta(respuesta: httpx.Response) -> str:
    try:
        cuerpo = respuesta.json()
    except ValueError:
        return f"HTTP {respuesta.status_code}"
    error = cuerpo.get("error") if isinstance(cuerpo, dict) else None
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return str(error["message"])
    return f"HTTP {respuesta.status_code}"
