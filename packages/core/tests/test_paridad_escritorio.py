"""El API debe cobrar igual que BGC-software: mora exenta, "sin mora", plazo de
cuota vencida y un solo movimiento de caja por abono a capital."""

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from coop_core.services.credito_service import CreditoService
from coop_core.services.pago_service import PagoService
from coop_core.utils import fecha as fecha_mod


@pytest.fixture(autouse=True)
def _fecha_limpia() -> Iterator[None]:
    yield
    fecha_mod.reset_fecha_normal()


def _pago(repos: dict[str, Any]) -> PagoService:
    return PagoService(repos["conn"], repos["liquidaciones"], repos["auxiliar"], repos["config"])


def _credito(repos: dict[str, Any]) -> tuple[int, int, dict[str, Any]]:
    """Crédito de 600.000 a 6 cuotas, iniciado el 2024-01-01 (cuota 1 vence 2024-02-01)."""
    sid = repos["socios"].save("Ana", "Perez", None, None)
    repos["config"].set("saldo_en_caja", "5000000")
    repos["conn"].commit()
    sd = {"id": sid, "nombres": "Ana", "apellidos": "Perez"}
    res = CreditoService(
        repos["conn"], repos["creditos"], repos["liquidaciones"], repos["auxiliar"], repos["config"]
    ).create(
        socio_ids=[sid],
        capital=600_000,
        interes_tasa=0.02,
        n_cuotas=6,
        socios_data=[sd],
        fecha_inicio=date(2024, 1, 1),
    )
    return sid, int(res["letra_id"]), sd


def test_pago_de_cuota_atrasada_cobra_mora(repos: dict[str, Any]) -> None:
    fecha_mod.set_fecha_simulada(date(2024, 4, 1))
    sid, letra, sd = _credito(repos)
    r = _pago(repos).register(sid, [{"socio_data": sd, "letra_id": letra, "n_cuotas": 1}])
    assert r["pagos"][0]["mora_consolidada"] > 0


def test_sin_mora_no_cobra_mora(repos: dict[str, Any]) -> None:
    fecha_mod.set_fecha_simulada(date(2024, 4, 1))
    sid, letra, sd = _credito(repos)
    r = _pago(repos).register(
        sid, [{"socio_data": sd, "letra_id": letra, "n_cuotas": 1, "cobrar_mora": False}]
    )
    assert r["pagos"][0]["mora_consolidada"] == 0
    assert repos["config"].get_int("total_mora") == 0


def test_cuota_marcada_mora_exenta_no_cobra_mora(repos: dict[str, Any]) -> None:
    fecha_mod.set_fecha_simulada(date(2024, 4, 1))
    sid, letra, sd = _credito(repos)
    repos["conn"].cursor().execute(
        "UPDATE liquidaciones SET mora_exenta = 1 WHERE credito_letra = %s AND nro_cuota = 1", (letra,)
    )
    r = _pago(repos).register(sid, [{"socio_data": sd, "letra_id": letra, "n_cuotas": 1}])
    assert r["pagos"][0]["mora_consolidada"] == 0


def test_abono_ignora_cuota_marcada_mora_exenta(repos: dict[str, Any]) -> None:
    """Con la cuota 1 exenta no es vencida: el abono no está obligado a cubrirla."""
    fecha_mod.set_fecha_simulada(date(2024, 2, 15))
    sid, letra, sd = _credito(repos)
    repos["conn"].cursor().execute(
        "UPDATE liquidaciones SET mora_exenta = 1 WHERE credito_letra = %s AND nro_cuota = 1", (letra,)
    )
    r = _pago(repos).register(sid, [{"socio_data": sd, "letra_id": letra, "abono_capital": 50_000}])
    assert r["pagos"][0]["valor_capital_consolidado"] == 50_000


def test_vencida_diez_dias_despues_de_su_propia_fecha(repos: dict[str, Any]) -> None:
    """La cuota 1 es del 2024-02-01: el 10 todavía no es vencida, el 11 sí."""
    sid, letra, sd = _credito(repos)
    fecha_mod.set_fecha_simulada(date(2024, 2, 10))
    r = _pago(repos).register(sid, [{"socio_data": sd, "letra_id": letra, "abono_capital": 50_000}])
    assert "cuotas_pagadas" not in r["pagos"][0]
    assert r["pagos"][0]["valor_capital_consolidado"] == 50_000

    sid2, letra2, sd2 = _credito(repos)
    fecha_mod.set_fecha_simulada(date(2024, 2, 11))
    r2 = _pago(repos).register(sid2, [{"socio_data": sd2, "letra_id": letra2, "abono_capital": 50_000}])
    assert r2["pagos"][0]["cuotas_pagadas"] == [1]


def test_abono_deja_un_solo_movimiento_de_caja(repos: dict[str, Any]) -> None:
    fecha_mod.set_fecha_simulada(date(2024, 2, 11))
    sid, letra, sd = _credito(repos)
    cuota1 = repos["liquidaciones"].find_pending(letra)[0]
    abono = 10_000
    r = _pago(repos).register(sid, [{"socio_data": sd, "letra_id": letra, "abono_capital": abono}])

    cur = repos["conn"].cursor()
    cur.execute("SELECT tipo, monto FROM auxiliar WHERE recibo = %s", (r["recibo_id"],))
    filas = cur.fetchall()
    assert len(filas) == 1
    assert filas[0][0] == "Abono Capital"
    # abono neto + capital e interés de la vencida (la mora no va a caja)
    assert int(filas[0][1]) == abono + int(cuota1["valor_cuota"]) + int(cuota1["interes_mes"])
