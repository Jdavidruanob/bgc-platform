"""La página del PDF queda del tamaño del recibo y cada recibo cabe en una sola."""

from __future__ import annotations

import io
import shutil
from datetime import date

import pypdfium2 as pdfium
import pytest
from coop_api.recibos import generador
from coop_api.recibos.firma import recibo_a_pdf
from coop_api.recibos.generador import DatosRecibo, LineaAporte, LineaPago, SocioBasico
from coop_api.recibos.recorte import recortar
from openpyxl import load_workbook

SOCIO = SocioBasico("JOSE", "PEREZ")
APORTE = LineaAporte(SOCIO, 50000, 0, 50000)
PAGO = LineaPago(SOCIO, 442, 5, 5, 12, 800000, 100000, 16000, 700000)
con_libreoffice = pytest.mark.skipif(shutil.which("soffice") is None, reason="necesita LibreOffice")


def _datos(**extra: object) -> DatosRecibo:
    return DatosRecibo(recibo_id=1, fecha=date(2026, 12, 29), recibi_de=SOCIO, **extra)  # type: ignore[arg-type]  # kwargs mixtos


def test_un_pdf_danado_se_devuelve_igual() -> None:
    assert recortar(b"no es un pdf") == b"no es un pdf"


@con_libreoffice
@pytest.mark.parametrize("tipo", ["combinado_largo", "devolucion"])
def test_cabe_en_una_pagina_del_tamano_del_recibo(tipo: str) -> None:
    if tipo == "devolucion":
        xlsx = generador.generar_xlsx_devolucion_total(_datos(socio_retiro=SOCIO, monto_retiro=1000))
    else:
        xlsx = generador.generar_xlsx_combinado(_datos(aportes=[APORTE] * 6, pagos=[PAGO] * 6))
    documento = pdfium.PdfDocument(recibo_a_pdf(xlsx))
    assert len(documento) == 1
    ancho, alto = documento[0].get_size()
    assert ancho < 560
    assert alto < 510


def test_la_devolucion_total_no_arrastra_recibos_viejos_de_la_plantilla() -> None:
    xlsx = generador.generar_xlsx_devolucion_total(_datos(socio_retiro=SOCIO, monto_retiro=1000))
    libro = load_workbook(io.BytesIO(xlsx))
    assert len(libro.sheetnames) == 1
    assert libro.active["B9"].value == "JOSE PEREZ"


def test_tres_aportes_y_seis_pagos_aunque_no_haya_plantilla() -> None:
    xlsx = generador.generar_xlsx_combinado(_datos(aportes=[APORTE] * 3, pagos=[PAGO] * 6))
    hoja = load_workbook(io.BytesIO(xlsx)).active
    ocultas = [f for f, d in hoja.row_dimensions.items() if d.hidden]
    assert ocultas == [generador._START_ROW + 3]
    total = 3 * 50000 + 6 * 116000 + 3 * 3000
    valores = [c.value for fila in hoja.iter_rows() for c in fila]
    assert generador.format_miles_colombian_int(total) in valores
