"""Botón «Descargar PDF» de las plantillas de recibo: manda el archivo.

El botón trae el id de la notificación (`doc:<id>`), nunca el del recibo. Antes
de mandar nada se comprueba que esa notificación se le envió a ESE número y que
el documento sigue siendo del mismo socio: al borrar un recibo su número se
reutiliza, y sin esa revisión un mensaje viejo podría entregar el recibo de
otra persona.
"""

from __future__ import annotations

import logging

from coop_core.db.connection import DbConnection
from coop_core.repositories.creditos_repo import CreditosRepository
from coop_core.repositories.notificaciones_repo import NotificacionesRepository
from coop_core.utils.numeracion import numero_de_recibo

from coop_api.asistente import copy
from coop_api.asistente.whatsapp_cliente import ClienteWhatsApp, Documento
from coop_api.recibos.repositorio import LiquidacionesArchivosRepository, RecibosArchivosRepository

logger = logging.getLogger(__name__)

PREFIJO = "doc:"


def buscar(db: DbConnection, boton_id: str, numero_e164: str) -> Documento | None:
    """El documento del botón, o None si no existe o no le corresponde."""
    try:
        notif = NotificacionesRepository(db).find_by_id(int(boton_id.removeprefix(PREFIJO)))
    except ValueError:
        return None
    if notif is None or notif["documento_id"] is None or notif["numero_e164"] != numero_e164:
        return None

    documento_id, socio_id = int(notif["documento_id"]), int(notif["socio_id"])
    if notif["documento_tipo"] == "recibo":
        return _recibo(db, documento_id, socio_id)
    if notif["documento_tipo"] == "liquidacion":
        return _liquidacion(db, documento_id, socio_id)
    return None


def _recibo(db: DbConnection, recibo_id: int, socio_id: int) -> Documento | None:
    cursor = db.cursor()
    cursor.execute("SELECT socio_id FROM recibos WHERE id = %s", (recibo_id,))
    fila = cursor.fetchone()
    pdf = RecibosArchivosRepository(db).obtener_pdf(recibo_id)
    if fila is None or int(fila[0]) != socio_id or pdf is None:
        return None
    numero = numero_de_recibo(db, recibo_id)
    return Documento(pdf, f"Recibo_{numero}.pdf", "application/pdf", copy.recibo_caption(numero))


def _liquidacion(db: DbConnection, letra_id: int, socio_id: int) -> Documento | None:
    pdf = LiquidacionesArchivosRepository(db).obtener_pdf(letra_id)
    if pdf is None or socio_id not in CreditosRepository(db).get_socio_ids(letra_id):
        return None
    return Documento(
        pdf,
        f"Liquidacion_letra_{letra_id}.pdf",
        "application/pdf",
        copy.liquidacion_inicial_caption(letra_id),
    )


def enviar(cliente: ClienteWhatsApp, numero_meta: str, documento: Documento) -> None:
    """Corre en una `BackgroundTasks`: no toca la base de datos."""
    if not cliente.enviar_documento(numero_meta, documento):
        logger.error("Meta rechazó el envío de %s a ***%s", documento.nombre_archivo, numero_meta[-4:])
        cliente.enviar_texto(numero_meta, copy.liquidacion_no_disponible())
