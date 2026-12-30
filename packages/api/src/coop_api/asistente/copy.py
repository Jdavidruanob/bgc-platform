"""Todos los textos en español del asistente de WhatsApp de socios, en un
solo lugar para poder ajustar el tono sin tocar la lógica de `flujo.py`.

Los ids de los botones del menú principal (`menu:*`) son el vocabulario que
entiende `flujo.py` — si cambian aquí, cambian ahí.
"""

from __future__ import annotations

from typing import Any

# (id, título) — título ≤ 20 caracteres, límite de Meta para botones.
MENU_PRINCIPAL: list[tuple[str, str]] = [
    ("menu:aportes", "Mi saldo de aportes"),
    ("menu:creditos", "Mis créditos"),
    ("menu:pagos", "Mis próximos pagos"),
]

BOTONES_LIQUIDACION_SI_NO: list[tuple[str, str]] = [
    ("liq:si", "Sí, por favor"),
    ("liq:no", "No, gracias"),
]

# Se ofrece después de cada respuesta: permite seguir consultando o cerrar
# la conversación con una despedida en vez de dejar caer la respuesta sola.
BOTONES_ALGO_MAS: list[tuple[str, str]] = [
    ("fin:otra", "Sí, algo más"),
    ("fin:no", "No, gracias"),
]


def primer_nombre(nombres: Any) -> str:
    partes = str(nombres or "").strip().split()
    return partes[0].capitalize() if partes else ""


def nombre_completo(socio: dict[str, Any]) -> str:
    return f"{socio.get('nombres', '')} {socio.get('apellidos', '')}".strip()


def saludo(socio: dict[str, Any]) -> str:
    return (
        f"Hola, {primer_nombre(socio.get('nombres'))} 👋\n\n"
        "Soy el asistente de BGC, con mucho gusto te ayudo.\n\n"
        "¿Qué deseas consultar?"
    )


def no_puedo_escuchar_audio() -> str:
    return "Por ahora no puedo escuchar notas de voz 🙈 Usa los botones y con gusto te ayudo."


def opcion_no_reconocida(socio: dict[str, Any]) -> str:
    return (
        f"Perdón, {primer_nombre(socio.get('nombres'))}, no reconocí esa opción 🙈\n\n"
        "Te dejo el menú de nuevo:"
    )


def pregunta_algo_mas() -> str:
    return "¿Deseas consultar algo más?"


def pregunta_otra_consulta(socio: dict[str, Any]) -> str:
    return f"Perfecto, {primer_nombre(socio.get('nombres'))}. ¿Qué más deseas consultar?"


def despedida(socio: dict[str, Any]) -> str:
    return (
        f"Con mucho gusto, {primer_nombre(socio.get('nombres'))} 🙌\n\n"
        "Quedo a tu servicio para cuando me necesites. ¡Que tengas un excelente día! ☀️"
    )


def saldo_de_aportes(socio: dict[str, Any], saldo_formateado: str) -> str:
    return f"El saldo de aportes de {nombre_completo(socio)} es: ${saldo_formateado} 💰"


def sin_creditos_activos(socio: dict[str, Any]) -> str:
    return f"En este momento no tienes créditos activos, {primer_nombre(socio.get('nombres'))} 😊"


def mis_creditos(letras: list[int]) -> str:
    if len(letras) == 1:
        cabecera = f"Tienes 1 crédito activo: letra #{letras[0]}."
    else:
        listado = ", ".join(f"#{n}" for n in letras)
        cabecera = f"Tienes {len(letras)} créditos activos: letra {listado}."
    plural = "de tus créditos" if len(letras) > 1 else "de tu crédito"
    return f"{cabecera}\n\n¿Deseas que te envíe la liquidación a día de hoy {plural}?"


def elegir_credito() -> str:
    return "¿De cuál crédito te envío la liquidación?"


def liquidacion_no_gracias(socio: dict[str, Any]) -> str:
    return f"Listo, {primer_nombre(socio.get('nombres'))}, cuando quieras aquí estoy 😊"


def preparando_liquidacion() -> str:
    return "Dame un momento, estoy preparando tu liquidación 📄"


def liquidacion_caption(letra_id: int, fecha_hoy: str) -> str:
    return f"Liquidación al día de hoy ({fecha_hoy}) de tu crédito con letra #{letra_id} ✅"


def recibo_caption(numero: int) -> str:
    return f"Recibo N.º {numero}"


def liquidacion_inicial_caption(letra_id: int) -> str:
    return f"Liquidación del crédito con letra #{letra_id}"


def comprobante_no_encontrado() -> str:
    return "Ese documento ya no está disponible. Escríbele a la cooperativa si lo necesitas."


def liquidacion_no_disponible() -> str:
    return "Ahora mismo no puedo generar ese documento 😕 Inténtalo de nuevo en unos minutos."


def sin_pagos_pendientes(socio: dict[str, Any]) -> str:
    return f"No tienes pagos pendientes en este momento, {primer_nombre(socio.get('nombres'))} 🎉"


def encabezado_proximos_pagos(socio: dict[str, Any]) -> str:
    return f"Estos son tus próximos pagos, {primer_nombre(socio.get('nombres'))}:"


def linea_cuota_vencida(letra_id: int, nro_cuota: int, cuota_total: int, fecha: str, mora: int) -> str:
    from coop_core.utils.formato import format_miles_colombian_int

    monto = format_miles_colombian_int(cuota_total)
    if mora > 0:
        return (
            f"• Letra #{letra_id}, cuota #{nro_cuota} — paga ${monto} "
            f"(venció el {fecha}, mora ${format_miles_colombian_int(mora)})"
        )
    return f"• Letra #{letra_id}, cuota #{nro_cuota} — paga ${monto} (venció el {fecha})"


def linea_proximo_pago(letra_id: int, nro_cuota: int, cuota_total: int, fecha: str) -> str:
    from coop_core.utils.formato import format_miles_colombian_int

    monto = format_miles_colombian_int(cuota_total)
    return f"• Letra #{letra_id}, cuota #{nro_cuota} — paga ${monto} para el {fecha}"
