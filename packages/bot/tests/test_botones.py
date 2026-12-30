"""Botones de Telegram: confirmar operaciones e imprimir."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from coop_bot.adaptadores import telegram as bot_telegram
from coop_bot.dialogo.estados import EstadoDialogo, RespuestaDialogo, SesionDialogo
from coop_bot.impresora import ImpresionError
from telegram import Chat, Document, Message
from telegram.error import BadRequest

from .test_telegram import OPERADOR_CHAT_ID, _contexto


def _ctx(estado: EstadoDialogo = EstadoDialogo.ESPERANDO_CONFIRMACION) -> MagicMock:
    context = _contexto({"sesion": SesionDialogo(chat_id=OPERADOR_CHAT_ID, estado=estado)})
    context.bot.edit_message_reply_markup = AsyncMock()
    context.bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=50))
    context.bot_data["impresora"] = AsyncMock()
    archivo = AsyncMock()
    archivo.download_as_bytearray.return_value = bytearray(b"%PDF-1")
    context.bot.get_file = AsyncMock(return_value=archivo)
    return context


def _toque(data: str, mensaje_id: int = 50, chat_id: int = OPERADOR_CHAT_ID) -> MagicMock:
    update = MagicMock()
    update.effective_chat = SimpleNamespace(id=chat_id)
    update.effective_user = SimpleNamespace(first_name="Álvaro")
    update.callback_query.data = data
    update.callback_query.answer = AsyncMock()
    update.callback_query.message = Message(
        message_id=mensaje_id,
        date=datetime.now(UTC),
        chat=Chat(chat_id, "private"),
        document=Document("archivo", "unico", file_name="Recibo_1.pdf"),
    )
    return update


def _etiquetas(teclado: object) -> list[str]:
    return [] if teclado is None else [b.text for fila in teclado.inline_keyboard for b in fila]  # type: ignore[attr-defined]  # se recibe de un mock


@pytest.fixture
def procesar(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    mock = AsyncMock()
    monkeypatch.setattr(bot_telegram, "_procesar_texto_entrante", mock)
    return mock


@pytest.mark.parametrize(
    ("estado", "esperado"),
    [
        (EstadoDialogo.ESPERANDO_CONFIRMACION, ["Sí, confirmar", "No, cancelar"]),
        (EstadoDialogo.ESPERANDO_CONFIRMACION_WPP, ["Sí, enviar", "No enviar"]),
        (EstadoDialogo.ESPERANDO_MENSAJE, []),
        (EstadoDialogo.ESPERANDO_DESAMBIGUACION, []),
    ],
)
async def test_las_preguntas_de_si_o_no_llevan_botones(estado: EstadoDialogo, esperado: list[str]) -> None:
    context = _ctx(estado)
    await bot_telegram._responder(context, OPERADOR_CHAT_ID, RespuestaDialogo(texto="¿Confirmo?"))
    assert _etiquetas(context.bot.send_message.call_args.kwargs["reply_markup"]) == esperado


async def test_eliminar_un_recibo_lo_dice_en_el_boton() -> None:
    context = _ctx()
    context.chat_data["sesion"].eliminacion_pendiente = MagicMock()
    await bot_telegram._responder(context, OPERADOR_CHAT_ID, RespuestaDialogo(texto="¿Lo elimino?"))
    assert _etiquetas(context.bot.send_message.call_args.kwargs["reply_markup"])[0] == "Sí, eliminar"


@pytest.mark.parametrize(("boton", "texto"), [("pregunta:si", "sí"), ("pregunta:no", "no")])
async def test_tocar_el_boton_equivale_a_escribirlo_y_solo_vale_una_vez(
    procesar: AsyncMock, boton: str, texto: str
) -> None:
    context = _ctx()
    await bot_telegram._responder(context, OPERADOR_CHAT_ID, RespuestaDialogo(texto="¿Confirmo?"))

    await bot_telegram.on_boton(_toque(boton), context)
    await bot_telegram.on_boton(_toque(boton), context)

    procesar.assert_awaited_once()
    assert procesar.await_args.args[2] == texto


async def test_un_boton_viejo_no_confirma_otra_operacion(procesar: AsyncMock) -> None:
    context = _ctx()
    await bot_telegram._responder(context, OPERADOR_CHAT_ID, RespuestaDialogo(texto="¿Confirmo?"))

    update = _toque("pregunta:si", mensaje_id=20)
    await bot_telegram.on_boton(update, context)

    procesar.assert_not_awaited()
    assert update.callback_query.answer.await_args.kwargs["show_alert"] is True


async def test_si_la_pregunta_vencio_el_boton_no_hace_nada(procesar: AsyncMock) -> None:
    context = _ctx()
    await bot_telegram._responder(context, OPERADOR_CHAT_ID, RespuestaDialogo(texto="¿Confirmo?"))
    context.job.chat_id = OPERADOR_CHAT_ID
    await bot_telegram._on_timeout_job(context)

    await bot_telegram.on_boton(_toque("pregunta:si"), context)

    procesar.assert_not_awaited()


async def test_un_chat_no_autorizado_no_puede_usar_botones(procesar: AsyncMock) -> None:
    context = _ctx()
    context.chat_data["mensaje_pregunta"] = 50
    context.chat_data["por_imprimir"] = {50}
    for boton in ("pregunta:si", "imprimir:si"):
        await bot_telegram.on_boton(_toque(boton, chat_id=111), context)
    procesar.assert_not_awaited()
    context.bot_data["impresora"].imprimir.assert_not_awaited()


@pytest.mark.parametrize(("nombre", "con_boton"), [("Recibo_1.pdf", True), ("Recibo_1.xlsx", False)])
async def test_solo_los_pdf_llevan_boton_de_imprimir(nombre: str, con_boton: bool) -> None:
    context = _ctx()
    await bot_telegram.enviar_pdf(context, OPERADOR_CHAT_ID, b"x", nombre)
    teclado = context.bot.send_document.call_args.kwargs["reply_markup"]
    assert _etiquetas(teclado) == (["🖨️ Imprimir"] if con_boton else [])


async def test_sin_impresora_configurada_no_sale_el_boton() -> None:
    context = _ctx()
    context.bot_data["impresora"] = None
    await bot_telegram.enviar_pdf(context, OPERADOR_CHAT_ID, b"x", "Recibo_1.pdf")
    assert context.bot.send_document.call_args.kwargs["reply_markup"] is None


async def test_imprimir_pregunta_antes_y_un_doble_toque_no_repite() -> None:
    context = _ctx()
    imprimir = context.bot_data["impresora"].imprimir

    await bot_telegram.on_boton(_toque("imprimir"), context)
    imprimir.assert_not_awaited()
    botones = context.bot.edit_message_reply_markup
    assert _etiquetas(botones.await_args.kwargs["reply_markup"]) == ["Sí, imprimir", "No"]

    await bot_telegram.on_boton(_toque("imprimir:si"), context)
    await bot_telegram.on_boton(_toque("imprimir:si"), context)

    imprimir.assert_awaited_once_with(b"%PDF-1", "Recibo_1.pdf")
    assert "mandé a imprimir" in context.bot.send_message.await_args.kwargs["text"]


async def test_decir_que_no_deja_el_boton_y_no_imprime() -> None:
    context = _ctx()
    await bot_telegram.on_boton(_toque("imprimir"), context)
    await bot_telegram.on_boton(_toque("imprimir:no"), context)
    context.bot_data["impresora"].imprimir.assert_not_awaited()
    teclado = context.bot.edit_message_reply_markup.await_args.kwargs["reply_markup"]
    assert _etiquetas(teclado) == ["🖨️ Imprimir"]


async def test_si_falla_la_impresion_se_avisa_y_se_puede_repetir() -> None:
    context = _ctx()
    context.bot.edit_message_reply_markup.side_effect = BadRequest("no se pudo cambiar")
    context.bot_data["impresora"].imprimir.side_effect = ImpresionError("No se pudo.")
    await bot_telegram.on_boton(_toque("imprimir"), context)
    await bot_telegram.on_boton(_toque("imprimir:si"), context)
    assert context.bot.send_message.await_args.kwargs["text"].endswith("No se pudo.")


async def test_primero_el_recibo_luego_imprimir_y_de_ultimo_whatsapp() -> None:
    context = _ctx(EstadoDialogo.ESPERANDO_CONFIRMACION_WPP)
    orden: list[tuple[str, list[str]]] = []

    async def texto(**kw: object) -> SimpleNamespace:
        orden.append((str(kw["text"]), _etiquetas(kw["reply_markup"])))
        return SimpleNamespace(message_id=50 + len(orden))

    async def documento(**kw: object) -> SimpleNamespace:
        orden.append(("PDF", _etiquetas(kw["reply_markup"])))
        return SimpleNamespace(message_id=50 + len(orden))

    context.bot.send_message.side_effect = texto
    context.bot.send_document.side_effect = documento
    await bot_telegram._responder(
        context,
        OPERADOR_CHAT_ID,
        RespuestaDialogo(
            texto="Listo.",
            documento_pdf=b"%PDF-1",
            nombre_documento="Recibo_1.pdf",
            ofrecer_imprimir=True,
            pregunta="¿Lo envío?",
        ),
    )
    assert orden == [
        ("Listo.", []),
        ("PDF", ["🖨️ Imprimir"]),
        ("¿Lo imprimo?", ["Sí, imprimir", "No"]),
        ("¿Lo envío?", ["Sí, enviar", "No enviar"]),
    ]
    assert context.bot.send_message.await_args_list[1].kwargs["reply_to_message_id"] == 52

    # Imprimir no responde ni invalida la pregunta de WhatsApp.
    toque = _toque("imprimir:si", mensaje_id=53)
    pdf = toque.callback_query.message
    toque.callback_query.message = Message(
        message_id=53, date=pdf.date, chat=pdf.chat, text="¿Lo imprimo?", reply_to_message=pdf
    )
    await bot_telegram.on_boton(toque, context)
    context.bot_data["impresora"].imprimir.assert_awaited_once_with(b"%PDF-1", "Recibo_1.pdf")
    assert context.bot.edit_message_reply_markup.await_args.kwargs["reply_markup"] is None
    assert context.chat_data["mensaje_pregunta"] == 54


async def test_si_no_se_pudo_mandar_el_pdf_igual_se_pregunta_por_whatsapp() -> None:
    context = _ctx(EstadoDialogo.ESPERANDO_CONFIRMACION_WPP)
    context.bot.send_document.side_effect = BadRequest("caído")
    await bot_telegram._responder(
        context,
        OPERADOR_CHAT_ID,
        RespuestaDialogo(
            texto="Listo.",
            documento_pdf=b"x",
            nombre_documento="r.pdf",
            ofrecer_imprimir=True,
            pregunta="¿Lo envío?",
        ),
    )
    textos = [c.kwargs["text"] for c in context.bot.send_message.await_args_list]
    assert "quedó guardada" in textos[1]
    assert textos[2].endswith("¿Lo envío?")
