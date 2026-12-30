from coop_bot.api.cliente import ApiClient, ApiError
from coop_bot.nlu.vocabulario import Vocabulario
from coop_contracts.respuestas import (
    FamiliaResumen,
    FamiliasResponse,
    MiembroFamilia,
    SocioSearchItem,
    SociosSearchResponse,
)
from pytest_mock import MockerFixture


def _cliente(mocker: MockerFixture) -> ApiClient:
    cliente = mocker.AsyncMock(spec=ApiClient)
    cliente.listar_socios.return_value = SociosSearchResponse(
        socios=[
            SocioSearchItem(
                id=1,
                nombres="Magaly",
                apellidos="Ruano Cabrera",
                nombre_completo="Magaly Ruano Cabrera",
                score=1.0,
            ),
            SocioSearchItem(
                id=2,
                nombres="Karoll Marcela",
                apellidos="Toro",
                nombre_completo="Karoll Marcela Toro",
                score=1.0,
            ),
        ]
    )
    cliente.listar_familias.return_value = FamiliasResponse(
        familias=[
            FamiliaResumen(
                id=1,
                nombre="Toro Luna",
                miembros=[MiembroFamilia(id=2, nombre_completo="Karoll Toro", saldo=0)],
            )
        ]
    )
    return cliente


async def test_pista_de_audio_trae_nombres_de_pila(mocker: MockerFixture) -> None:
    pista = await Vocabulario(_cliente(mocker)).para_audio()
    assert pista is not None
    assert "Magaly" in pista
    assert "Karoll" in pista


async def test_pista_de_audio_trae_los_apellidos_que_se_repiten(mocker: MockerFixture) -> None:
    cliente = _cliente(mocker)
    cliente.listar_socios.return_value = SociosSearchResponse(
        socios=[
            SocioSearchItem(
                id=i, nombres=n, apellidos="Burbano", nombre_completo=f"{n} Luis Burbano", score=1.0
            )
            for i, n in enumerate(("Pedro", "Ana"))
        ]
    )
    pista = await Vocabulario(cliente).para_audio()
    assert pista is not None
    assert pista.count("Burbano") == 1


async def test_contexto_para_el_llm_trae_nombres_completos_y_familias(mocker: MockerFixture) -> None:
    contexto = await Vocabulario(_cliente(mocker)).para_llm()
    assert contexto is not None
    assert "Magaly Ruano Cabrera" in contexto
    assert "Toro Luna" in contexto


async def test_se_guarda_en_memoria_un_rato(mocker: MockerFixture) -> None:
    cliente = _cliente(mocker)
    vocab = Vocabulario(cliente)
    await vocab.para_audio()
    await vocab.para_llm()
    assert cliente.listar_socios.await_count == 1


async def test_si_el_api_falla_no_hay_pista_pero_no_revienta(mocker: MockerFixture) -> None:
    cliente = mocker.AsyncMock(spec=ApiClient)
    cliente.listar_socios.side_effect = ApiError(codigo="X", mensaje="caído", detalle=None, status_code=500)
    vocab = Vocabulario(cliente)
    assert await vocab.para_audio() is None
    assert await vocab.para_llm() is None
