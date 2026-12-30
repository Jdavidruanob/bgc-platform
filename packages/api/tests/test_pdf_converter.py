"""Conversión de los recibos a PDF."""

from __future__ import annotations

import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from coop_api.recibos.generador import DatosRecibo, LineaAporte, SocioBasico, generar_xlsx_aporte
from coop_api.recibos.pdf_converter import xlsx_a_pdf


@pytest.mark.skipif(shutil.which("soffice") is None, reason="necesita LibreOffice")
def test_varios_recibos_a_la_vez_se_convierten_todos() -> None:
    """Con el perfil compartido de LibreOffice, uno de cada cuatro fallaba."""
    socio = SocioBasico("JOSE", "PEREZ")
    datos = DatosRecibo(1, date(2026, 12, 29), socio, aportes=[LineaAporte(socio, 1000, 0, 1000)])
    xlsx = generar_xlsx_aporte(datos)
    with ThreadPoolExecutor(4) as hilos:
        pdfs = list(hilos.map(xlsx_a_pdf, [xlsx] * 4))
    assert all(pdf.startswith(b"%PDF") for pdf in pdfs)
