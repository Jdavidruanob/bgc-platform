"""Manda documentos a imprimir en la impresora de la cooperativa.

El bot corre en la nube y no ve la impresora, que está en una red Wi-Fi. El
puente es Epson Connect: la impresora tiene un correo e imprime lo que le
llegue. Railway bloquea SMTP, así que el correo lo manda un script de Google
(`packages/bot/scripts/impresora.gs`) al que se le entrega el PDF por HTTPS.

No hay forma de saber si el papel salió: lo que se confirma es que el correo
quedó enviado.
"""

from __future__ import annotations

import base64
import logging

import httpx

from coop_bot.config import Config

logger = logging.getLogger(__name__)

_TIMEOUT_SEGUNDOS = 60.0


class ImpresionError(Exception):
    """No se pudo mandar a imprimir. `mensaje` está listo para el operador."""

    def __init__(self, mensaje: str) -> None:
        super().__init__(mensaje)
        self.mensaje = mensaje


class Impresora:
    def __init__(self, url: str, clave: str) -> None:
        self._url = url
        self._clave = clave

    async def imprimir(self, pdf: bytes, nombre: str) -> None:
        """Nunca reintenta: un envío repetido sería una hoja repetida."""
        cuerpo = {"clave": self._clave, "nombre": nombre, "pdf": base64.b64encode(pdf).decode("ascii")}
        try:
            # Google responde con una redirección hacia el resultado.
            async with httpx.AsyncClient(timeout=_TIMEOUT_SEGUNDOS, follow_redirects=True) as cliente:
                respuesta = await cliente.post(self._url, json=cuerpo)
        except httpx.ConnectError as exc:
            raise ImpresionError("No pude conectarme para mandarlo a imprimir. Intenta de nuevo.") from exc
        except httpx.HTTPError as exc:
            # No se registra el error completo: puede traer la URL del script.
            logger.warning("Sin respuesta al mandar a imprimir (%s)", type(exc).__name__)
            raise ImpresionError(
                "No supe si alcanzó a enviarse a la impresora. Mira si salió antes de repetirlo."
            ) from exc

        try:
            datos = respuesta.json()
        except ValueError:
            datos = None
        if not isinstance(datos, dict) or "ok" not in datos:
            logger.warning("Respuesta inesperada del script de impresión (HTTP %s)", respuesta.status_code)
            raise ImpresionError(
                "El servicio de impresión respondió algo raro. Mira si salió antes de repetirlo."
            )
        if datos["ok"] is not True:
            logger.warning("El script de impresión rechazó el envío: %s", datos.get("error"))
            raise ImpresionError("No se pudo mandar a imprimir. Puedes abrir el PDF e imprimirlo a mano.")


def construir_impresora(config: Config) -> Impresora | None:
    if config.impresion_url is None or config.impresion_clave is None:
        return None
    return Impresora(config.impresion_url, config.impresion_clave)
