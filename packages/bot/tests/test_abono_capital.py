"""Abono a capital con cuotas vencidas: el asistente explica qué se cobra y
pregunta si el monto es solo el abono o todo lo que entrega el socio."""

from unittest.mock import AsyncMock

import pytest
from coop_bot.adaptadores.telegram import _teclado_pregunta
from coop_bot.api.cliente import ApiClient
from coop_bot.dialogo.estados import EstadoDialogo, MaquinaEstados, RespuestaDialogo, SesionDialogo
from coop_contracts.intenciones import IntRegPago, PagoItem
from coop_contracts.respuestas import CuotaVencidaAbono, OpcionAbono, VistaAbono

NETO = OpcionAbono(abono=500_000, total=611_000, deuda_despues=300_000, n_vencidas=1)
ENTREGADO = OpcionAbono(abono=389_000, total=500_000, deuda_despues=411_000, n_vencidas=1)
VENCIDA = CuotaVencidaAbono(nro_cuota=3, capital=100_000, interes=9_000, mora=2_000, total=111_000)


async def _abonar(
    api_client: ApiClient, monkeypatch: pytest.MonkeyPatch, entregado: OpcionAbono | None = ENTREGADO
) -> tuple[MaquinaEstados, RespuestaDialogo]:
    vista = VistaAbono(letra_id=451, monto=500_000, vencidas=[VENCIDA], neto=NETO, entregado=entregado)
    monkeypatch.setattr(api_client, "get_vista_abono", AsyncMock(return_value=vista))
    maquina = MaquinaEstados(SesionDialogo(chat_id=1), api_client)
    pago = PagoItem(nombre="Hernando Ruiz Vargas", letra_id_hint="451", abono_capital=500_000)
    respuesta = await maquina.procesar_intencion(
        IntRegPago(intencion="registrar_pago", recibi_de="Hernando Ruiz Vargas", pagos=[pago])
    )
    return maquina, respuesta


@pytest.mark.parametrize(
    ("dicho", "es_total", "abono", "total", "deuda"),
    [
        ("1", False, "$500.000", "$611.000", "$300.000"),
        ("solo el abono", False, "$500.000", "$611.000", "$300.000"),
        ("2", True, "$389.000", "$500.000", "$411.000"),
        ("es todo lo que entrega", True, "$389.000", "$500.000", "$411.000"),
    ],
)
async def test_pregunta_y_manda_lo_elegido(
    api_client: ApiClient,
    monkeypatch: pytest.MonkeyPatch,
    dicho: str,
    es_total: bool,
    abono: str,
    total: str,
    deuda: str,
) -> None:
    maquina, pregunta = await _abonar(api_client, monkeypatch)
    assert maquina.sesion.estado == EstadoDialogo.ESPERANDO_MODO_ABONO
    assert "Cuota #3: $111.000" in pregunta.texto
    teclado = _teclado_pregunta(maquina.sesion)
    assert teclado is not None and len(teclado.inline_keyboard) == 3

    resumen = await maquina.recibir_modo_abono(dicho)
    assert maquina.sesion.estado == EstadoDialogo.ESPERANDO_CONFIRMACION
    assert f"abono a capital de {abono}" in resumen.texto
    assert f"Total a recibir: {total}" in resumen.texto
    assert f"La deuda queda en {deuda}" in resumen.texto

    registrar = AsyncMock(wraps=api_client.registrar_pagos)
    monkeypatch.setattr(api_client, "registrar_pagos", registrar)
    await maquina.recibir_confirmacion("sí")
    assert registrar.await_args is not None
    enviado = registrar.await_args.args[0].pagos[0]
    assert (enviado.abono_capital, enviado.abono_es_total) == (500_000, es_total)


async def test_respuesta_rara_repite_y_cancelar_no_guarda(
    api_client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    maquina, _ = await _abonar(api_client, monkeypatch)
    respuesta = await maquina.recibir_modo_abono("mañana")
    assert "Responde 1 o 2" in respuesta.texto
    assert maquina.sesion.estado == EstadoDialogo.ESPERANDO_MODO_ABONO
    respuesta = await maquina.recibir_modo_abono("no")
    assert "No se guardó nada" in respuesta.texto
    assert maquina.sesion.plan is None


async def test_si_no_alcanza_ni_para_una_vencida_no_escoge_solo(
    api_client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    maquina, respuesta = await _abonar(api_client, monkeypatch, entregado=None)
    assert "no alcanza ni para la cuota vencida más vieja" in respuesta.texto
    respuesta = await maquina.recibir_modo_abono("2")
    assert "no se puede abonar así" in respuesta.texto
    assert maquina.sesion.estado == EstadoDialogo.ESPERANDO_MODO_ABONO
    respuesta = await maquina.recibir_modo_abono("1")
    assert maquina.sesion.estado == EstadoDialogo.ESPERANDO_CONFIRMACION
    assert "Total a recibir: $611.000" in respuesta.texto


async def test_si_alcanza_para_algunas_vencidas_dice_cuales(
    api_client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    otra = VENCIDA.model_copy(update={"nro_cuota": 4})
    vista = VistaAbono(
        letra_id=451,
        monto=200_000,
        vencidas=[VENCIDA, otra],
        neto=OpcionAbono(abono=200_000, total=422_000, deuda_despues=500_000, n_vencidas=2),
        entregado=OpcionAbono(abono=89_000, total=200_000, deuda_despues=711_000, n_vencidas=1),
    )
    monkeypatch.setattr(api_client, "get_vista_abono", AsyncMock(return_value=vista))
    maquina = MaquinaEstados(SesionDialogo(chat_id=1), api_client)
    pago = PagoItem(nombre="Hernando Ruiz Vargas", letra_id_hint="451", abono_capital=200_000)
    pregunta = await maquina.procesar_intencion(
        IntRegPago(intencion="registrar_pago", recibi_de="Hernando Ruiz Vargas", pagos=[pago])
    )
    assert "alcanza para 1 de las 2 vencidas y se abonan $89.000" in pregunta.texto
    resumen = await maquina.recibir_modo_abono("2")
    assert "Cuota #3" in resumen.texto and "Cuota #4" not in resumen.texto
    assert "Pendiente todavía: 1 cuota vencida" in resumen.texto
    assert "Total a recibir: $200.000" in resumen.texto


async def test_sin_vencidas_no_pregunta(api_client: ApiClient) -> None:
    maquina = MaquinaEstados(SesionDialogo(chat_id=1), api_client)
    pago = PagoItem(nombre="Hernando Ruiz Vargas", letra_id_hint="451", abono_capital=50_000)
    respuesta = await maquina.procesar_intencion(
        IntRegPago(intencion="registrar_pago", recibi_de="Hernando Ruiz Vargas", pagos=[pago])
    )
    assert maquina.sesion.estado == EstadoDialogo.ESPERANDO_CONFIRMACION
    assert "abono a capital de $50.000" in respuesta.texto
    assert "vencida" not in respuesta.texto
