import io

import pytest
from coop_bot.hoja import para_imprimir
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas


def _pdf(ancho: float, alto: float, paginas: int = 1, corrido: float = 0) -> bytes:
    salida = io.BytesIO()
    lienzo = canvas.Canvas(salida, pagesize=(ancho + corrido, alto + corrido))
    for _ in range(paginas):
        lienzo.drawString(corrido + 5, corrido + alto - 15, "ARRIBA")
        lienzo.drawString(corrido + 5, corrido + 5, "ABAJO")
        lienzo.showPage()
    lienzo.save()
    if not corrido:
        return salida.getvalue()
    # Como lo recorta la API: la caja de la página no empieza en (0, 0).
    escritor = PdfWriter(clone_from=io.BytesIO(salida.getvalue()))
    escritor.pages[0].mediabox.lower_left = (corrido, corrido)
    recortado = io.BytesIO()
    escritor.write(recortado)
    return recortado.getvalue()


@pytest.mark.parametrize(("ancho", "alto"), [(534, 266), (534, 488), (472, 302)])
@pytest.mark.parametrize("corrido", [0, 60])
def test_el_recibo_queda_en_la_mitad_de_arriba_de_una_carta_vertical(
    ancho: float, alto: float, corrido: float
) -> None:
    (hoja,) = PdfReader(io.BytesIO(para_imprimir(_pdf(ancho, alto, corrido=corrido)))).pages
    assert (hoja.mediabox.width, hoja.mediabox.height) == (612, 792)

    posiciones: dict[str, tuple[float, float]] = {}

    def anotar(texto: str, cm: list[float], tm: list[float], *_: object) -> None:
        if texto.strip():
            x, y = tm[4], tm[5]
            posiciones[texto.strip()] = (cm[0] * x + cm[4], cm[3] * y + cm[5])

    hoja.extract_text(visitor_text=anotar)
    assert posiciones["ARRIBA"][1] < 792
    assert posiciones["ABAJO"][1] > 396
    assert all(0 < x < 612 for x, _ in posiciones.values())


@pytest.mark.parametrize("pdf", [_pdf(612, 792), _pdf(400, 300, paginas=2), b"roto"])
def test_lo_que_ya_es_una_hoja_se_imprime_tal_cual(pdf: bytes) -> None:
    assert para_imprimir(pdf) == pdf
