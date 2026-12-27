from types import SimpleNamespace
from unittest.mock import AsyncMock

from coop_bot.nlu.whisper_client import WhisperClient
from pytest_mock import MockerFixture


async def test_transcribir_devuelve_el_texto(mocker: MockerFixture) -> None:
    mock_openai_cls = mocker.patch("coop_bot.nlu.whisper_client.AsyncOpenAI")
    mock_instancia = mock_openai_cls.return_value
    mock_instancia.audio.transcriptions.create = AsyncMock(
        return_value=SimpleNamespace(text="Le recibí a Pedro Gómez su aporte de ochenta mil")
    )

    cliente = WhisperClient(api_key="sk-test")
    texto = await cliente.transcribir(b"contenido-de-audio-falso", filename="nota.oga")

    assert texto == "Le recibí a Pedro Gómez su aporte de ochenta mil"
    mock_instancia.audio.transcriptions.create.assert_awaited_once()
    _, kwargs = mock_instancia.audio.transcriptions.create.call_args
    assert kwargs["model"] == "gpt-4o-transcribe"
    assert kwargs["language"] == "es"


async def test_transcribir_usa_el_modelo_configurado(mocker: MockerFixture) -> None:
    mock_openai_cls = mocker.patch("coop_bot.nlu.whisper_client.AsyncOpenAI")
    mock_instancia = mock_openai_cls.return_value
    mock_instancia.audio.transcriptions.create = AsyncMock(return_value=SimpleNamespace(text="texto"))

    cliente = WhisperClient(api_key="sk-test", modelo="whisper-otro")
    await cliente.transcribir(b"audio")

    _, kwargs = mock_instancia.audio.transcriptions.create.call_args
    assert kwargs["model"] == "whisper-otro"


async def test_transcribir_pasa_los_nombres_de_los_socios_como_pista(mocker: MockerFixture) -> None:
    mock_openai_cls = mocker.patch("coop_bot.nlu.whisper_client.AsyncOpenAI")
    create = AsyncMock(return_value=SimpleNamespace(text="texto"))
    mock_openai_cls.return_value.audio.transcriptions.create = create

    await WhisperClient(api_key="sk-test").transcribir(b"audio", nombres="Magaly, Karoll, Harvey")

    pista = create.call_args.kwargs["prompt"]
    assert "Karoll" in pista
    assert "abono a capital" in pista


async def test_transcribir_reintenta_con_el_modelo_de_respaldo(mocker: MockerFixture) -> None:
    mock_openai_cls = mocker.patch("coop_bot.nlu.whisper_client.AsyncOpenAI")
    create = AsyncMock(side_effect=[RuntimeError("modelo no disponible"), SimpleNamespace(text="listo")])
    mock_openai_cls.return_value.audio.transcriptions.create = create

    texto = await WhisperClient(api_key="sk-test").transcribir(b"audio")

    assert texto == "listo"
    assert [c.kwargs["model"] for c in create.call_args_list] == ["gpt-4o-transcribe", "whisper-1"]


async def test_transcribir_sin_respaldo_propaga_el_error(mocker: MockerFixture) -> None:
    mock_openai_cls = mocker.patch("coop_bot.nlu.whisper_client.AsyncOpenAI")
    mock_openai_cls.return_value.audio.transcriptions.create = AsyncMock(side_effect=RuntimeError("x"))
    cliente = WhisperClient(api_key="sk-test", modelo="whisper-1", modelo_respaldo=None)
    try:
        await cliente.transcribir(b"audio")
    except RuntimeError:
        return
    raise AssertionError("debió propagar el error")
