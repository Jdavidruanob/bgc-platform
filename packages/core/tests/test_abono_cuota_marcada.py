"""Abono a capital con una cuota vencida que sigue sin pagar porque el operador
la marcó a mano (`mora_exenta`). Caso real: letra 442, octubre de 2026."""

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from coop_core.services.amortization import build_amortization_schedule
from coop_core.services.pago_service import PagoService
from coop_core.utils import fecha as fecha_mod


@pytest.fixture(autouse=True)
def _hoy() -> Iterator[None]:
    fecha_mod.set_fecha_simulada(date(2026, 3, 20))
    yield
    fecha_mod.reset_fecha_normal()


def _credito(repos: dict[str, Any], marcada: bool) -> tuple[int, dict[str, Any]]:
    """1.000.000 al 1 % a 10 cuotas: la 1 pagada, la 2 vencida, el resto futuras."""
    sid = repos["socios"].save("Ana", "Perez", None, None, 0)
    letra = repos["creditos"].create([sid], 1_000_000, 0.01, 10, "2026-01-05")
    repos["liquidaciones"].save_all(build_amortization_schedule(letra, 1_000_000, 0.01, 10, date(2026, 1, 5)))
    cursor = repos["conn"].cursor()
    cursor.execute(
        "UPDATE liquidaciones SET fecha_pago = '2026-02-05' WHERE credito_letra = ? AND nro_cuota = 1",
        (letra,),
    )
    cursor.execute(
        "UPDATE liquidaciones SET mora_exenta = ? WHERE credito_letra = ? AND nro_cuota = 2",
        (int(marcada), letra),
    )
    repos["conn"].commit()
    return letra, {"id": sid, "nombres": "Ana", "apellidos": "Perez"}


def _pagar(repos: dict[str, Any], letra: int, socio: dict[str, Any], **pago: Any) -> dict[str, Any]:
    servicio = PagoService(repos["conn"], repos["liquidaciones"], repos["auxiliar"], repos["config"])
    return servicio.register(socio["id"], [{"socio_data": socio, "letra_id": letra, **pago}])


def _plan(repos: dict[str, Any], letra: int) -> list[tuple[int, ...]]:
    campos = ("nro_cuota", "valor_cuota", "interes_mes", "cuota_mensual", "saldo_capital")
    return [tuple(int(c[k]) for k in campos) for c in repos["liquidaciones"].find_pending(letra)]


PLAN_CORRECTO = [
    (3, 100_000, 5_000, 105_000, 400_000),
    (4, 100_000, 4_000, 104_000, 300_000),
    (5, 100_000, 3_000, 103_000, 200_000),
    (6, 100_000, 2_000, 102_000, 100_000),
    (7, 100_000, 1_000, 101_000, 0),
]


def test_pagar_despues_la_cuota_marcada_deja_el_mismo_plan(repos: dict[str, Any]) -> None:
    letra, socio = _credito(repos, marcada=True)
    _pagar(repos, letra, socio, abono_capital=300_000)
    # La marcada sigue pendiente con su interés, y la deuda ya descuenta el abono.
    assert _plan(repos, letra) == [(2, 100_000, 9_000, 109_000, 500_000), *PLAN_CORRECTO]
    assert repos["liquidaciones"].get_current_debt(letra) == 600_000

    recibo = _pagar(repos, letra, socio, n_cuotas=1)
    assert recibo["pagos"][0]["saldo_capital_despues_pago"] == 500_000
    assert _plan(repos, letra) == PLAN_CORRECTO


def test_sin_marca_el_abono_cobra_primero_la_vencida(repos: dict[str, Any]) -> None:
    letra, socio = _credito(repos, marcada=False)
    recibo = _pagar(repos, letra, socio, abono_capital=300_000)
    assert _plan(repos, letra) == PLAN_CORRECTO
    pago = recibo["pagos"][0]
    # Neto: los 300.000 van completos a la deuda; la cuota (con su mora) va aparte.
    assert pago["valor_capital_consolidado"] == 100_000 + 300_000
    assert (pago["interes_consolidado"], pago["mora_consolidada"]) == (9_000, 2_000)


def test_monto_total_paga_primero_la_vencida_y_abona_el_resto(repos: dict[str, Any]) -> None:
    letra, socio = _credito(repos, marcada=False)
    recibo = _pagar(repos, letra, socio, abono_capital=411_000, abono_es_total=True)
    assert _plan(repos, letra) == PLAN_CORRECTO
    pago = recibo["pagos"][0]
    entregado = pago["valor_capital_consolidado"] + pago["interes_consolidado"] + pago["mora_consolidada"]
    assert entregado == 411_000


def test_monto_total_justo_solo_paga_la_vencida(repos: dict[str, Any]) -> None:
    letra, socio = _credito(repos, marcada=False)
    antes = _plan(repos, letra)
    _pagar(repos, letra, socio, abono_capital=111_000, abono_es_total=True)
    assert _plan(repos, letra) == antes[1:]


def test_antes_de_los_diez_dias_todo_el_abono_baja_la_deuda(repos: dict[str, Any]) -> None:
    letra, socio = _credito(repos, marcada=False)
    fecha_mod.set_fecha_simulada(date(2026, 3, 14))  # 9 días después de la fecha de la cuota 2
    recibo = _pagar(repos, letra, socio, abono_capital=300_000)
    assert recibo["pagos"][0]["valor_capital_consolidado"] == 300_000
    # La cuota 2 sigue pendiente, en su misma fecha, con el interés de lo que queda.
    assert _plan(repos, letra)[0] == (2, 100_000, 6_000, 106_000, 500_000)
    assert str(repos["liquidaciones"].find_pending(letra)[0]["fecha_vencimiento"])[:10] == "2026-03-05"


def test_la_marca_de_una_cuota_no_vencida_sobrevive_al_abono(repos: dict[str, Any]) -> None:
    letra, socio = _credito(repos, marcada=True)
    fecha_mod.set_fecha_simulada(date(2026, 3, 14))
    _pagar(repos, letra, socio, abono_capital=300_000)
    marcas = [int(c["mora_exenta"]) for c in repos["liquidaciones"].find_pending(letra)]
    assert marcas == [1, 0, 0, 0, 0, 0]


def test_no_cobra_dos_veces_una_vencida_en_el_mismo_recibo(repos: dict[str, Any]) -> None:
    letra, socio = _credito(repos, marcada=False)
    servicio = PagoService(repos["conn"], repos["liquidaciones"], repos["auxiliar"], repos["config"])
    base = {"socio_data": socio, "letra_id": letra}
    with pytest.raises(ValueError, match="dos veces"):
        servicio.register(socio["id"], [{**base, "n_cuotas": 1}, {**base, "abono_capital": 300_000}])


@pytest.mark.parametrize(("abono", "queda"), [(850_000, 50_000), (800_000, 100_000)])
def test_un_abono_que_deja_solo_la_marcada_no_cobra_de_mas(
    repos: dict[str, Any], abono: int, queda: int
) -> None:
    letra, socio = _credito(repos, marcada=True)
    _pagar(repos, letra, socio, abono_capital=abono)
    assert _plan(repos, letra) == [(2, queda, 9_000, queda + 9_000, 0)]


def test_un_abono_por_toda_la_deuda_salda_el_credito(repos: dict[str, Any]) -> None:
    letra, socio = _credito(repos, marcada=True)
    _pagar(repos, letra, socio, abono_capital=900_000)
    assert _plan(repos, letra) == []


def _letra_422(repos: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Caso real: 8.000.000 a 24 cuotas, 9 pagadas y 11 vencidas al 31 de diciembre."""
    fecha_mod.set_fecha_simulada(date(2026, 12, 31))
    sid = repos["socios"].save("Ana", "Perez", None, None, 0)
    letra = repos["creditos"].create([sid], 8_000_000, 0.01, 24, "2025-04-01")
    plan = [
        (
            letra,
            n,
            f"{2025 + (n + 3) // 12}-{(n + 3) % 12 + 1:02d}-01",
            capital,
            interes,
            capital + interes,
            saldo,
        )
        for n in range(1, 25)
        for capital in [335_000 if n < 24 else 295_000]
        for interes in [(8_000_000 - 335_000 * (n - 1)) // 100]
        for saldo in [8_000_000 - 335_000 * n if n < 24 else 0]
    ]
    repos["liquidaciones"].save_all(plan)
    repos["conn"].cursor().execute(
        "UPDATE liquidaciones SET fecha_pago = '2026-07-12' WHERE credito_letra = ? AND nro_cuota <= 9",
        (letra,),
    )
    repos["conn"].commit()
    return letra, {"id": sid, "nombres": "Ana", "apellidos": "Perez"}


def test_entrega_que_no_cubre_todas_las_vencidas(repos: dict[str, Any]) -> None:
    letra, socio = _letra_422(repos)
    antes = _plan(repos, letra)
    recibo = _pagar(repos, letra, socio, abono_capital=1_500_000, abono_es_total=True)
    pago = recibo["pagos"][0]
    entregado = pago["valor_capital_consolidado"] + pago["interes_consolidado"] + pago["mora_consolidada"]
    assert entregado == 1_500_000
    assert pago["cuotas_pagadas"] == [10, 11, 12]
    assert pago["mora_consolidada"] == 73_700 + 67_000 + 60_300
    assert pago["valor_capital_consolidado"] == 3 * 335_000 + 154_500
    # Las otras 8 vencidas siguen iguales; el abono acorta el final del plan.
    despues = _plan(repos, letra)
    assert [c[:4] for c in despues[:8]] == [c[:4] for c in antes[3:11]]
    assert sum(c[1] for c in despues) == 4_985_000 - 3 * 335_000 - 154_500
    assert despues[-1][-1] == 0


def test_el_abono_nunca_se_come_una_vencida_sin_pagar(repos: dict[str, Any]) -> None:
    letra, socio = _letra_422(repos)
    fecha_mod.set_fecha_simulada(date(2027, 5, 20))
    repos["conn"].cursor().execute(
        "UPDATE liquidaciones SET fecha_pago = '2027-02-01' WHERE credito_letra = ? AND nro_cuota < 23",
        (letra,),
    )
    repos["conn"].commit()
    antes = _plan(repos, letra)
    # Paga la 23 (361.400) y sobran 300.000: no alcanza para la 24 (309.750),
    # aunque sí taparía su capital (295.000) y se perderían su interés y su mora.
    recibo = _pagar(repos, letra, socio, abono_capital=661_400, abono_es_total=True)
    assert recibo["pagos"][0]["valor_capital_consolidado"] == 335_000
    assert _plan(repos, letra) == antes[1:]
