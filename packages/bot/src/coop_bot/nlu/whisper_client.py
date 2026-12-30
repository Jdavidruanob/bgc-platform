"""Cliente de transcripción de audio (OpenAI)."""

from __future__ import annotations

import io
import logging

from openai import AsyncOpenAI

logger = logging.getLogger(__name__)

# Términos de la cooperativa: sin esta pista, «abono a capital» sale «abono acapital»
# y «letra» sale «Letra» de cualquier cosa. Los nombres de los socios se agregan aparte.
_PISTA_BASE = (
    "Nota de voz en español colombiano de un tesorero de una cooperativa de ahorro y crédito. "
    "Palabras frecuentes: aporte, abono a capital, cuota, letra, mora, sin mora, retiro, devolución, "
    "recibo, liquidación, crédito, socio, familia, caja, salario, mil, millón, lucas. "
)


class WhisperClient:
    def __init__(
        self,
        api_key: str,
        modelo: str = "gpt-4o-transcribe",
        modelo_respaldo: str | None = "whisper-1",
    ) -> None:
        self._client = AsyncOpenAI(api_key=api_key)
        self._modelo = modelo
        self._modelo_respaldo = modelo_respaldo

    async def transcribir(
        self, audio_bytes: bytes, filename: str = "audio.ogg", nombres: str | None = None
    ) -> str:
        pista = _PISTA_BASE + (f"Nombres de socios: {nombres}." if nombres else "")
        try:
            return await self._transcribir_con(self._modelo, audio_bytes, filename, pista)
        except Exception:
            if not self._modelo_respaldo or self._modelo_respaldo == self._modelo:
                raise
            logger.warning(
                "Falló la transcripción con %s; se reintenta con %s",
                self._modelo,
                self._modelo_respaldo,
                exc_info=True,
            )
            return await self._transcribir_con(self._modelo_respaldo, audio_bytes, filename, pista)

    async def _transcribir_con(self, modelo: str, audio_bytes: bytes, filename: str, pista: str) -> str:
        archivo = io.BytesIO(audio_bytes)
        archivo.name = filename
        transcripcion = await self._client.audio.transcriptions.create(
            model=modelo,
            file=archivo,
            language="es",
            prompt=pista,
            temperature=0,
        )
        return str(transcripcion.text)
