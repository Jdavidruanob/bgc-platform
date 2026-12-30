"""Deja la página del PDF del tamaño del recibo, sin la hoja en blanco alrededor.

El recibo ocupa solo una parte de la hoja carta: al abrirlo en el celular se veía
pequeño. La hoja para imprimir la arma el bot (ver `coop_bot.hoja`).
"""

from __future__ import annotations

import io
import logging

import pypdfium2 as pdfium  # type: ignore[import-untyped]  # la librería no publica tipos
from PIL import Image, ImageChops

from coop_api.recibos.pdfium import candado

logger = logging.getLogger(__name__)

_ESCALA = 2.0  # píxeles por punto al buscar el borde del recibo
_MARGEN = 12.0  # puntos


def recortar(pdf: bytes) -> bytes:
    """Es solo presentación: si algo falla, el recibo sale en la hoja completa."""
    try:
        return _recortar(pdf)
    except Exception:
        logger.exception("No se pudo recortar el recibo; sale en la hoja completa")
        return pdf


def _recortar(pdf: bytes) -> bytes:
    with candado:
        documento = pdfium.PdfDocument(pdf)
        try:
            # Con más de una hoja, recortar cada una distinto se vería peor.
            if len(documento) != 1:
                return pdf
            pagina = documento[0]
            if pagina.get_rotation() != 0:
                return pdf
            imagen = pagina.render(scale=_ESCALA).to_pil().convert("RGB")
            contenido = ImageChops.difference(imagen, Image.new("RGB", imagen.size, "white")).getbbox()
            if contenido is None:
                return pdf
            izquierda, arriba, derecha, abajo = (v / _ESCALA for v in contenido)
            origen_x, _, _, tope = pagina.get_mediabox()
            caja = (
                origen_x + izquierda - _MARGEN,
                tope - abajo - _MARGEN,
                origen_x + derecha + _MARGEN,
                tope - arriba + _MARGEN,
            )
            pagina.set_mediabox(*caja)
            pagina.set_cropbox(*caja)
            salida = io.BytesIO()
            documento.save(salida)
            return salida.getvalue()
        finally:
            documento.close()
