"""Eliminar un recibo debe dejar la base exactamente como estaba antes de crearlo."""

import uuid
from datetime import date
from typing import Any

import pytest
from coop_core.repositories.config_repo import ConfigRepository
from coop_core.repositories.creditos_repo import CreditosRepository
from coop_core.repositories.liquidaciones_repo import LiquidacionesRepository
from coop_core.repositories.socios_repo import SociosRepository
from coop_core.services.amortization import build_amortization_schedule
from coop_core.utils.fecha import get_hoy
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer test-secret"}


def _idem() -> dict[str, str]:
    return {**AUTH, "Idempotency-Key": str(uuid.uuid4())}


@pytest.fixture()
def pedro(db_conn) -> int:
    ConfigRepository(db_conn).set("saldo_en_caja", "5000000")
    ConfigRepository(db_conn).set("total_admin", "50000")
    ConfigRepository(db_conn).set("total_mora", "10000000")
    sid = SociosRepository(db_conn).save(
        "Pedro", "Gómez", "300", None, saldo=320000, whatsapp_e164="+573001234567"
    )
    ConfigRepository(db_conn).set("tesorero_socio_id", str(sid))
    db_conn.commit()
    return sid


@pytest.fixture()
def letra(db_conn, pedro) -> int:
    """Crédito con cuotas ya vencidas, para que los pagos traigan mora."""
    inicio = date(get_hoy().year - 1, 1, 1)
    letra_id = CreditosRepository(db_conn).create([pedro], 1200000, 0.02, 12, str(inicio))
    LiquidacionesRepository(db_conn).save_all(
        build_amortization_schedule(letra_id, 1200000, 0.02, 12, inicio)
    )
    db_conn.commit()
    return letra_id


def _foto(db_conn) -> dict[str, list[tuple[Any, ...]]]:
    consultas = {
        "socios": "SELECT id, saldo, activo FROM socios ORDER BY id",
        "config": (
            "SELECT key, value FROM config WHERE key IN "
            "('saldo_en_caja', 'total_admin', 'total_mora', 'total_salarios') ORDER BY key"
        ),
        "liquidaciones": (
            "SELECT nro_cuota, fecha_pago, interes_mora, mora_aplicada, saldo_capital "
            "FROM liquidaciones ORDER BY id"
        ),
        "auxiliar": "SELECT id, monto, saldo, recibo FROM auxiliar ORDER BY id",
        "recibos": "SELECT id FROM recibos ORDER BY id",
        "detalle": "SELECT id FROM detalle_recibo ORDER BY id",
        "archivos": "SELECT recibo_id FROM recibos_archivos ORDER BY recibo_id",
        "notificaciones": "SELECT id FROM notificaciones_whatsapp ORDER BY id",
    }
    foto = {}
    for nombre, sql in consultas.items():
        cursor = db_conn.cursor()
        cursor.execute(sql)
        foto[nombre] = [tuple(f) for f in cursor.fetchall()]
    return foto


def _crear(client: TestClient, ruta: str, body: dict[str, Any]) -> int:
    r = client.post(f"/operaciones/{ruta}", json=body, headers=_idem())
    assert r.status_code == 201, r.text
    return int(r.json()["recibo_id"])


def _aporte(client: TestClient, socio: int, monto: int = 80000) -> int:
    return _crear(
        client, "aportes", {"recibi_de_id": socio, "aportes": [{"socio_id": socio, "monto": monto}]}
    )


def _pago(client: TestClient, socio: int, letra: int, cuotas: int = 1, abono: int = 0) -> int:
    pago = {"socio_id": socio, "letra_id": letra, "n_cuotas": cuotas, "abono_capital": abono}
    return _crear(client, "pagos", {"recibi_de_id": socio, "pagos": [pago]})


def _vista(client: TestClient, recibo_id: int) -> dict[str, Any]:
    numero = client.get(f"/recibos/{recibo_id}/info", headers=AUTH).json()["numero"]
    r = client.get(f"/recibos/numero/{numero}/eliminacion", headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()


def _eliminar(client: TestClient, vista: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    return client.post(
        "/operaciones/eliminaciones-recibo",
        json={"numero": vista["numero"], "huella": vista["huella"]},
        headers=headers or _idem(),
    )


@pytest.mark.parametrize("tipo", ["aporte", "retiro", "devolucion", "salario", "pago", "combinado"])
def test_eliminar_deja_todo_como_estaba(client: TestClient, db_conn, pedro, tipo, request) -> None:
    letra = request.getfixturevalue("letra") if tipo in ("pago", "combinado") else 0
    _aporte(client, pedro, 10000)
    antes = _foto(db_conn)
    if tipo == "aporte":
        rid = _aporte(client, pedro)
    elif tipo == "retiro":
        rid = _crear(client, "retiros", {"socio_id": pedro, "monto": 50000})
    elif tipo == "devolucion":
        rid = _crear(client, "devoluciones-totales", {"socio_id": pedro})
    elif tipo == "salario":
        rid = _crear(client, "salario", {"mes": "Junio", "monto": 1500000})
    elif tipo == "pago":
        rid = _pago(client, pedro, letra, cuotas=2)
    else:
        rid = _crear(
            client,
            "combinados",
            {
                "recibi_de_id": pedro,
                "aportes": [{"socio_id": pedro, "monto": 30000}],
                "pagos": [{"socio_id": pedro, "letra_id": letra, "n_cuotas": 1, "abono_capital": 0}],
            },
        )
    assert _foto(db_conn) != antes

    vista = _vista(client, rid)
    assert vista["bloqueos"] == []
    r = _eliminar(client, vista)
    assert r.status_code == 200, r.text
    assert _foto(db_conn) == antes


def test_eliminar_uno_intermedio_corrige_el_saldo_corrido(client: TestClient, db_conn, pedro) -> None:
    primero = _aporte(client, pedro, 10000)
    _aporte(client, pedro, 20000)
    assert _eliminar(client, _vista(client, primero)).status_code == 200
    foto = _foto(db_conn)
    assert foto["auxiliar"][-1][2] == 5020000
    assert ("saldo_en_caja", "5020000") in foto["config"]


def test_vista_no_modifica_nada(client: TestClient, db_conn, pedro) -> None:
    rid = _aporte(client, pedro)
    antes = _foto(db_conn)
    assert "80.000" in _vista(client, rid)["lineas"][0]
    assert _foto(db_conn) == antes


def test_no_elimina_abono_a_capital(client: TestClient, db_conn, pedro, letra) -> None:
    rid = _pago(client, pedro, letra, cuotas=0, abono=1200000)
    antes = _foto(db_conn)
    vista = _vista(client, rid)
    assert any("abono a capital" in b for b in vista["bloqueos"])
    assert _eliminar(client, vista).status_code == 422
    assert _foto(db_conn) == antes


def test_no_elimina_cuota_con_abono_o_cuota_posterior(client: TestClient, pedro, letra) -> None:
    primero = _pago(client, pedro, letra)
    ultimo = _pago(client, pedro, letra)
    assert any("cuota #2" in b for b in _vista(client, primero)["bloqueos"])
    assert _vista(client, ultimo)["bloqueos"] == []


def test_no_elimina_cuota_con_abono_a_futuro_posterior(client: TestClient, db_conn, pedro) -> None:
    hoy = get_hoy()
    nueva = CreditosRepository(db_conn).create([pedro], 1200000, 0.02, 12, str(hoy))
    LiquidacionesRepository(db_conn).save_all(build_amortization_schedule(nueva, 1200000, 0.02, 12, hoy))
    db_conn.commit()
    rid = _pago(client, pedro, nueva)
    _pago(client, pedro, nueva, cuotas=0, abono=200000)
    assert any("abono a capital después" in b for b in _vista(client, rid)["bloqueos"])


def test_no_elimina_si_el_socio_quedaria_en_negativo(client: TestClient, pedro) -> None:
    rid = _aporte(client, pedro)
    _crear(client, "retiros", {"socio_id": pedro, "monto": 400000})
    vista = _vista(client, rid)
    assert any("saldo negativo" in b for b in vista["bloqueos"])
    assert _eliminar(client, vista).status_code == 422


def test_huella_evita_borrar_otro_recibo_con_el_mismo_numero(client: TestClient, db_conn, pedro) -> None:
    vista = _vista(client, _aporte(client, pedro, 10000))
    assert _eliminar(client, vista).status_code == 200
    nuevo = _aporte(client, pedro, 99000)
    assert _vista(client, nuevo)["numero"] == vista["numero"]
    antes = _foto(db_conn)
    assert _eliminar(client, vista).status_code == 422
    assert _foto(db_conn) == antes


def test_repetir_la_misma_peticion_no_borra_dos_veces(client: TestClient, db_conn, pedro) -> None:
    vista = _vista(client, _aporte(client, pedro))
    headers = _idem()
    primera = _eliminar(client, vista, headers)
    antes = _foto(db_conn)
    segunda = _eliminar(client, vista, headers)
    assert (segunda.status_code, segunda.json()) == (200, primera.json())
    assert _foto(db_conn) == antes


def test_solo_recibos_del_anio_contable(client: TestClient, db_conn, pedro) -> None:
    viejo = _aporte(client, pedro)
    cursor = db_conn.cursor()
    cursor.execute("UPDATE auxiliar SET fecha = '2020-01-01' WHERE recibo = %s", (viejo,))
    cursor.execute("UPDATE recibos SET fecha = '2020-01-01' WHERE id = %s", (viejo,))
    db_conn.commit()
    r = client.get(f"/recibos/numero/{viejo}/eliminacion", headers=AUTH)
    assert r.status_code == 404
    assert r.json()["error"]["codigo"] == "RECIBO_NO_ENCONTRADO"


def test_avisa_si_el_socio_ya_recibio_el_recibo(client: TestClient, db_conn, pedro) -> None:
    rid = _aporte(client, pedro)
    db_conn.cursor().execute("UPDATE notificaciones_whatsapp SET estado = 'enviada'")
    db_conn.commit()
    assert _vista(client, rid)["avisados"] == ["Pedro Gómez"]


def test_requiere_auth_e_idempotencia(client: TestClient) -> None:
    body = {"numero": 1, "huella": "x"}
    assert client.get("/recibos/numero/1/eliminacion").status_code == 401
    assert client.post("/operaciones/eliminaciones-recibo", json=body).status_code == 401
    assert client.post("/operaciones/eliminaciones-recibo", json=body, headers=AUTH).status_code == 400
    assert client.post("/operaciones/eliminaciones-recibo", json=body, headers=_idem()).status_code == 404
