"""Acomoda un recibo en la hoja en que se imprime.

El PDF que se ve en el chat tiene el tamaño del recibo. Para imprimir se pone en
una carta vertical, en la mitad de arriba: así caben dos por hoja (se gira la
hoja y se vuelve a meter, o se corta por la mitad).
"""

from __future__ import annotations

import io
import logging

from pypdf import PageObject, PdfReader, PdfWriter, Transformation

logger = logging.getLogger(__name__)

_ANCHO, _ALTO = 612.0, 792.0  # carta, en puntos
_MARGEN = 24.0
_LADO_DE_HOJA = 700.0  # un lado más largo que esto ya es una hoja completa


def para_imprimir(pdf: bytes) -> bytes:
    """El recibo en su hoja. Lo que ya viene en hoja completa (liquidaciones,
    tablas de cuotas) o en varias páginas se imprime tal cual."""
    try:
        paginas = PdfReader(io.BytesIO(pdf)).pages
        if len(paginas) != 1:
            return pdf
        recibo = paginas[0]
        caja = recibo.mediabox
        ancho, alto = float(caja.width), float(caja.height)
        if recibo.rotation != 0 or max(ancho, alto) > _LADO_DE_HOJA:
            return pdf

        # Nunca se agranda; los más largos se reducen para no pasar de media hoja.
        escala = min(1.0, (_ANCHO - 2 * _MARGEN) / ancho, (_ALTO / 2 - 2 * _MARGEN) / alto)
        x = (_ANCHO - ancho * escala) / 2 - float(caja.left) * escala
        y = _ALTO - _MARGEN - float(caja.top) * escala
        hoja = PageObject.create_blank_page(width=_ANCHO, height=_ALTO)
        hoja.merge_transformed_page(recibo, Transformation().scale(escala).translate(x, y))
        escritor = PdfWriter()
        escritor.add_page(hoja)
        salida = io.BytesIO()
        escritor.write(salida)
        return salida.getvalue()
    except Exception:  # noqa: BLE001 - mejor impreso como venga que no impreso
        logger.exception("No se pudo acomodar el recibo en la hoja; se imprime como está")
        return pdf
