"""El servidor tarda o se corta: nunca se debe invitar a repetir algo que pudo quedar guardado."""

from unittest.mock import AsyncMock

import httpx
import pytest
from coop_bot.api.cliente import ApiClient, ApiError
from coop_bot.dialogo.estados import MaquinaEstados, SesionDialogo
from coop_bot.nlu.whisper_client import WhisperClient
from coop_contracts.respuestas import RetirosRequest


def _cliente(error: Exception, vistos: list[httpx.Request] | None = None) -> ApiClient:
    def responder(request: httpx.Request) -> httpx.Response:
        if vistos is not None:
            vistos.append(request)
        raise error

    return ApiClient(base_url="http://x", token="t", transport=httpx.MockTransport(responder))


async def test_al_guardar_sin_respuesta_se_pide_no_repetir_ni_se_reintenta() -> None:
    vistos: list[httpx.Request] = []
    with pytest.raises(ApiError) as error:
        await _cliente(httpx.ReadTimeout("lento"), vistos).registrar_retiro(
            RetirosRequest(socio_id=1, monto=1000), "k"
        )
    assert "No la repitas" in error.value.mensaje
    assert len(vistos) == 1
    assert vistos[0].extensions["timeout"]["read"] >= 60


async def test_si_ni_siquiera_conecto_se_puede_repetir() -> None:
    with pytest.raises(ApiError) as error:
        await _cliente(httpx.ConnectError("caído")).registrar_retiro(
            RetirosRequest(socio_id=1, monto=1000), "k"
        )
    assert "Intenta de nuevo" in error.value.mensaje


async def test_una_consulta_sin_respuesta_no_asusta_con_guardados() -> None:
    with pytest.raises(ApiError) as error:
        await _cliente(httpx.ReadTimeout("lento")).get_caja()
    assert "Intenta de nuevo" in error.value.mensaje


async def test_si_falla_el_pdf_la_operacion_no_se_reporta_como_fallida() -> None:
    cliente = _cliente(httpx.ReadTimeout("lento"))
    maquina = MaquinaEstados(SesionDialogo(chat_id=1), cliente)
    assert await maquina._pdf_o_nada(cliente.descargar_pdf_recibo(1)) is None


async def test_la_nota_de_voz_va_con_una_extension_que_openai_acepta(mocker) -> None:
    cliente = WhisperClient(api_key="k")
    crear = mocker.patch.object(cliente._client.audio.transcriptions, "create", new_callable=AsyncMock)
    await cliente.transcribir(b"x")
    assert crear.await_args.kwargs["file"].name.endswith(".ogg")
