"""Búsqueda de familias por nombre («la familia Toro Luna», «los Harvey»)."""

from __future__ import annotations

from coop_contracts.respuestas import FamiliaResumen

from coop_bot.dialogo.lenguaje import normalizar

_PREFIJOS = ("la familia de ", "la familia ", "familia de ", "familia ", "los de ", "los ", "las ", "el ")


def _sin_prefijo(texto: str) -> str:
    normal = normalizar(texto)
    for prefijo in _PREFIJOS:
        if normal.startswith(prefijo):
            return normal[len(prefijo) :].strip()
    return normal


def buscar_familia(familias: list[FamiliaResumen], texto: str) -> FamiliaResumen | None:
    """La familia que corresponde al nombre dicho, o None si no hay una sola que
    coincida. Primero igualdad exacta; si no, que todas las palabras dichas estén
    en el nombre de la familia (o al revés). Ante dos candidatos no se adivina."""
    buscado = _sin_prefijo(texto)
    if not buscado:
        return None
    exactas = [f for f in familias if normalizar(f.nombre) == buscado]
    if len(exactas) == 1:
        return exactas[0]
    palabras = set(buscado.split())
    parciales = [
        f
        for f in familias
        if palabras
        and (palabras <= set(normalizar(f.nombre).split()) or set(normalizar(f.nombre).split()) <= palabras)
    ]
    return parciales[0] if len(parciales) == 1 else None


def formatear_familia(familia: FamiliaResumen) -> str:
    total = sum(m.saldo for m in familia.miembros)
    lineas = [f"Familia {familia.nombre} ({len(familia.miembros)} socios):"]
    lineas += [f"• {m.nombre_completo}: {_monto(m.saldo)}" for m in familia.miembros]
    lineas.append(f"Saldo total de la familia: {_monto(total)}")
    return "\n".join(lineas)


def formatear_lista_familias(familias: list[FamiliaResumen]) -> str:
    if not familias:
        return "No hay familias registradas."
    lineas = [f"Familias ({len(familias)}):"]
    for f in familias:
        miembros = ", ".join(m.nombre_completo.split()[0] for m in f.miembros)
        lineas.append(f"• {f.nombre}: {miembros}")
    lineas.append("Pídeme «la familia X» para ver sus saldos.")
    return "\n".join(lineas)


def _monto(valor: int) -> str:
    return f"${valor:,.0f}".replace(",", ".")
