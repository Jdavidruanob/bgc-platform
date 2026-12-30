"""Cliente NLU: transcripción de texto -> `Intencion` estructurada vía OpenAI Chat."""

from __future__ import annotations

import json
import logging
from importlib import resources

from coop_contracts.intenciones import (
    IntDesconocida,
    Intencion,
)
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam
from pydantic import TypeAdapter, ValidationError

logger = logging.getLogger(__name__)

_INTENCION_ADAPTER: TypeAdapter[Intencion] = TypeAdapter(Intencion)


def _cargar_prompt_sistema() -> str:
    return resources.files("coop_bot.nlu").joinpath("prompt_sistema.txt").read_text(encoding="utf-8")


class LlmClient:
    def __init__(
        self, api_key: str, modelo: str = "gpt-4.1", modelo_respaldo: str | None = "gpt-4o-mini"
    ) -> None:
        self._client = AsyncOpenAI(api_key=api_key)
        self._modelo = modelo
        self._modelo_respaldo = modelo_respaldo
        self._prompt_sistema = _cargar_prompt_sistema()

    async def interpretar(self, texto: str, contexto: str | None = None) -> Intencion:
        """`contexto`: socios y familias reales, para corregir nombres mal oídos."""
        try:
            contenido = await self._pedir(self._modelo, texto, contexto)
        except Exception:
            if not self._modelo_respaldo or self._modelo_respaldo == self._modelo:
                raise
            logger.warning(
                "Falló la interpretación con %s; se reintenta con %s",
                self._modelo,
                self._modelo_respaldo,
                exc_info=True,
            )
            contenido = await self._pedir(self._modelo_respaldo, texto, contexto)
        intencion, error = self._parsear(contenido)
        if intencion is None:
            # Casi siempre entendió bien y solo dejó mal un campo: se le muestra
            # el error para que lo corrija, en vez de botar todo el mensaje.
            logger.warning("Respuesta del LLM inválida; se le pide corregirla: %s", error)
            try:
                corregido = await self._pedir(
                    self._modelo, texto, contexto, correccion=(contenido or "", error)
                )
                intencion, error = self._parsear(corregido)
            except Exception:
                logger.warning("Falló la corrección de la respuesta del LLM", exc_info=True)
        if intencion is None:
            logger.warning("El LLM no dio una respuesta válida: %s", error)
            return IntDesconocida(intencion="desconocida", texto_original=texto)
        return intencion

    async def _pedir(
        self, modelo: str, texto: str, contexto: str | None, correccion: tuple[str, str] | None = None
    ) -> str | None:
        """`correccion`: (respuesta anterior, por qué no sirvió)."""
        mensajes: list[ChatCompletionMessageParam] = [{"role": "system", "content": self._prompt_sistema}]
        if contexto:
            mensajes.append(
                {
                    "role": "system",
                    "content": (
                        f"{contexto}\n\nSi el operador menciona un nombre que suena parecido a uno de estos "
                        "(el texto viene de una nota de voz y puede traer errores), usa el nombre real tal "
                        "como aparece en la lista. Si no se parece a ninguno, déjalo como lo dijo."
                    ),
                }
            )
        mensajes.append({"role": "user", "content": texto})
        if correccion:
            anterior, error = correccion
            mensajes.append({"role": "assistant", "content": anterior})
            mensajes.append(
                {
                    "role": "user",
                    "content": (
                        f"Ese JSON no es válido: {error}\nCorrígelo con lo que dice el mensaje original y "
                        "devuelve el JSON completo. No inventes datos: si de verdad falta algo que no se "
                        'dijo, usa "incompleta".'
                    ),
                }
            )
        respuesta = await self._client.chat.completions.create(
            model=modelo,
            temperature=0,
            response_format={"type": "json_object"},
            messages=mensajes,
        )
        contenido: str | None = respuesta.choices[0].message.content
        return contenido

    async def completar(self, sistema: str, usuario: str) -> str | None:
        """Texto libre (no JSON): lo usa el redactor de avisos al operador.
        Temperatura alta a propósito, para que el saludo varíe cada día."""
        respuesta = await self._client.chat.completions.create(
            model=self._modelo,
            temperature=0.9,
            messages=[
                {"role": "system", "content": sistema},
                {"role": "user", "content": usuario},
            ],
        )
        return respuesta.choices[0].message.content

    def _parsear(self, contenido: str | None) -> tuple[Intencion | None, str]:
        """(intención, "") o (None, por qué no es válida)."""
        try:
            datos = json.loads(contenido or "")
        except json.JSONDecodeError:
            return None, "no es un objeto JSON"
        try:
            return _INTENCION_ADAPTER.validate_python(datos), ""
        except ValidationError as exc:
            return None, _resumir_error(exc)


def _resumir_error(exc: ValidationError) -> str:
    """Solo los errores del tipo de intención que el LLM eligió: la validación
    prueba con todos y los demás no vienen al caso. Sin los valores recibidos,
    porque esto va a los logs."""
    por_tipo: dict[str, list[str]] = {}
    descartados: set[str] = set()
    for error in exc.errors(include_input=False, include_url=False):
        tipo, *campo = (str(p) for p in error["loc"]) if error["loc"] else ("",)
        if campo == ["intencion"]:
            descartados.add(tipo)
        por_tipo.setdefault(tipo, []).append(f"{'.'.join(campo) or 'general'}: {error['msg']}")
    utiles = [m for tipo, mensajes in por_tipo.items() if tipo not in descartados for m in mensajes]
    return "; ".join(utiles) or "la «intencion» no existe"
