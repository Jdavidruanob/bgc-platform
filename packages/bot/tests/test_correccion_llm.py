"""Si el LLM deja mal un campo se le pide corregirlo, en vez de decir «no entendí»."""

import json
from unittest.mock import AsyncMock

from coop_bot.nlu.llm_client import LlmClient
from coop_contracts.intenciones import IntDesconocida, IntRegCombinado


def _combinado(nombre: str | None) -> str:
    # Caso real: dos aportes y «una cuota del crédito de Pedro», sin número de letra.
    return json.dumps(
        {
            "intencion": "registrar_combinado",
            "recibi_de": "Pedro",
            "aportes": [{"nombre": "Pedro", "monto": 500000}],
            "pagos": [{"nombre": nombre, "letra_id_hint": None, "n_cuotas": 1, "sin_mora": True}],
        }
    )


def _cliente(*respuestas: str | Exception) -> tuple[LlmClient, AsyncMock]:
    cliente = LlmClient(api_key="k")
    pedir = AsyncMock(side_effect=list(respuestas))
    cliente._pedir = pedir  # type: ignore[method-assign]  # se simula la llamada a OpenAI
    return cliente, pedir


async def test_una_respuesta_con_un_campo_malo_se_corrige() -> None:
    cliente, pedir = _cliente(_combinado(None), _combinado("Pedro"))
    intencion = await cliente.interpretar("texto")
    assert isinstance(intencion, IntRegCombinado)
    assert intencion.pagos[0].nombre == "Pedro"
    anterior, error = pedir.await_args.kwargs["correccion"]
    assert anterior == _combinado(None)
    # Solo el error de lo que quiso hacer, sin los de las demás intenciones.
    assert error.count(";") == 0
    assert "letra o el nombre" in error


async def test_una_respuesta_buena_no_gasta_otra_llamada() -> None:
    cliente, pedir = _cliente(_combinado("Pedro"))
    await cliente.interpretar("texto")
    assert pedir.await_count == 1


async def test_si_no_logra_corregirla_no_inventa_nada() -> None:
    for segunda in (_combinado(None), "no es json", RuntimeError("caído")):
        cliente, pedir = _cliente(_combinado(None), segunda)
        assert isinstance(await cliente.interpretar("texto"), IntDesconocida)
        assert pedir.await_count == 2
