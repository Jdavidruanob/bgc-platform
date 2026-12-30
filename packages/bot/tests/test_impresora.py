import base64
import json

import httpx
import pytest
import respx
from coop_bot.config import Config
from coop_bot.impresora import ImpresionError, Impresora, construir_impresora

URL = "https://script.example.com/exec"


def _config(url: str | None, clave: str | None) -> Config:
    return Config(
        coop_api_base_url="http://x",
        coop_api_token="t",
        telegram_bot_token="1:a",
        telegram_operador_chat_ids=(1,),
        openai_api_key="k",
        impresion_url=url,
        impresion_clave=clave,
    )


def test_sin_configurar_no_hay_impresora() -> None:
    assert construir_impresora(_config(None, None)) is None
    assert construir_impresora(_config(URL, None)) is None
    assert construir_impresora(_config(URL, "c")) is not None


@respx.mock
async def test_manda_el_pdf_y_sigue_la_redireccion_de_google() -> None:
    ruta = respx.post(URL).respond(302, headers={"Location": "https://eco.example.com/r"})
    respx.get("https://eco.example.com/r").respond(200, json={"ok": True})

    await Impresora(URL, "clave").imprimir(b"%PDF-1", "Recibo_1.pdf")

    assert ruta.call_count == 1
    cuerpo = json.loads(ruta.calls[0].request.content)
    assert cuerpo["clave"] == "clave"
    assert cuerpo["nombre"] == "Recibo_1.pdf"
    assert base64.b64decode(cuerpo["pdf"]) == b"%PDF-1"


@respx.mock
@pytest.mark.parametrize(
    ("respuesta", "texto"),
    [
        (httpx.Response(200, json={"ok": False, "error": "clave incorrecta"}), "No se pudo mandar"),
        (httpx.Response(200, text="<html>Error</html>"), "Mira si salió"),
        (httpx.ReadTimeout("lento"), "Mira si salió"),
        (httpx.ConnectError("caído"), "Intenta de nuevo"),
    ],
)
async def test_los_fallos_no_se_reintentan(respuesta: httpx.Response | Exception, texto: str) -> None:
    ruta = respx.post(URL)
    if isinstance(respuesta, Exception):
        ruta.mock(side_effect=respuesta)
    else:
        ruta.mock(return_value=respuesta)

    with pytest.raises(ImpresionError) as error:
        await Impresora(URL, "clave").imprimir(b"%PDF-1", "r.pdf")

    assert texto in error.value.mensaje
    assert ruta.call_count == 1
