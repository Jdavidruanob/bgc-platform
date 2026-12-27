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
        return self._parsear(contenido, texto)

    async def _pedir(self, modelo: str, texto: str, contexto: str | None) -> str | None:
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

    def _parsear(self, contenido: str | None, texto_original: str) -> Intencion:
        if contenido is None:
            return IntDesconocida(intencion="desconocida", texto_original=texto_original)
        try:
            datos = json.loads(contenido)
            return _INTENCION_ADAPTER.validate_python(datos)
        except (json.JSONDecodeError, ValidationError):
            return IntDesconocida(intencion="desconocida", texto_original=texto_original)
