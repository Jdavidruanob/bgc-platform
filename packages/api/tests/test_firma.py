"""Firma del tesorero en el PDF. Usa un garabato inventado, nunca la real."""

from __future__ import annotations

import io
import shutil
from datetime import date

import pypdfium2 as pdfium
import pytest
from coop_api.recibos import firma, generador
from coop_api.recibos.generador import DatosRecibo, LineaAporte, LineaPago, SocioBasico
from coop_api.recibos.pdf_converter import xlsx_a_pdf
from PIL import Image, ImageDraw

SOCIO = SocioBasico("JOSE", "PEREZ")
con_libreoffice = pytest.mark.skipif(shutil.which("soffice") is None, reason="necesita LibreOffice")


def _escaneo() -> bytes:
    """Trazo oscuro sobre papel casi blanco."""
    papel = Image.new("RGB", (900, 400), (245, 245, 245))
    ImageDraw.Draw(papel).line((100, 300, 300, 80, 500, 300, 800, 100), fill="black", width=12)
    salida = io.BytesIO()
    papel.save(salida, "PNG")
    return salida.getvalue()


def _datos(**extra: object) -> DatosRecibo:
    return DatosRecibo(recibo_id=1, fecha=date(2026, 12, 29), recibi_de=SOCIO, **extra)  # type: ignore[arg-type]  # kwargs mixtos


def _imagenes(pdf: bytes) -> list[tuple[float, float, float, float]]:
    documento = pdfium.PdfDocument(pdf)
    return [o.get_bounds() for o in documento[0].get_objects() if isinstance(o, pdfium.PdfImage)]


def test_preparar_deja_el_fondo_transparente(monkeypatch: pytest.MonkeyPatch) -> None:
    valor = firma.preparar(_escaneo())
    monkeypatch.setenv(firma.VARIABLE, valor)
    imagen = firma._firma_configurada()
    assert imagen is not None
    assert imagen.getpixel((0, 0))[3] == 0  # type: ignore[index]  # RGBA siempre es tupla
    assert imagen.getextrema()[3] == (0, 255)
    assert len(valor) < 32_000


@con_libreoffice
def test_firma_los_recibos_del_tesorero_y_no_los_del_socio(monkeypatch: pytest.MonkeyPatch) -> None:
    aporte = LineaAporte(SOCIO, 50000, 0, 50000)
    pago = LineaPago(SOCIO, 442, 5, 5, 12, 800000, 100000, 16000, 700000)
    combinado = xlsx_a_pdf(generador.generar_xlsx_combinado(_datos(aportes=[aporte], pagos=[pago])))
    retiro = xlsx_a_pdf(generador.generar_xlsx_retiro(_datos(socio_retiro=SOCIO, monto_retiro=1000)))

    monkeypatch.delenv(firma.VARIABLE, raising=False)
    assert firma.firmar(combinado) == combinado

    monkeypatch.setenv(firma.VARIABLE, firma.preparar(_escaneo()))
    (caja,) = _imagenes(firma.firmar(combinado))
    nombre = firma._caja_del_nombre(pdfium.PdfDocument(combinado)[0])
    assert nombre is not None
    assert abs((caja[0] + caja[2]) - (nombre[0] + nombre[2])) < 1  # centrada en el nombre
    assert caja[1] < nombre[3] < caja[3]  # lo cruza, como al firmar a mano
    assert firma.firmar(retiro) == retiro


def test_firma_danada_no_tumba_el_recibo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(firma.VARIABLE, "esto no es una imagen")
    assert firma.firmar(b"%PDF original") == b"%PDF original"
