"""Candado único para PDFium.

PDFium no admite llamadas desde varios hilos a la vez, y FastAPI atiende los
endpoints síncronos en un pool de hilos: todo el que use `pypdfium2` tiene que
hacerlo dentro de `with candado:`.
"""

from __future__ import annotations

import threading

candado = threading.Lock()
