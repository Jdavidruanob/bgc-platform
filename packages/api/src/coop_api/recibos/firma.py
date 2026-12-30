"""Estampa la firma escaneada del tesorero en el PDF de los recibos.

La firma NUNCA va en el repositorio (es público) ni en el Excel (de ahí sería
fácil copiarla): llega por la variable de entorno `FIRMA_TESORERO_PNG`, un PNG
transparente en base64. Sin ella los recibos salen sin firmar, como siempre.

Se busca el nombre del tesorero en la hoja, así que queda bien ubicada en
cualquier tamaño de recibo. Los retiros y la devolución total no se firman: ahí
firma el socio, y el nombre del tesorero no aparece.

Para preparar el valor de la variable a partir del escaneo (PDF o imagen):

    uv run --package coop-api python -m coop_api.recibos.firma escaneo.pdf > firma.txt
"""

from __future__ import annotations

import base64
import binascii
import io
import logging
import os
import sys
from pathlib import Path

import pypdfium2 as pdfium  # type: ignore[import-untyped]  # la librería no publica tipos
from PIL import Image, ImageOps

from coop_api.recibos.pdf_converter import xlsx_a_pdf
from coop_api.recibos.pdfium import candado
from coop_api.recibos.recorte import recortar

logger = logging.getLogger(__name__)

VARIABLE = "FIRMA_TESORERO_PNG"

_NOMBRE = "ALVARO L. BURBANO GARCÍA"
_CARGO = "Tesorero"
# Medidas tomadas de un recibo firmado a mano: tan ancha como el nombre, cabe
# entre la tabla de totales y el cargo, y cruza el nombre sin tapar el total.
_ANCHO_RELATIVO = 0.95
_SUBIR = 0.05  # cuánto sube su centro respecto al del nombre, en altos de la firma
_ANCHO_PNG = 650  # nítido al imprimir y dentro de los 32 KB por variable de Railway


def recibo_a_pdf(xlsx: bytes) -> bytes:
    """PDF de un recibo: del tamaño del recibo y firmado si hay firma configurada."""
    return recortar(firmar(xlsx_a_pdf(xlsx)))


def firmar(pdf: bytes) -> bytes:
    """Un problema con la firma nunca puede tumbar un recibo: queda sin firmar."""
    try:
        firma = _firma_configurada()
        return pdf if firma is None else _estampar(pdf, firma)
    except Exception:
        logger.exception("No se pudo firmar el recibo; sale sin firma")
        return pdf


def _firma_configurada() -> Image.Image | None:
    valor = os.environ.get(VARIABLE, "").strip()
    if not valor:
        return None
    try:
        return Image.open(io.BytesIO(base64.b64decode(valor, validate=True))).convert("RGBA")
    except (binascii.Error, OSError) as exc:
        raise ValueError(f"{VARIABLE} no es un PNG en base64") from exc


def _estampar(pdf: bytes, firma: Image.Image) -> bytes:
    with candado:
        documento = pdfium.PdfDocument(pdf)
        try:
            pagina = documento[0]
            caja = _caja_del_nombre(pagina)
            if caja is None:
                return pdf
            izquierda, abajo, derecha, arriba = caja
            ancho = (derecha - izquierda) * _ANCHO_RELATIVO
            alto = ancho * firma.height / firma.width
            x = (izquierda + derecha - ancho) / 2
            y = (abajo + arriba) / 2 - alto / 2 + alto * _SUBIR

            imagen = pdfium.PdfImage.new(documento)
            imagen.set_bitmap(pdfium.PdfBitmap.from_pil(firma))
            imagen.set_matrix(pdfium.PdfMatrix().scale(ancho, alto).translate(x, y))
            pagina.insert_obj(imagen)
            pagina.gen_content()

            salida = io.BytesIO()
            documento.save(salida)
            return salida.getvalue()
        finally:
            documento.close()


def _caja_del_nombre(pagina: pdfium.PdfPage) -> tuple[float, float, float, float] | None:
    """(izquierda, abajo, derecha, arriba) del nombre, solo si la hoja lo
    presenta como tesorero."""
    texto = pagina.get_textpage()
    if texto.search(_CARGO).get_next() is None:
        return None
    hallado = texto.search(_NOMBRE).get_next()
    if hallado is None:
        return None
    inicio, cantidad = hallado
    cajas = [texto.get_charbox(i) for i in range(inicio, inicio + cantidad)]
    return (
        min(c[0] for c in cajas),
        min(c[1] for c in cajas),
        max(c[2] for c in cajas),
        max(c[3] for c in cajas),
    )


def preparar(escaneo: bytes) -> str:
    """Escaneo (PDF o imagen, tinta oscura sobre fondo claro) → valor de la
    variable: recortado, con el fondo transparente y en base64."""
    if escaneo.startswith(b"%PDF"):
        with candado:
            documento = pdfium.PdfDocument(escaneo)
            try:
                pagina = documento[0]
                original = pagina.render(scale=2000 / pagina.get_width()).to_pil()
            finally:
                documento.close()
    else:
        original = Image.open(io.BytesIO(escaneo))

    # La tinta pasa a ser la opacidad; lo casi blanco (sombras del papel) se borra.
    tinta = ImageOps.invert(original.convert("L")).point(lambda v: 0 if v < 40 else v)
    caja = tinta.getbbox()
    if caja is None:
        raise ValueError("El escaneo está en blanco")
    tinta = tinta.crop(caja)
    tinta = tinta.resize((_ANCHO_PNG, round(tinta.height * _ANCHO_PNG / tinta.width)))
    tinta = tinta.point(lambda v: round(v / 17) * 17)  # 16 tonos: pesa la mitad y se ve igual
    firma = Image.merge("LA", (Image.new("L", tinta.size, 0), tinta))
    salida = io.BytesIO()
    firma.save(salida, "PNG", optimize=True)
    return base64.b64encode(salida.getvalue()).decode()


if __name__ == "__main__":
    print(preparar(Path(sys.argv[1]).read_bytes()))
