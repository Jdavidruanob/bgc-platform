from datetime import date
from typing import Any

import pytest
from coop_core.config.papeleria import count_cobrables
from coop_core.services.aporte_service import AporteService
from coop_core.services.pago_service import PagoService
from coop_core.services.retiro_service import RetiroService
from coop_core.services.reversion_service import ReversionService
from coop_core.utils.fecha import get_hoy
from coop_core.utils.numeracion import id_de_recibo, numero_de_recibo


@pytest.fixture()
def pedro(repos: dict[str, Any]) -> dict[str, Any]:
    repos["config"].set("saldo_en_caja", "1000000")
    sid = repos["socios"].save("Pedro", "Gómez", "300", None, saldo=200000)
    repos["conn"].commit()
    return repos["socios"].find_by_id(sid)


def _aporte(repos: dict[str, Any], socio: dict[str, Any], monto: int = 50000) -> int:
    svc = AporteService(repos["conn"], repos["config"], repos["auxiliar"])
    r = svc.register(socio["id"], [{"socio_data": socio, "monto": monto}], count_cobrables([socio["id"]]))
    return int(r["recibo_id"])


def _svc(repos: dict[str, Any]) -> ReversionService:
    return ReversionService(repos["conn"], repos["config"])


def _estado(repos: dict[str, Any], socio: dict[str, Any]) -> tuple[int, int, int]:
    cfg = repos["config"]
    saldo = int(repos["socios"].find_by_id(socio["id"])["saldo"])
    return saldo, cfg.get_int("saldo_en_caja"), cfg.get_int("total_admin")


def test_aporte_y_retiro_vuelven_al_estado_inicial(repos: dict[str, Any], pedro: dict[str, Any]) -> None:
    antes = _estado(repos, pedro)
    svc = _svc(repos)
    retiro = RetiroService(repos["conn"], repos["config"], repos["auxiliar"]).register(pedro, 30000)
    for rid in (int(retiro["recibo_id"]), _aporte(repos, pedro)):
        info = svc.analizar(rid)
        assert info is not None and info["bloqueos"] == []
        svc.eliminar(rid, info["huella"])
    assert _estado(repos, pedro) == antes


def test_pago_de_cuota_vuelve_a_quedar_pendiente(repos: dict[str, Any], pedro: dict[str, Any]) -> None:
    from coop_core.services.amortization import build_amortization_schedule

    inicio = date(get_hoy().year - 1, 1, 1)
    letra = repos["creditos"].create([pedro["id"]], 600000, 0.01, 6, str(inicio))
    repos["liquidaciones"].save_all(build_amortization_schedule(letra, 600000, 0.01, 6, inicio))
    antes = _estado(repos, pedro)
    pagos = PagoService(repos["conn"], repos["liquidaciones"], repos["auxiliar"], repos["config"])

    def pagar(cuotas: int, abono: int) -> int:
        pago = {"socio_data": pedro, "letra_id": letra, "n_cuotas": cuotas, "abono_capital": abono}
        return int(pagos.register(pedro["id"], [{**pago, "cobrar_mora": True}])["recibo_id"])

    svc = _svc(repos)
    cuota = pagar(1, 0)
    info = svc.analizar(cuota)
    assert info is not None and "de mora" in info["lineas"][0]
    svc.eliminar(cuota, info["huella"])
    assert _estado(repos, pedro) == antes
    assert repos["config"].get_int("total_mora") == 0

    # Un abono que solo cubre cuotas vencidas no deja línea con cuota 0, pero es abono.
    abono = svc.analizar(pagar(0, 100000 * 6))
    assert abono is not None and any("abono a capital" in b for b in abono["bloqueos"])
    with pytest.raises(ValueError, match="abono a capital"):
        svc.eliminar(abono["recibo_id"], abono["huella"])


def test_bloqueos_y_huella(repos: dict[str, Any], pedro: dict[str, Any]) -> None:
    svc = _svc(repos)
    assert svc.analizar(999) is None
    rid = _aporte(repos, pedro)
    with pytest.raises(ValueError, match="cambió"):
        svc.eliminar(rid, "otra")

    repos["config"].set("saldo_en_caja", "0")
    repos["conn"].cursor().execute("UPDATE socios SET saldo = 0")
    bloqueos = " ".join(svc.analizar(rid)["bloqueos"])  # type: ignore[index]  # el recibo existe
    assert "saldo negativo" in bloqueos and "caja quedaría" in bloqueos

    vacio = repos["recibos"].create(pedro["id"])
    assert svc.analizar(vacio)["bloqueos"]  # type: ignore[index]  # el recibo existe
    repos["conn"].cursor().execute("UPDATE detalle_recibo SET tipo_operacion = 'raro'")
    assert "raro" in " ".join(svc.analizar(rid)["bloqueos"])  # type: ignore[index]  # el recibo existe


def test_id_de_recibo_es_el_inverso_y_solo_del_anio(repos: dict[str, Any], pedro: dict[str, Any]) -> None:
    conn, hoy = repos["conn"], date(2027, 1, 15)
    viejo, nuevo = _aporte(repos, pedro), _aporte(repos, pedro)
    conn.cursor().execute("UPDATE auxiliar SET fecha = '2026-11-20' WHERE recibo = %s", (viejo,))
    conn.cursor().execute("UPDATE auxiliar SET fecha = '2026-12-05' WHERE recibo = %s", (nuevo,))
    assert numero_de_recibo(conn, nuevo, hoy) == 1
    assert id_de_recibo(conn, 1, hoy) == nuevo
    assert id_de_recibo(conn, 2, hoy) is None
    assert id_de_recibo(conn, 0, hoy) is None
    # En 2026 el número era el id, pero ese año ya cerró.
    conn.cursor().execute("DELETE FROM auxiliar WHERE recibo = %s", (nuevo,))
    conn.cursor().execute("UPDATE recibos SET fecha = '2025-01-01'")
    conn.cursor().execute("UPDATE auxiliar SET fecha = '2025-01-01'")
    assert id_de_recibo(conn, viejo, date(2026, 6, 1)) is None
