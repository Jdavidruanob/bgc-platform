import pytest
from coop_bot.dialogo.lenguaje import es_afirmacion, es_agradecimiento, es_negacion, es_saludo


@pytest.mark.parametrize(
    "texto",
    [
        "sí", "Si", "si.", "Sí señor.", "sí, por favor", "dale", "Dale pues", "hágale", "de una",
        "listo", "ok", "Okay.", "correcto", "confírmalo", "sí confirmo", "claro que sí", "perfecto, adelante",
        "así es", "está bien", "SÍÍ", "sí, gracias",
    ],
)  # fmt: skip
def test_afirmaciones_naturales(texto: str) -> None:
    assert es_afirmacion(texto)
    assert not es_negacion(texto)


@pytest.mark.parametrize(
    "texto",
    [
        "no", "No.", "no gracias", "mejor no", "cancela", "cancelar eso", "olvídalo",
        "espera", "no, son 80 mil", "pare",
    ],
)  # fmt: skip
def test_negaciones_naturales(texto: str) -> None:
    assert es_negacion(texto)
    assert not es_afirmacion(texto)


@pytest.mark.parametrize(
    "texto",
    [
        "sí pero cambia el monto",  # corrección, no confirmación
        "sí, son 90 mil",  # trae un número nuevo
        "dale, y también registra a Pedro",  # pide algo más
        "no sé",
        "",
        "Pedro Gómez",
        "mmm",
    ],
)  # fmt: skip
def test_ante_la_duda_no_confirma(texto: str) -> None:
    assert not es_afirmacion(texto)


@pytest.mark.parametrize(
    "texto", ["hola", "Hola.", "buenas tardes", "buenos días", "hola buenas", "qué más", "hey"]
)
def test_saludos(texto: str) -> None:
    assert es_saludo(texto)


@pytest.mark.parametrize("texto", ["hola aporta pedro 50 mil", "buenas, registra un aporte", "dame la caja"])
def test_un_saludo_con_orden_no_es_solo_saludo(texto: str) -> None:
    assert not es_saludo(texto)


@pytest.mark.parametrize(
    "texto", ["gracias", "muchas gracias", "mil gracias", "listo, gracias", "ok gracias", "chao, gracias"]
)
def test_agradecimientos(texto: str) -> None:
    assert es_agradecimiento(texto)


def test_gracias_con_orden_no_es_solo_agradecimiento() -> None:
    assert not es_agradecimiento("gracias, ahora registra un aporte de pedro")
