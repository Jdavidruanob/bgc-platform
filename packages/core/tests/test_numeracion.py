from datetime import date
from typing import Any

from coop_core.utils import fecha as fecha_mod
from coop_core.utils.numeracion import base_recibos, fecha_de_recibo, numero_de_recibo


def _recibo(repos: dict[str, Any], socio_id: int, fecha: str) -> int:
    cur = repos["conn"].cursor()
    cur.execute("INSERT INTO recibos (socio_id, fecha) VALUES (%s, %s)", (socio_id, fecha))
    cur.execute("SELECT MAX(id) FROM recibos")
    return int(cur.fetchone()[0])


def test_hasta_2026_el_numero_es_el_id(repos: dict[str, Any]) -> None:
    sid = repos["socios"].save("A", "B", None, None)
    rid = _recibo(repos, sid, "2026-12-26 10:00:00")
    assert base_recibos(repos["conn"], date(2026, 12, 26)) == 0
    assert numero_de_recibo(repos["conn"], rid, date(2026, 12, 26)) == rid


def test_desde_2027_el_numero_arranca_en_1_cada_anio(repos: dict[str, Any]) -> None:
    sid = repos["socios"].save("A", "B", None, None)
    _recibo(repos, sid, "2026-11-30 10:00:00")
    ultimo_2026 = _recibo(repos, sid, "2026-11-30 23:00:00")
    primero = _recibo(repos, sid, "2026-12-03 09:00:00")
    otro = _recibo(repos, sid, "2026-12-26 22:00:00")
    hoy = date(2026, 12, 27)  # diciembre ya es año fiscal 2027
    assert base_recibos(repos["conn"], hoy) == ultimo_2026
    assert numero_de_recibo(repos["conn"], primero, hoy) == 1
    assert numero_de_recibo(repos["conn"], otro, hoy) == 2
    # un recibo del año anterior conserva su id
    assert numero_de_recibo(repos["conn"], ultimo_2026, hoy) == ultimo_2026


def test_fecha_de_recibo(repos: dict[str, Any]) -> None:
    sid = repos["socios"].save("A", "B", None, None)
    rid = _recibo(repos, sid, "2026-12-26 22:00:00")
    assert fecha_de_recibo(repos["conn"], rid) == "2026-12-26"
    assert fecha_de_recibo(repos["conn"], 9999) is None


def test_vencida_cuenta_diez_dias_desde_la_referencia() -> None:
    assert not fecha_mod.esta_vencida("2024-01-01", date(2024, 1, 10))
    assert fecha_mod.esta_vencida("2024-01-01", date(2024, 1, 11))
    assert fecha_mod.fecha_limite_vencida(date(2024, 1, 11)) == "2024-01-01"
