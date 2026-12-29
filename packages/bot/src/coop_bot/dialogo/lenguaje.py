"""Lectura tolerante de respuestas cortas del operador (sí / no / saludo / gracias).

Álvaro habla como habla la gente, y las notas de voz llegan transcritas con
puntuación y muletillas: «Sí señor.», «Hágale pues», «No, mejor no». Aquí se
decide sin LLM, de forma conservadora: en una operación de plata, ante la duda
no se confirma (se vuelve a preguntar).
"""

from __future__ import annotations

import re
import unicodedata


def normalizar(texto: str) -> str:
    """Minúsculas, sin tildes ni puntuación, espacios simples."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9ñ ]", " ", sin_tildes.replace("ñ", "n"))).strip()


def _palabras(texto: str) -> list[str]:
    return normalizar(texto).split()


_AFIRMATIVAS = {
    "si", "sii", "siii", "s", "sip", "sep", "claro", "dale", "daleee", "listo", "ok", "okay", "okey",
    "correcto", "confirmo", "confirmado", "confirma", "confirmalo", "adelante", "perfecto", "exacto",
    "vale", "procede", "proceda", "registralo", "registrelo", "guardalo", "hazlo", "hagale", "hagalo",
    "afirmativo", "eso", "asi", "bueno", "bien", "genial", "dalee", "seguro", "obvio", "ya",
}  # fmt: skip
# Dos palabras que juntas afirman («de una», «por favor»).
_FRASES_AFIRMATIVAS = ("de una", "esta bien", "esta correcto", "asi es", "esta perfecto", "todo bien")
_RELLENO = {
    "senor", "senora", "don", "por", "favor", "pues", "bot", "gracias", "mijo", "mijito", "hermano",
    "claro", "que", "si", "lo", "la", "le", "esta", "bien", "eso", "es", "asi", "muy", "ahora", "ya",
    "de", "una", "para", "todo", "y", "el", "los", "las", "un", "se", "me", "del", "confirmo",
}  # fmt: skip
_NEGATIVAS = {
    "no", "nop", "nel", "cancela", "cancelar", "cancelalo", "cancele", "olvidalo", "olvida", "espera",
    "esperate", "pare", "detente", "detenga", "nada", "jamas", "nunca", "incorrecto", "equivocado",
    "mal", "error", "corrige", "corrijo", "cambia", "cambialo", "falta", "sobra",
}  # fmt: skip

_MAX_PALABRAS_RESPUESTA = 8


def es_negacion(texto: str) -> bool:
    palabras = _palabras(texto)
    if not palabras or len(palabras) > _MAX_PALABRAS_RESPUESTA + 4:
        return False
    # «no» como primera palabra casi siempre es un no rotundo («no, son 80 mil»);
    # una negación suelta más adelante también cuenta.
    return palabras[0] in _NEGATIVAS or any(p in _NEGATIVAS for p in palabras)


def es_afirmacion(texto: str, extra: frozenset[str] = frozenset()) -> bool:
    """True solo si es claramente un sí: sin negaciones, corto y sin datos nuevos
    (un número o un nombre distinto es una corrección, no una confirmación).

    `extra`: palabras que también afirman en el contexto de la pregunta (p. ej.
    «bórralo» cuando se preguntó si se elimina un recibo)."""
    palabras = _palabras(texto)
    if not palabras or len(palabras) > _MAX_PALABRAS_RESPUESTA:
        return False
    if any(p in _NEGATIVAS for p in palabras):
        return False
    if any(any(c.isdigit() for c in p) for p in palabras):
        return False
    normal = " ".join(palabras)
    hay_afirmacion = any(p in _AFIRMATIVAS or p in extra for p in palabras) or any(
        f in normal for f in _FRASES_AFIRMATIVAS
    )
    if not hay_afirmacion:
        return False
    # Todo lo demás debe ser relleno cortés: «sí, cámbiale el nombre» no es un sí.
    resto = [p for p in palabras if p not in _AFIRMATIVAS and p not in _RELLENO and p not in extra]
    return not resto


_SALUDOS = {
    "hola", "ola", "holaa", "buenas", "buenos", "dias", "tardes", "noches", "hey", "ey", "alo", "saludos",
    "que", "mas", "tal", "como", "estas", "esta", "va", "bot", "asistente", "buen", "dia", "cordial",
}  # fmt: skip
_GRACIAS = {
    "gracias", "muchas", "mil", "listo", "vale", "ok", "okay", "perfecto", "excelente", "genial", "bot",
    "te", "lo", "agradezco", "muy", "amable", "chao", "chau", "adios", "hasta", "luego", "pronto", "bye",
    "bendiciones", "dios", "pague", "le", "pagan", "bien", "super", "buenisimo", "chevere", "eso",
    "era", "todo", "por", "ahora", "asi", "hermano", "mijo", "senor", "senora", "don",
}  # fmt: skip


_INICIO_SALUDO = {"hola", "ola", "holaa", "buenas", "buenos", "hey", "ey", "alo", "saludos", "buen", "que"}


def es_saludo(texto: str) -> bool:
    palabras = _palabras(texto)
    if not palabras or len(palabras) > 6:
        return False
    return palabras[0] in _INICIO_SALUDO and all(p in _SALUDOS for p in palabras)


def es_agradecimiento(texto: str) -> bool:
    palabras = _palabras(texto)
    if not palabras or len(palabras) > 8:
        return False
    return any(p in {"gracias", "agradezco", "chao", "chau", "adios", "bye"} for p in palabras) and all(
        p in _GRACIAS for p in palabras
    )
