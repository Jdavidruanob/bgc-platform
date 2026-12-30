"""Convierte la primera página de un comprobante PDF en una imagen PNG.

WhatsApp no deja controlar la miniatura de un PDF (muchas veces solo muestra el
nombre del archivo), así que el comprobante se manda como imagen y el PDF queda
a un botón de distancia.
"""

from __future__ import annotations

import io
import threading

import pypdfium2 as pdfium  # type: ignore[import-untyped]  # la librería no publica tipos
from PIL import Image, ImageChops

_ESCALA = 200 / 72  # 200 ppp: se lee bien al ampliar y pesa ~70 kB
_MARGEN = 30
# WhatsApp puede recortar en el chat las imágenes más altas que esta proporción:
# se rellena a los lados para que el recibo se vea completo.
_PROPORCION_MINIMA = 1.91

# PDFium no admite llamadas desde varios hilos a la vez, y FastAPI atiende los
# endpoints síncronos en un pool de hilos.
_candado = threading.Lock()


def pdf_a_png(pdf: bytes) -> bytes:
    with _candado:
        documento = pdfium.PdfDocument(pdf)
        try:
            pagina = documento[0].render(scale=_ESCALA).to_pil().convert("RGB")
        finally:
            documento.close()

    # Quitar los bordes blancos: el recibo ocupa solo una parte de la hoja.
    blanco = Image.new("RGB", pagina.size, "white")
    contenido = ImageChops.difference(pagina, blanco).getbbox()
    recibo = pagina.crop(contenido) if contenido else pagina

    alto = recibo.height + 2 * _MARGEN
    ancho = max(recibo.width + 2 * _MARGEN, round(alto * _PROPORCION_MINIMA))
    lienzo = Image.new("RGB", (ancho, alto), "white")
    lienzo.paste(recibo, ((ancho - recibo.width) // 2, _MARGEN))

    salida = io.BytesIO()
    lienzo.convert("L").save(salida, "PNG", optimize=True)
    return salida.getvalue()
