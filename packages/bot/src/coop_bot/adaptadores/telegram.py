"""Adaptador de Telegram: capa delgada sobre python-telegram-bot.

Descarga audio, llama a Whisper/NLU, y delega toda la lógica de negocio a
`MaquinaEstados`. No conoce las reglas de la cooperativa ni los schemas de
`coop_contracts` más allá de lo que `dialogo.estados` expone.
"""

# mypy: disable-error-code="type-arg"
from __future__ import annotations

import io
import json
import logging
from datetime import time, timedelta, timezone
from typing import Any, cast

from coop_contracts.notificador import Notificador
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Message, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from coop_bot import entorno
from coop_bot.api.cliente import ApiClient, ApiError
from coop_bot.config import Config
from coop_bot.dialogo.estados import (
    TIMEOUT_SEGUNDOS,
    EstadoDialogo,
    MaquinaEstados,
    RespuestaDialogo,
    SesionDialogo,
)
from coop_bot.dialogo.lenguaje import es_agradecimiento, es_saludo
from coop_bot.impresora import ImpresionError, Impresora
from coop_bot.nlu.llm_client import LlmClient
from coop_bot.nlu.vocabulario import Vocabulario
from coop_bot.nlu.whisper_client import WhisperClient
from coop_bot.notificaciones.entregas import consultar_entregas
from coop_bot.notificaciones.procesador import ResumenProcesamiento, procesar_pendientes
from coop_bot.notificaciones.redactor import redactar

logger = logging.getLogger(__name__)

_CLAVE_SESION = "sesion"
# Mensaje de la última pregunta de sí/no: sus botones son los únicos que valen.
_CLAVE_PREGUNTA = "mensaje_pregunta"
# PDF a los que se les tocó «Imprimir» y falta confirmar.
_CLAVE_IMPRIMIR = "por_imprimir"

# Lo que mandan los botones. Los de sí/no se tratan como si se hubiera escrito.
_BOTON_SI = "pregunta:si"
_BOTON_NO = "pregunta:no"
_BOTON_IMPRIMIR = "imprimir"
_BOTON_IMPRIMIR_SI = "imprimir:si"
_BOTON_IMPRIMIR_NO = "imprimir:no"
_INTERVALO_NOTIFICACIONES_SEGUNDOS = 60
# Colombia no tiene horario de verano: UTC-5 fijo todo el año.
_HORA_RECORDATORIOS_MORA = time(hour=9, minute=0, tzinfo=timezone(timedelta(hours=-5)))


def _nombre_operador(update: Update) -> str:
    """Nombre de pila del perfil de Telegram de quien escribe. Se usa para
    saludar por nombre (Álvaro, Mary, Jose...). Cadena vacía si no viene."""
    if update.effective_user is None:
        return ""
    return (update.effective_user.first_name or "").strip()


def _mensaje_bienvenida(update: Update) -> str:
    nombre = _nombre_operador(update)
    saludo = f"Hola {nombre}" if nombre else "Hola"
    return (
        f"{saludo}, soy tu asistente de la cooperativa BGC. ¿En qué te ayudo hoy?\n\n"
        "Puedes pedirme registrar un aporte, un pago de cuota, un retiro, "
        "crear un crédito, o consultarme el saldo de un socio o de una familia, las "
        "cuotas de un crédito, o cuánto hay en caja. También entiendo notas de voz, "
        "y puedes decirme «sin mora» si a un pago no se le cobra la mora.\n\n"
        "Si no sabes cómo pedir algo, pregúntame — por ejemplo «¿qué necesitas "
        "para crear un crédito?» y te explico."
    )


def registrar_handlers(application: Application) -> None:
    application.add_handler(CommandHandler("start", on_start))
    application.add_handler(CommandHandler("cancelar", on_cancelar))
    application.add_handler(CallbackQueryHandler(on_boton))
    application.add_handler(MessageHandler(filters.VOICE, on_voice))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))


def registrar_jobs(application: Application) -> None:
    """Procesa la cola de notificaciones pendientes en segundo plano.

    Nunca bloquea el flujo conversacional (ver ADR-010) — corre como job
    periódico independiente del diálogo con el operador.
    """
    if application.job_queue is None:
        return
    application.job_queue.run_repeating(
        _on_procesar_notificaciones,
        interval=_INTERVALO_NOTIFICACIONES_SEGUNDOS,
        first=_INTERVALO_NOTIFICACIONES_SEGUNDOS,
        name="procesar_notificaciones",
    )
    application.job_queue.run_daily(
        _on_generar_recordatorios_mora,
        time=_HORA_RECORDATORIOS_MORA,
        name="generar_recordatorios_mora",
    )


async def _on_procesar_notificaciones(context: ContextTypes.DEFAULT_TYPE) -> None:
    resumen = await procesar_pendientes(_api_client(context), _notificador(context))
    if resumen.enviadas or resumen.fallidas:
        logger.info(
            "Cola de notificaciones procesada: %s enviadas, %s fallidas",
            resumen.enviadas,
            resumen.fallidas,
        )
    for error in resumen.errores:
        logger.warning("Error procesando la cola de notificaciones: %s", error)

    aviso = _texto_aviso_operador(resumen)
    if aviso:
        nombres = [e.socio_nombre for e in resumen.envios] + [n for n, _ in resumen.fallos]
        for chat_id in _config(context).telegram_operador_chat_ids:
            await enviar_texto(context, chat_id, await _con_personalidad(context, chat_id, aviso, nombres))

    await _avisar_entregas(context)


async def _avisar_entregas(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Le cuenta al operador lo que Meta informó de la entrega real (llegó, no
    llegó y por qué, o sin confirmación). Solo se marca como avisado si el
    mensaje salió a Telegram: si falla, se reintenta en el siguiente ciclo."""
    cliente = _api_client(context)
    texto, ids, nombres = await consultar_entregas(cliente)
    if not texto:
        return
    enviado = False
    for chat_id in _config(context).telegram_operador_chat_ids:
        try:
            await enviar_texto(context, chat_id, await _con_personalidad(context, chat_id, texto, nombres))
            enviado = True
        except TelegramError:
            logger.exception("No se pudo avisar la entrega de WhatsApp al chat %s", chat_id)
    if not enviado:
        return
    try:
        await cliente.marcar_entregas_avisadas(ids)
    except ApiError as exc:
        # Peor caso: se repite el aviso en el siguiente ciclo. Mejor que perderlo.
        logger.warning("No se pudo marcar las entregas como avisadas: %s", exc.mensaje)


async def _con_personalidad(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, texto: str, nombres: list[str]
) -> str:
    """El aviso redactado por el LLM, saludando al operador por su nombre de
    Telegram. Si algo falla, el texto fijo (ver `redactor.redactar`)."""
    return await redactar(
        texto, context.bot_data.get("llm_client"), nombres, await _nombre_operador_del_chat(context, chat_id)
    )


async def _nombre_operador_del_chat(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> str | None:
    """Primer nombre del operador en Telegram (sin un `update` a mano, porque
    estos avisos salen de jobs), consultado una vez y guardado."""
    cache: dict[int, str | None] = context.bot_data.setdefault("nombres_operador", {})
    if chat_id not in cache:
        try:
            chat = await context.bot.get_chat(chat_id)
            cache[chat_id] = chat.first_name or None
        except TelegramError:
            return None
    return cache[chat_id]


async def _on_generar_recordatorios_mora(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Encola los recordatorios de mora próxima (cuotas que hoy cumplen su
    fecha de pago, ver ADR-010). El envío en sí lo hace
    `_on_procesar_notificaciones`, que corre cada minuto y recoge lo que este
    job deje en la cola."""
    try:
        encoladas = await _api_client(context).generar_recordatorios_mora()
    except ApiError as exc:
        logger.warning("No se pudo generar los recordatorios de mora: %s", exc.mensaje)
        return
    if encoladas:
        logger.info("Recordatorios de cuota próxima encolados: %s", encoladas)


def _texto_recordatorio_cuota(nombre: str, detalle: str | None) -> str:
    """Redacta, en primera persona (como asistente personal), lo que se le
    avisó al socio. Si el detalle no trae los datos de la cuota (no debería
    pasar, ver `recordatorios_wire.py`), cae a una frase genérica en vez de
    reventar el aviso completo."""
    datos: dict[str, str] = {}
    if detalle:
        try:
            datos = json.loads(detalle)
        except ValueError:
            datos = {}
    numero_cuota = datos.get("numero_cuota")
    numero_letra = datos.get("numero_letra")
    fecha_mora = datos.get("fecha_mora")
    if numero_cuota and numero_letra and fecha_mora:
        return (
            f"• Te informo que le avisé a {nombre} que la cuota #{numero_cuota} "
            f"del crédito #{numero_letra} vence pronto y entra en mora el {fecha_mora}."
        )
    return f"• Te informo que le avisé a {nombre} que se le vence una cuota pronto."


def _texto_aviso_operador(resumen: ResumenProcesamiento) -> str:
    """Le cuenta al operador qué se le mandó a cada socio. Distingue
    'comprobante' (recibo/liquidación) de 'recordatorio de cuota' — llamar
    comprobante a un recordatorio confundía al operador, que pensaba que era
    un pago cuando en realidad es un aviso de que una cuota está por vencer.
    Vacío si no hubo nada que reportar."""
    lineas: list[str] = []

    entregados = [e for e in resumen.envios if e.entregado]
    recordatorios = [e for e in entregados if e.documento_tipo == "recordatorio_cuota"]
    comprobantes = [e for e in entregados if e.documento_tipo != "recordatorio_cuota"]

    if comprobantes:
        lineas.append("✅ Ya recibieron su comprobante por WhatsApp:")
        lineas += [f"• {e.socio_nombre}" for e in comprobantes]

    if recordatorios:
        if lineas:
            lineas.append("")
        lineas.append("🔔 Recordatorios de cuota próxima a vencer:")
        lineas += [_texto_recordatorio_cuota(e.socio_nombre, e.detalle) for e in recordatorios]

    # El fallback wa.me no envía nada por sí solo: genera un link que alguien
    # tiene que abrir. Se reporta aparte para no dar por entregado lo que no lo está.
    # Lo aceptado por Cloud API tampoco se da por entregado aquí: su resultado
    # real llega después por webhook (ver `_avisar_entregas`).
    pendientes_manuales = [e for e in resumen.envios if e.canal == "wa_me_link"]
    if pendientes_manuales:
        if lineas:
            lineas.append("")
        lineas.append("📎 Estos quedaron listos para enviar a mano (ábrele el link):")
        lineas += [f"• {e.socio_nombre}: {e.wa_me_url}" for e in pendientes_manuales]

    if resumen.fallos:
        if lineas:
            lineas.append("")
        lineas.append("⚠️ No pude enviarle el comprobante a:")
        lineas += [f"• {nombre} ({error or 'error desconocido'})" for nombre, error in resumen.fallos]

    return "\n".join(lineas)


# ── Handlers ─────────────────────────────────────────────────────────────────


async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _es_operador(update, context):
        return
    chat_id = _chat_id(update)
    await enviar_texto(context, chat_id, _mensaje_bienvenida(update))


async def on_cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _es_operador(update, context):
        return
    chat_id = _chat_id(update)
    sesion = _obtener_sesion(context, chat_id)
    maquina = MaquinaEstados(sesion, _api_client(context))
    respuesta = maquina.cancelar_explicito()
    await _responder(context, chat_id, respuesta)


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _es_operador(update, context):
        return
    if update.message is None or update.message.voice is None:
        return
    chat_id = _chat_id(update)

    archivo = await context.bot.get_file(update.message.voice.file_id)
    audio_bytes = bytes(await archivo.download_as_bytearray())

    try:
        vocabulario = _vocabulario(context)
        nombres = await vocabulario.para_audio() if vocabulario else None
        texto = await _whisper_client(context).transcribir(audio_bytes, nombres=nombres)
    except Exception:  # noqa: BLE001 - cualquier falla de Whisper es recuperable
        logger.exception("Fallo al transcribir audio del chat %s", chat_id)
        await enviar_texto(context, chat_id, "No pude procesar tu nota de voz, intenta de nuevo.")
        return

    await _procesar_texto_entrante(update, context, texto)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _es_operador(update, context):
        return
    if update.message is None or update.message.text is None:
        return
    await _procesar_texto_entrante(update, context, update.message.text)


async def on_boton(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    consulta = update.callback_query
    if consulta is None:
        return
    if not _es_operador(update, context):
        await consulta.answer()
        return
    mensaje = consulta.message
    if not isinstance(mensaje, Message):
        await consulta.answer("Ese mensaje es muy viejo. Pídemelo de nuevo.", show_alert=True)
        return

    if consulta.data in (_BOTON_SI, _BOTON_NO):
        sesion = _obtener_sesion(context, _chat_id(update))
        # Un botón viejo no puede confirmar una operación distinta a la que muestra.
        vigente = _datos_chat(context).get(_CLAVE_PREGUNTA) == mensaje.message_id
        if not vigente or _teclado_pregunta(sesion) is None:
            await consulta.answer("Esa pregunta ya no está activa.", show_alert=True)
            await _poner_botones(context, mensaje.chat.id, mensaje.message_id, None)
            return
        await consulta.answer()
        await _quitar_botones_pregunta(context, mensaje.chat.id)
        await _procesar_texto_entrante(update, context, "sí" if consulta.data == _BOTON_SI else "no")
        return

    await consulta.answer()
    if consulta.data in (_BOTON_IMPRIMIR, _BOTON_IMPRIMIR_SI, _BOTON_IMPRIMIR_NO):
        await _atender_impresion(context, mensaje, consulta.data)


async def _atender_impresion(context: ContextTypes.DEFAULT_TYPE, mensaje: Message, boton: str) -> None:
    """Pregunta antes de imprimir y manda el mismo PDF que está en el chat.

    Los botones pueden estar debajo del PDF o en el «¿Lo imprimo?» que se manda
    después de una operación, como respuesta al PDF."""
    impresora = _impresora(context)
    chat_id, mensaje_id = mensaje.chat.id, mensaje.message_id
    en_pregunta = mensaje.document is None and mensaje.reply_to_message is not None
    documento = mensaje.document
    if documento is None and mensaje.reply_to_message is not None:
        documento = mensaje.reply_to_message.document
    if impresora is None or documento is None:
        await _poner_botones(context, chat_id, mensaje_id, None)
        return

    # En la pregunta, los botones se van al responder: el PDF conserva el suyo.
    al_terminar = None if en_pregunta else _teclado_imprimir("Imprimir otra vez")
    sin_imprimir = None if en_pregunta else _teclado_imprimir("Imprimir")
    por_imprimir = _por_imprimir(context)
    # Sin una pregunta pendiente (un doble toque, o el bot se reinició) se vuelve
    # a preguntar en vez de imprimir: así nunca salen dos hojas por accidente.
    if boton == _BOTON_IMPRIMIR or (boton == _BOTON_IMPRIMIR_SI and mensaje_id not in por_imprimir):
        por_imprimir.add(mensaje_id)
        await _poner_botones(context, chat_id, mensaje_id, _TECLADO_CONFIRMAR_IMPRESION)
        return

    por_imprimir.discard(mensaje_id)
    if boton == _BOTON_IMPRIMIR_NO:
        await _poner_botones(context, chat_id, mensaje_id, sin_imprimir)
        return

    await _poner_botones(context, chat_id, mensaje_id, None)
    nombre = documento.file_name or "documento.pdf"
    try:
        archivo = await context.bot.get_file(documento.file_id)
        pdf = bytes(await archivo.download_as_bytearray())
        await impresora.imprimir(pdf, nombre)
    except (ImpresionError, TelegramError) as exc:
        texto = exc.mensaje if isinstance(exc, ImpresionError) else "No pude leer el PDF para imprimirlo."
        await _poner_botones(context, chat_id, mensaje_id, sin_imprimir)
        await enviar_texto(context, chat_id, texto)
        return
    await _poner_botones(context, chat_id, mensaje_id, al_terminar)
    await enviar_texto(
        context,
        chat_id,
        f"Listo, mandé a imprimir {nombre}. Si la impresora está apagada, sale cuando la prendas "
        "(tienes hasta 72 horas).",
    )


# ── Orquestación ─────────────────────────────────────────────────────────────


async def _procesar_texto_entrante(update: Update, context: ContextTypes.DEFAULT_TYPE, texto: str) -> None:
    chat_id = _chat_id(update)
    sesion = _obtener_sesion(context, chat_id)
    maquina = MaquinaEstados(sesion, _api_client(context))

    if sesion.estado == EstadoDialogo.ESPERANDO_DESAMBIGUACION:
        respuesta = await maquina.recibir_respuesta_desambiguacion(texto)
    elif sesion.estado == EstadoDialogo.ESPERANDO_CONFIRMACION:
        respuesta = await maquina.recibir_confirmacion(texto)
    elif sesion.estado == EstadoDialogo.ESPERANDO_CONFIRMACION_WPP:
        respuesta = await maquina.recibir_confirmacion_wpp(texto)
    elif sesion.estado == EstadoDialogo.ESPERANDO_MENSAJE:
        if es_saludo(texto):
            await enviar_texto(context, chat_id, _mensaje_bienvenida(update))
            return
        if es_agradecimiento(texto):
            nombre = _nombre_operador(update)
            despedida = f"Con gusto, {nombre}." if nombre else "Con gusto."
            await enviar_texto(context, chat_id, f"{despedida} Aquí estoy si necesitas algo más.")
            return
        texto_para_llm = f"{sesion.texto_acumulado}. {texto}" if sesion.texto_acumulado else texto
        try:
            vocabulario = _vocabulario(context)
            contexto = await vocabulario.para_llm() if vocabulario else None
            intencion = await _llm_client(context).interpretar(texto_para_llm, contexto)
        except Exception:  # noqa: BLE001 - cualquier falla del LLM es recuperable
            logger.exception("Fallo al interpretar mensaje del chat %s", chat_id)
            await enviar_texto(context, chat_id, "No pude interpretar tu mensaje, intenta de nuevo.")
            return
        respuesta = await maquina.procesar_intencion(intencion)
    else:
        await enviar_texto(context, chat_id, "Un momento, sigo procesando tu solicitud anterior.")
        return

    await _responder(context, chat_id, respuesta)


async def _responder(context: ContextTypes.DEFAULT_TYPE, chat_id: int, respuesta: RespuestaDialogo) -> None:
    await _quitar_botones_pregunta(context, chat_id)
    teclado = _teclado_pregunta(_sesion_existente(context))
    # Los botones van en el mensaje que pregunta: el último, si hay pregunta aparte.
    enviado = await enviar_texto(
        context, chat_id, respuesta.texto, None if respuesta.pregunta is not None else teclado
    )
    if respuesta.documento_pdf is not None and respuesta.nombre_documento is not None:
        await _entregar_documento(context, chat_id, respuesta)
    if respuesta.pregunta is not None:
        enviado = await enviar_texto(context, chat_id, respuesta.pregunta, teclado)
    if teclado is not None:
        _datos_chat(context)[_CLAVE_PREGUNTA] = enviado.message_id
    for nombre, contenido in respuesta.documentos:
        await enviar_pdf(context, chat_id, contenido, nombre)
    if respuesta.cancelar_timeout:
        _cancelar_timeout(context, chat_id)
    if respuesta.requiere_timeout:
        _programar_timeout(context, chat_id)


async def _entregar_documento(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, respuesta: RespuestaDialogo
) -> None:
    """Manda el documento y, si es el comprobante de una operación, pregunta si
    se imprime. Si Telegram falla se avisa y se sigue: la operación ya quedó
    guardada y falta preguntar por el envío al socio."""
    assert respuesta.documento_pdf is not None and respuesta.nombre_documento is not None
    nombre = respuesta.nombre_documento
    try:
        entregado = await enviar_pdf(context, chat_id, respuesta.documento_pdf, nombre)
    except TelegramError:
        logger.exception("No se pudo entregar %s en el chat %s", nombre, chat_id)
        await enviar_texto(context, chat_id, "La operación quedó guardada, pero no pude mandarte el PDF.")
        return
    if respuesta.ofrecer_imprimir and _es_imprimible(context, nombre):
        pregunta = await enviar_texto(
            context,
            chat_id,
            "¿Lo imprimo?",
            _TECLADO_CONFIRMAR_IMPRESION,
            responde_a=entregado.message_id,
        )
        _por_imprimir(context).add(pregunta.message_id)


async def _on_timeout_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    job = context.job
    if job is None or job.chat_id is None:
        return
    chat_id = job.chat_id
    sesion = _sesion_existente(context)
    if sesion is None:
        return
    maquina = MaquinaEstados(sesion, _api_client(context))
    respuesta = maquina.cancelar_por_timeout()
    await _quitar_botones_pregunta(context, chat_id)
    await enviar_texto(context, chat_id, respuesta.texto)


# ── Envío de mensajes ────────────────────────────────────────────────────────


async def enviar_texto(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    texto: str,
    teclado: InlineKeyboardMarkup | None = None,
    responde_a: int | None = None,
) -> Message:
    # Único embudo de respuestas del bot: aquí se antepone el aviso de entorno
    # para que ningún mensaje de pruebas pueda confundirse con uno real.
    return await context.bot.send_message(
        chat_id=chat_id, text=entorno.prefijo() + texto, reply_markup=teclado, reply_to_message_id=responde_a
    )


async def enviar_pdf(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    contenido: bytes,
    nombre_archivo: str,
    caption: str | None = None,
) -> Message:
    documento = InputFile(io.BytesIO(contenido), filename=nombre_archivo)
    if caption:
        caption = entorno.prefijo() + caption
    teclado = _teclado_imprimir("Imprimir") if _es_imprimible(context, nombre_archivo) else None
    return await context.bot.send_document(
        chat_id=chat_id, document=documento, caption=caption, reply_markup=teclado
    )


# ── Botones ──────────────────────────────────────────────────────────────────

_TECLADO_CONFIRMAR_IMPRESION = InlineKeyboardMarkup(
    [
        [
            InlineKeyboardButton("Sí, imprimir", callback_data=_BOTON_IMPRIMIR_SI),
            InlineKeyboardButton("No", callback_data=_BOTON_IMPRIMIR_NO),
        ]
    ]
)


def _es_imprimible(context: ContextTypes.DEFAULT_TYPE, nombre_archivo: str) -> bool:
    """El Excel también se entrega como documento, pero solo se imprimen los PDF."""
    return _impresora(context) is not None and nombre_archivo.lower().endswith(".pdf")


def _por_imprimir(context: ContextTypes.DEFAULT_TYPE) -> set[int]:
    return cast("set[int]", _datos_chat(context).setdefault(_CLAVE_IMPRIMIR, set()))


def _teclado_imprimir(etiqueta: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(f"🖨️ {etiqueta}", callback_data=_BOTON_IMPRIMIR)]])


def _teclado_pregunta(sesion: SesionDialogo | None) -> InlineKeyboardMarkup | None:
    """Botones de sí/no si el diálogo está esperando una confirmación. Escribir
    o decir la respuesta sigue funcionando igual."""
    if sesion is None:
        return None
    if sesion.estado == EstadoDialogo.ESPERANDO_CONFIRMACION_WPP:
        si, no = "Sí, enviar", "No enviar"
    elif sesion.estado != EstadoDialogo.ESPERANDO_CONFIRMACION:
        return None
    elif sesion.eliminacion_pendiente is not None:
        si, no = "Sí, eliminar", "No, dejarlo"
    else:
        si, no = "Sí, confirmar", "No, cancelar"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(si, callback_data=_BOTON_SI),
                InlineKeyboardButton(no, callback_data=_BOTON_NO),
            ]
        ]
    )


async def _quitar_botones_pregunta(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    """La pregunta anterior ya se respondió (o venció): sus botones dejan de valer."""
    mensaje_id = _datos_chat(context).pop(_CLAVE_PREGUNTA, None)
    if mensaje_id is not None:
        await _poner_botones(context, chat_id, mensaje_id, None)


async def _poner_botones(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, mensaje_id: int, teclado: InlineKeyboardMarkup | None
) -> None:
    """Cambia los botones de un mensaje. Es solo apariencia: si Telegram falla,
    no se interrumpe la operación en curso."""
    try:
        await context.bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=mensaje_id, reply_markup=teclado
        )
    except TelegramError as exc:
        logger.info("No se pudieron cambiar los botones del mensaje %s: %s", mensaje_id, exc)


# ── Timeout (5 minutos) ───────────────────────────────────────────────────────


def _nombre_job(chat_id: int) -> str:
    return f"timeout:{chat_id}"


def _programar_timeout(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    job_queue = context.job_queue
    if job_queue is None:
        return
    _cancelar_timeout(context, chat_id)
    job_queue.run_once(_on_timeout_job, when=TIMEOUT_SEGUNDOS, chat_id=chat_id, name=_nombre_job(chat_id))


def _cancelar_timeout(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    job_queue = context.job_queue
    if job_queue is None:
        return
    for job in job_queue.get_jobs_by_name(_nombre_job(chat_id)):
        job.schedule_removal()


# ── Sesión / clientes compartidos ─────────────────────────────────────────────


def _obtener_sesion(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> SesionDialogo:
    sesion = _sesion_existente(context)
    if sesion is not None:
        return sesion
    sesion = SesionDialogo(chat_id=chat_id)
    if context.chat_data is not None:
        context.chat_data[_CLAVE_SESION] = sesion
    return sesion


def _sesion_existente(context: ContextTypes.DEFAULT_TYPE) -> SesionDialogo | None:
    if context.chat_data is None:
        return None
    return cast(SesionDialogo | None, context.chat_data.get(_CLAVE_SESION))


def _datos_chat(context: ContextTypes.DEFAULT_TYPE) -> dict[Any, Any]:
    return context.chat_data if context.chat_data is not None else {}


def _impresora(context: ContextTypes.DEFAULT_TYPE) -> Impresora | None:
    return cast("Impresora | None", context.bot_data.get("impresora"))


def _api_client(context: ContextTypes.DEFAULT_TYPE) -> ApiClient:
    return cast(ApiClient, context.bot_data["api_client"])


def _whisper_client(context: ContextTypes.DEFAULT_TYPE) -> WhisperClient:
    return cast(WhisperClient, context.bot_data["whisper_client"])


def _vocabulario(context: ContextTypes.DEFAULT_TYPE) -> Vocabulario | None:
    return cast("Vocabulario | None", context.bot_data.get("vocabulario"))


def _llm_client(context: ContextTypes.DEFAULT_TYPE) -> LlmClient:
    return cast(LlmClient, context.bot_data["llm_client"])


def _notificador(context: ContextTypes.DEFAULT_TYPE) -> Notificador:
    return cast(Notificador, context.bot_data["notificador"])


def _config(context: ContextTypes.DEFAULT_TYPE) -> Config:
    return cast(Config, context.bot_data["config"])


def _chat_id(update: Update) -> int:
    assert update.effective_chat is not None
    return int(update.effective_chat.id)


def _es_operador(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if update.effective_chat is None:
        return False
    return _config(context).es_operador_autorizado(int(update.effective_chat.id))
