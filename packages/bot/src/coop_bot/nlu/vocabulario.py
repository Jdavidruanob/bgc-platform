"""Nombres reales de socios y familias, para que el audio y el LLM los reconozcan.

Whisper y el LLM no conocen a los socios de la cooperativa: sin esta lista,
«Magaly» se transcribe «Mágali» y «Karoll» «Carol». Con la lista a la mano (y
sin inventarla: sale de la base) pueden corregir al nombre real.
"""

from __future__ import annotations

import logging
import time
from collections import Counter

from coop_bot.api.cliente import ApiClient, ApiError

logger = logging.getLogger(__name__)

_TTL_SEGUNDOS = 600
# Para el prompt de la transcripción: apellidos frecuentes y nombres cortos.
_MAX_CARACTERES_AUDIO = 1000


class Vocabulario:
    def __init__(self, cliente: ApiClient, ttl: int = _TTL_SEGUNDOS) -> None:
        self._cliente = cliente
        self._ttl = ttl
        self._cargado_en = 0.0
        self._socios: list[str] = []
        self._familias: list[str] = []

    async def _refrescar(self) -> None:
        if self._socios and time.monotonic() - self._cargado_en < self._ttl:
            return
        try:
            socios = (await self._cliente.listar_socios()).socios
            self._socios = [s.nombre_completo for s in socios]
            self._familias = [f.nombre for f in (await self._cliente.listar_familias()).familias]
            self._cargado_en = time.monotonic()
        except ApiError:
            # Sin lista se sigue funcionando, solo que sin ayuda para los nombres.
            logger.warning("No se pudo cargar el vocabulario de socios", exc_info=True)

    async def para_audio(self) -> str | None:
        """Pista para el transcriptor: los apellidos que más se repiten y los
        nombres de pila. Sin los apellidos, «Burbano» se oye «Urbano»."""
        await self._refrescar()
        if not self._socios:
            return None
        apellidos = Counter(
            parte for completo in self._socios for parte in completo.split()[1:] if len(parte) > 3
        )
        nombres = [apellido for apellido, veces in apellidos.most_common() if veces > 1]
        vistos = {n.lower() for n in nombres}
        for completo in self._socios:
            for parte in completo.split()[:2]:
                if parte.lower() not in vistos:
                    vistos.add(parte.lower())
                    nombres.append(parte)
        texto = ", ".join(nombres)
        return texto[:_MAX_CARACTERES_AUDIO]

    async def para_llm(self) -> str | None:
        """Lista de socios y familias para que el LLM corrija nombres mal escritos."""
        await self._refrescar()
        if not self._socios:
            return None
        familias = f"\nFamilias: {', '.join(self._familias)}" if self._familias else ""
        return f"Socios de la cooperativa: {'; '.join(self._socios)}{familias}"
