"""Tests de integración de coop-api con SQLite en memoria."""

import json
import uuid
from datetime import date
from typing import Any

import pytest
from coop_core.utils import fecha
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer test-secret"}


def _idem() -> dict:
    return {**AUTH, "Idempotency-Key": str(uuid.uuid4())}


# ── Fixtures de datos ─────────────────────────────────────────────────────────


@pytest.fixture()
def socio_maria(db_conn) -> int:
    from coop_core.repositories.socios_repo import SociosRepository

    repo = SociosRepository(db_conn)
    sid = repo.save("María", "López Herrera", "3112223344", None, saldo=250000, whatsapp_e164="+573112223344")
    db_conn.commit()
    return sid


# ── Health ────────────────────────────────────────────────────────────────────


def test_health(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_endpoints_requieren_auth(client: TestClient, socio_pedro):
    r = client.get(f"/socios/{socio_pedro}")
    assert r.status_code == 401


# ── Socios ────────────────────────────────────────────────────────────────────


def test_buscar_socios(client: TestClient, socio_pedro, db_conn):
    from coop_core.repositories.socios_repo import SociosRepository

    repo = SociosRepository(db_conn)
    repo.save("Pedro Luis", "Gómez Castro", None, None, saldo=0)
    db_conn.commit()

    r = client.get("/socios?q=pedro", headers=AUTH)
    assert r.status_code == 200
    socios = r.json()["socios"]
    assert len(socios) >= 2
    nombres = [s["nombres"] for s in socios]
    assert "Pedro Antonio" in nombres
    assert "Pedro Luis" in nombres


def test_buscar_socios_sin_q(client: TestClient):
    r = client.get("/socios?q=", headers=AUTH)
    assert r.status_code == 400


def test_get_socio_existente(client: TestClient, socio_pedro):
    r = client.get(f"/socios/{socio_pedro}", headers=AUTH)
    assert r.status_code == 200
    data = r.json()
    assert data["id"] == socio_pedro
    assert data["saldo"] == 320000


def test_get_socio_inexistente(client: TestClient):
    r = client.get("/socios/9999", headers=AUTH)
    assert r.status_code == 404
    assert r.json()["error"]["codigo"] == "SOCIO_NO_ENCONTRADO"


def test_get_creditos_socio(client: TestClient, credito_pedro, socio_pedro):
    r = client.get(f"/socios/{socio_pedro}/creditos", headers=AUTH)
    assert r.status_code == 200
    creditos = r.json()["creditos"]
    assert len(creditos) == 1
    assert creditos[0]["letra_id"] == credito_pedro


def test_creditos_socio_excluye_credito_saldado(client: TestClient, credito_pedro, socio_pedro):
    """Al pagar todas las cuotas, el crédito queda saldado y ya no aparece como
    activo del socio, para que no estorbe al operar (no más 'esa letra ya está
    pagada')."""
    r = client.post(
        "/operaciones/pagos",
        json={
            "recibi_de_id": socio_pedro,
            "pagos": [
                {"socio_id": socio_pedro, "letra_id": credito_pedro, "n_cuotas": 12, "abono_capital": 0}
            ],
        },
        headers=_idem(),
    )
    assert r.status_code == 201

    r2 = client.get(f"/socios/{socio_pedro}/creditos", headers=AUTH)
    assert r2.status_code == 200
    assert r2.json()["creditos"] == []


# ── POST /operaciones/devoluciones-totales ────────────────────────────────────


def _set_caja(db_conn, monto: int) -> None:
    from coop_core.repositories.config_repo import ConfigRepository

    ConfigRepository(db_conn).set("saldo_en_caja", str(monto))
    db_conn.commit()


def test_devolucion_total_exitosa(client: TestClient, db_conn, socio_pedro):
    _set_caja(db_conn, 500000)
    r = client.post("/operaciones/devoluciones-totales", json={"socio_id": socio_pedro}, headers=_idem())
    assert r.status_code == 201
    data = r.json()
    assert data["monto_devuelto"] == 320000
    assert data["saldo_caja_nuevo"] == 180000
    # El socio queda retirado: ya no aparece en la búsqueda.
    r2 = client.get("/socios", params={"q": "Pedro"}, headers=AUTH)
    assert r2.json()["socios"] == []


def test_devolucion_total_bloquea_con_credito_activo(client: TestClient, db_conn, socio_pedro, credito_pedro):
    _set_caja(db_conn, 500000)
    r = client.post("/operaciones/devoluciones-totales", json={"socio_id": socio_pedro}, headers=_idem())
    assert r.status_code == 422
    assert "activos" in r.json()["error"]["mensaje"]


def test_devolucion_total_bloquea_si_caja_no_alcanza(client: TestClient, db_conn, socio_pedro):
    _set_caja(db_conn, 100000)  # menos que el saldo del socio (320000)
    r = client.post("/operaciones/devoluciones-totales", json={"socio_id": socio_pedro}, headers=_idem())
    assert r.status_code == 422


# ── Caja ──────────────────────────────────────────────────────────────────────


def test_get_caja(client: TestClient):
    r = client.get("/caja", headers=AUTH)
    assert r.status_code == 200
    data = r.json()
    assert "saldo_en_caja" in data
    assert data["porcentaje_mora"] == 0.02


def test_get_caja_desglosa_administracion(client: TestClient):
    r = client.get("/caja", headers=AUTH)
    data = r.json()
    # Administración = papelería + mora acumulada
    assert data["administracion_total"] == data["papeleria"] + data["mora_acumulada"]
    # Sin operaciones, la mora acumulada es 0
    assert data["mora_acumulada"] == 0


# ── Créditos / cuotas ─────────────────────────────────────────────────────────


def test_get_cuotas_pendientes(client: TestClient, credito_pedro):
    r = client.get(f"/creditos/{credito_pedro}/cuotas-pendientes", headers=AUTH)
    assert r.status_code == 200
    data = r.json()
    assert data["letra_id"] == credito_pedro
    assert len(data["cuotas_pendientes"]) == 12


def test_get_cuotas_letra_inexistente(client: TestClient):
    r = client.get("/creditos/9999/cuotas-pendientes", headers=AUTH)
    assert r.status_code == 404


# ── POST /operaciones/aportes ─────────────────────────────────────────────────


def test_aporte_simple(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 80000}]},
        headers=_idem(),
    )
    assert r.status_code == 201
    data = r.json()
    assert data["recibo_id"] is not None
    assert data["aportes"][0]["saldo_nuevo"] == 320000 + 80000


def test_aporte_sin_idempotency_key(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 80000}]},
        headers=AUTH,
    )
    assert r.status_code == 400


def test_aporte_idempotencia(client: TestClient, socio_pedro):
    headers = _idem()
    body = {"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 80000}]}
    r1 = client.post("/operaciones/aportes", json=body, headers=headers)
    r2 = client.post("/operaciones/aportes", json=body, headers=headers)
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["recibo_id"] == r2.json()["recibo_id"]
    # El saldo no debe haberse duplicado
    r_socio = client.get(f"/socios/{socio_pedro}", headers=AUTH)
    assert r_socio.json()["saldo"] == 320000 + 80000


def test_aporte_idempotencia_payload_diferente_409(client: TestClient, socio_pedro):
    key = str(uuid.uuid4())
    headers = {**AUTH, "Idempotency-Key": key}
    client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 80000}]},
        headers=headers,
    )
    r2 = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 90000}]},
        headers=headers,
    )
    assert r2.status_code == 409
    assert r2.json()["error"]["codigo"] == "IDEMPOTENCY_CONFLICT"


def test_aporte_socio_inexistente(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": 9999, "aportes": [{"socio_id": socio_pedro, "monto": 80000}]},
        headers=_idem(),
    )
    assert r.status_code == 404


# ── POST /operaciones/retiros ─────────────────────────────────────────────────


def test_retiro_valido(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/retiros",
        json={"socio_id": socio_pedro, "monto": 100000},
        headers=_idem(),
    )
    assert r.status_code == 201
    data = r.json()
    assert data["saldo_nuevo"] == 320000 - 100000
    assert data["monto_retirado"] == 100000


def test_retiro_saldo_insuficiente(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/retiros",
        json={"socio_id": socio_pedro, "monto": 999999999},
        headers=_idem(),
    )
    assert r.status_code == 422
    assert r.json()["error"]["codigo"] == "SALDO_INSUFICIENTE"


# ── POST /operaciones/pagos ───────────────────────────────────────────────────


def test_pago_una_cuota(client: TestClient, socio_pedro, credito_pedro):
    r = client.post(
        "/operaciones/pagos",
        json={
            "recibi_de_id": socio_pedro,
            "pagos": [
                {
                    "socio_id": socio_pedro,
                    "letra_id": credito_pedro,
                    "n_cuotas": 1,
                    "abono_capital": 0,
                }
            ],
        },
        headers=_idem(),
    )
    assert r.status_code == 201
    data = r.json()
    pago = data["pagos"][0]
    assert pago["cuotas_pagadas"] == [1]
    assert pago["capital_pagado"] > 0


def test_pago_letra_inexistente(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/pagos",
        json={
            "recibi_de_id": socio_pedro,
            "pagos": [{"socio_id": socio_pedro, "letra_id": 9999, "n_cuotas": 1, "abono_capital": 0}],
        },
        headers=_idem(),
    )
    assert r.status_code == 404


def test_pago_cuotas_insuficientes(client: TestClient, socio_pedro, credito_pedro):
    r = client.post(
        "/operaciones/pagos",
        json={
            "recibi_de_id": socio_pedro,
            "pagos": [
                {
                    "socio_id": socio_pedro,
                    "letra_id": credito_pedro,
                    "n_cuotas": 99,
                    "abono_capital": 0,
                }
            ],
        },
        headers=_idem(),
    )
    assert r.status_code == 422
    assert r.json()["error"]["codigo"] == "CUOTAS_INSUFICIENTES"


# ── POST /operaciones/combinados ──────────────────────────────────────────────


def test_combinado(client: TestClient, socio_pedro, socio_maria, credito_pedro, db_conn):
    r = client.post(
        "/operaciones/combinados",
        json={
            "recibi_de_id": socio_pedro,
            "aportes": [{"socio_id": socio_maria, "monto": 80000}],
            "pagos": [
                {
                    "socio_id": socio_pedro,
                    "letra_id": credito_pedro,
                    "n_cuotas": 1,
                    "abono_capital": 0,
                }
            ],
        },
        headers=_idem(),
    )
    assert r.status_code == 201
    data = r.json()
    assert len(data["aportes"]) == 1
    assert len(data["pagos"]) == 1

    # María aportó dentro del mismo recibo, pero solo Pedro (recibi_de) debe
    # recibir el WhatsApp — un único borrador, no uno por cada socio del recibo.
    n = _notifs(db_conn)
    assert len(n) == 1
    assert n[0]["socio_id"] == socio_pedro


# ── Listado y liquidación actual ──────────────────────────────────────────────


def test_listar_todos_socios(client: TestClient, socio_pedro, socio_maria):
    r = client.get("/socios/lista", headers=AUTH)
    assert r.status_code == 200
    nombres = [s["nombre_completo"] for s in r.json()["socios"]]
    assert "Pedro Antonio Gómez Ruiz" in nombres
    assert "María López Herrera" in nombres


def test_liquidacion_actual_letra_inexistente(client: TestClient):
    r = client.get("/creditos/9999/liquidacion-actual/pdf", headers=AUTH)
    assert r.status_code == 404


def test_get_credito_por_letra_incluye_socios(client: TestClient, credito_pedro, socio_pedro):
    r = client.get(f"/creditos/{credito_pedro}", headers=AUTH)
    assert r.status_code == 200
    data = r.json()
    assert data["letra_id"] == credito_pedro
    ids = [s["id"] for s in data["socios"]]
    assert socio_pedro in ids


def test_pago_excede_limite_de_seis(client: TestClient, socio_pedro, credito_pedro):
    pagos = [
        {"socio_id": socio_pedro, "letra_id": credito_pedro, "n_cuotas": 1, "abono_capital": 0}
        for _ in range(7)
    ]
    r = client.post(
        "/operaciones/pagos",
        json={"recibi_de_id": socio_pedro, "pagos": pagos},
        headers=_idem(),
    )
    assert r.status_code == 422
    assert "RECIBO_EXCEDE_LIMITE" in r.text


def test_liquidacion_actual_genera_pdf(client: TestClient, credito_pedro):
    import shutil

    if shutil.which("soffice") is None and shutil.which("libreoffice") is None:
        import pytest

        pytest.skip("LibreOffice no disponible en este entorno")
    r = client.get(f"/creditos/{credito_pedro}/liquidacion-actual/pdf", headers=AUTH)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"


def _guardar_recibo_solo_xlsx(db_conn, recibo_id: int, socio_id: int) -> None:
    cur = db_conn.cursor()
    cur.execute("INSERT INTO recibos (id, socio_id) VALUES (%s, %s)", (recibo_id, socio_id))
    cur.execute(
        "INSERT INTO recibos_archivos (recibo_id, tipo, xlsx_bytes, pdf_bytes) VALUES (%s, %s, %s, NULL)",
        (recibo_id, "combinado", b"xlsx-de-escritorio"),
    )
    db_conn.commit()


def test_pdf_de_recibo_sin_pdf_lo_genera_y_lo_guarda(client: TestClient, db_conn, socio_pedro, monkeypatch):
    llamadas = []

    def _convertir(xlsx: bytes) -> bytes:
        llamadas.append(xlsx)
        return b"%PDF-1.4 generado"

    monkeypatch.setattr("coop_api.routers.recibos_archivos.recibo_a_pdf", _convertir)
    _guardar_recibo_solo_xlsx(db_conn, 501, socio_pedro)

    r = client.get("/recibos/501/pdf", headers=AUTH)
    assert r.status_code == 200
    assert r.content == b"%PDF-1.4 generado"

    # Segunda vez: sale de lo guardado, sin volver a convertir.
    r = client.get("/recibos/501/pdf", headers=AUTH)
    assert r.status_code == 200
    assert len(llamadas) == 1


def test_pdf_de_recibo_sin_pdf_ni_libreoffice_da_503(client: TestClient, db_conn, socio_pedro, monkeypatch):
    from coop_api.recibos.pdf_converter import PdfConversionError

    def _falla(_xlsx: bytes) -> bytes:
        raise PdfConversionError("sin soffice")

    monkeypatch.setattr("coop_api.routers.recibos_archivos.recibo_a_pdf", _falla)
    _guardar_recibo_solo_xlsx(db_conn, 502, socio_pedro)

    r = client.get("/recibos/502/pdf", headers=AUTH)
    assert r.status_code == 503
    assert r.json()["error"]["codigo"] == "PDF_NO_DISPONIBLE"


def test_pdf_de_recibo_inexistente_da_404(client: TestClient):
    assert client.get("/recibos/9999/pdf", headers=AUTH).status_code == 404


# ── Crear crédito ─────────────────────────────────────────────────────────────


def test_crear_credito_genera_tabla_amortizacion(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/creditos",
        json={"socio_ids": [socio_pedro], "capital": 1200000, "n_cuotas": 12},
        headers=_idem(),
    )
    assert r.status_code == 201
    data = r.json()
    assert data["letra_id"] is not None
    assert data["interes"] == 0.01  # default del BGC-software
    assert data["n_cuotas"] == 12
    assert len(data["tabla_amortizacion"]) == 12
    # La primera cuota tiene interés sobre el capital completo
    primera = data["tabla_amortizacion"][0]
    assert primera["nro_cuota"] == 1
    assert primera["interes_mes"] == round(1200000 * 0.01)


def test_crear_credito_respeta_interes_explicito(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/creditos",
        json={"socio_ids": [socio_pedro], "capital": 600000, "n_cuotas": 6, "interes": 0.02},
        headers=_idem(),
    )
    assert r.status_code == 201
    data = r.json()
    assert data["interes"] == 0.02
    assert data["tabla_amortizacion"][0]["interes_mes"] == round(600000 * 0.02)


def test_crear_credito_capital_invalido(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/creditos",
        json={"socio_ids": [socio_pedro], "capital": 0, "n_cuotas": 6},
        headers=_idem(),
    )
    assert r.status_code == 422  # pydantic gt=0


def test_get_salario_config(client: TestClient):
    r = client.get("/config/salario", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["salario_guardado"] > 0


def test_pago_salario_descuenta_caja_y_guarda_valor(client: TestClient, socio_pedro, db_conn):
    from coop_core.repositories.config_repo import ConfigRepository

    # El tesorero por defecto es el socio 1; en el test usamos el socio del fixture.
    cfg = ConfigRepository(db_conn)
    cfg.set("tesorero_socio_id", str(socio_pedro))
    cfg.set("saldo_en_caja", "5000000")
    db_conn.commit()

    r = client.post(
        "/operaciones/salario",
        json={"mes": "Junio", "monto": 1500000},
        headers=_idem(),
    )
    assert r.status_code == 201
    data = r.json()
    assert data["mes"] == "Junio"
    assert data["monto"] == 1500000
    assert data["saldo_caja_nuevo"] == 5000000 - 1500000
    # El valor confirmado queda guardado para la próxima
    assert client.get("/config/salario", headers=AUTH).json()["salario_guardado"] == 1500000


def test_pago_salario_acumula_total_y_deja_detalle(client: TestClient, socio_pedro, db_conn):
    """El salario suma a `total_salarios` y escribe su línea de detalle.

    El acumulado es lo que permite saber a fin de año cuánto se destinó a
    salarios. La línea de detalle es lo que permite eliminar el recibo después:
    sin ella, el servicio de reversión de la app lo rechaza por "no tiene
    operaciones registradas".
    """
    from coop_core.repositories.config_repo import ConfigRepository

    cfg = ConfigRepository(db_conn)
    cfg.set("tesorero_socio_id", str(socio_pedro))
    cfg.set("saldo_en_caja", "5000000")
    cfg.set("total_salarios", "0")
    db_conn.commit()

    r = client.post(
        "/operaciones/salario",
        json={"mes": "Julio", "monto": 1200000},
        headers=_idem(),
    )
    assert r.status_code == 201
    recibo_id = r.json()["recibo_id"]

    assert ConfigRepository(db_conn).get_int("total_salarios") == 1200000

    cursor = db_conn.cursor()
    cursor.execute(
        "SELECT tipo_operacion, socio_id, monto FROM detalle_recibo WHERE recibo_id = %s",
        (recibo_id,),
    )
    filas = cursor.fetchall()
    assert len(filas) == 1
    assert filas[0][0] == "salario"
    assert filas[0][1] == socio_pedro
    assert filas[0][2] == 1200000

    # Un segundo pago se acumula sobre el primero, no lo reemplaza.
    r2 = client.post(
        "/operaciones/salario",
        json={"mes": "Agosto", "monto": 1200000},
        headers=_idem(),
    )
    assert r2.status_code == 201
    assert ConfigRepository(db_conn).get_int("total_salarios") == 2400000


def test_crear_credito_sin_idempotency_key(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/creditos",
        json={"socio_ids": [socio_pedro], "capital": 600000, "n_cuotas": 6},
        headers=AUTH,
    )
    assert r.status_code == 400


# ── Notificaciones ────────────────────────────────────────────────────────────


def test_notificaciones_pendientes_vacias(client: TestClient):
    r = client.get("/notificaciones/pendientes", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["notificaciones"] == []


def test_crear_y_listar_notificacion(client: TestClient, socio_pedro, db_conn):
    from coop_core.repositories.notificaciones_repo import NotificacionesRepository

    repo = NotificacionesRepository(db_conn)
    repo.create(socio_pedro, "+573001234567", "Hola Pedro, su aporte fue registrado.")
    db_conn.commit()

    r = client.get("/notificaciones/pendientes", headers=AUTH)
    assert r.status_code == 200
    notifs = r.json()["notificaciones"]
    assert len(notifs) == 1
    assert notifs[0]["numero_e164"] == "+573001234567"


def test_patch_notificacion(client: TestClient, socio_pedro, db_conn):
    from coop_core.repositories.notificaciones_repo import NotificacionesRepository

    repo = NotificacionesRepository(db_conn)
    notif_id = repo.create(socio_pedro, "+573001234567", "Texto")
    db_conn.commit()

    r = client.patch(f"/notificaciones/{notif_id}", json={"estado": "enviada"}, headers=AUTH)
    assert r.status_code == 200
    assert r.json()["estado"] == "enviada"

    # Ya no aparece en pendientes
    r2 = client.get("/notificaciones/pendientes", headers=AUTH)
    assert r2.json()["notificaciones"] == []


def _notifs(db_conn):
    """Lee las notificaciones directo de la base (incluye estado, texto, detalle)."""
    cur = db_conn.cursor()
    cur.execute(
        "SELECT socio_id, numero_e164, texto, detalle, documento_tipo, documento_id, estado "
        "FROM notificaciones_whatsapp ORDER BY id"
    )
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]


def _borradores(client, tipo, doc_id):
    return client.get(f"/notificaciones/borradores/{tipo}/{doc_id}", headers=AUTH).json()["borradores"]


def _pendientes(client):
    return client.get("/notificaciones/pendientes", headers=AUTH).json()["notificaciones"]


def test_aporte_crea_borrador_de_recibo(client: TestClient, socio_pedro, db_conn):
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 80000}]},
        headers=_idem(),
    )
    assert r.status_code == 201
    recibo_id = r.json()["recibo_id"]

    # No se envía solo: no hay pendientes, sí hay un borrador esperando aprobación.
    assert _pendientes(client) == []
    borr = _borradores(client, "recibo", recibo_id)
    assert len(borr) == 1 and borr[0]["socio_id"] == socio_pedro

    n = _notifs(db_conn)[0]
    assert n["estado"] == "borrador"
    assert n["documento_tipo"] == "recibo" and n["documento_id"] == recibo_id
    assert n["numero_e164"] == "+573001234567"
    assert "recibo" in n["texto"].lower()


def test_retiro_crea_borrador(client: TestClient, socio_pedro, db_conn):
    r = client.post("/operaciones/retiros", json={"socio_id": socio_pedro, "monto": 50000}, headers=_idem())
    assert r.status_code == 201
    n = _notifs(db_conn)
    assert len(n) == 1 and n[0]["estado"] == "borrador"
    assert "recibo" in n[0]["texto"].lower()


def test_pago_crea_borrador(client: TestClient, socio_pedro, credito_pedro, db_conn):
    r = client.post(
        "/operaciones/pagos",
        json={
            "recibi_de_id": socio_pedro,
            "pagos": [
                {"socio_id": socio_pedro, "letra_id": credito_pedro, "n_cuotas": 1, "abono_capital": 0}
            ],
        },
        headers=_idem(),
    )
    assert r.status_code == 201
    n = _notifs(db_conn)
    assert len(n) == 1 and n[0]["estado"] == "borrador"
    assert "recibo" in n[0]["texto"].lower()


def test_socio_sin_telefono_no_crea_borrador(client: TestClient, db_conn):
    from coop_core.repositories.socios_repo import SociosRepository

    repo = SociosRepository(db_conn)
    sid = repo.save("Sin", "Teléfono", None, None, saldo=0)
    db_conn.commit()

    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": sid, "aportes": [{"socio_id": sid, "monto": 10000}]},
        headers=_idem(),
    )
    assert r.status_code == 201
    assert _notifs(db_conn) == []


def test_crear_credito_crea_borrador_de_liquidacion(client: TestClient, socio_pedro, db_conn):
    """El crédito no genera recibo, pero sí liquidación: el borrador la adjunta."""
    r = client.post(
        "/operaciones/creditos",
        json={"socio_ids": [socio_pedro], "capital": 600000, "n_cuotas": 6},
        headers=_idem(),
    )
    assert r.status_code == 201
    letra_id = r.json()["letra_id"]
    assert len(_borradores(client, "liquidacion", letra_id)) == 1
    n = _notifs(db_conn)[0]
    assert n["estado"] == "borrador"
    assert n["documento_tipo"] == "liquidacion" and n["documento_id"] == letra_id
    assert "liquidación" in n["texto"].lower()


def test_borrador_saluda_por_nombre(client: TestClient, socio_pedro, db_conn):
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 50000}]},
        headers=_idem(),
    )
    assert r.status_code == 201
    recibo_id = r.json()["recibo_id"]
    assert _notifs(db_conn)[0]["texto"].startswith("Hola Pedro")
    assert "Pedro" in _borradores(client, "recibo", recibo_id)[0]["socio_nombre"]


def test_borrador_lleva_los_datos_del_recibo(client: TestClient, socio_pedro, db_conn):
    """`detalle` trae las variables de la plantilla de Meta, que rechaza
    saltos de línea y tabulaciones dentro de una variable."""
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 50000}]},
        headers=_idem(),
    )
    assert r.status_code == 201
    n = _notifs(db_conn)[0]
    datos = json.loads(n["detalle"])
    assert datos["tipo"] == "aporte"
    assert datos["variables"][:2] == ["Pedro", "$50.000"]
    assert not any("\n" in v or "\t" in v for v in datos["variables"])
    assert all(v in n["texto"] for v in datos["variables"])
    assert "{{" not in n["texto"]


def test_si_falla_el_mensaje_detallado_la_operacion_no_se_afecta(
    client: TestClient, socio_pedro, db_conn, monkeypatch
):
    from coop_api import mensajes_recibo

    def explota(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(mensajes_recibo, "mensaje_aporte", explota)
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 50000}]},
        headers=_idem(),
    )
    assert r.status_code == 201
    n = _notifs(db_conn)[0]
    assert n["detalle"] == "recibo" and "Aqui tienes tu recibo" in n["texto"]


def test_aprobar_borradores_los_pasa_a_pendiente(client: TestClient, socio_pedro, db_conn):
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 50000}]},
        headers=_idem(),
    )
    recibo_id = r.json()["recibo_id"]

    ra = client.post(
        "/notificaciones/aprobar",
        json={"documento_tipo": "recibo", "documento_id": recibo_id},
        headers=AUTH,
    )
    assert ra.status_code == 200 and ra.json()["afectados"] == 1

    pend = _pendientes(client)
    assert len(pend) == 1 and pend[0]["documento_id"] == recibo_id
    assert _borradores(client, "recibo", recibo_id) == []


def test_descartar_borradores_no_los_envia(client: TestClient, socio_pedro, db_conn):
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 50000}]},
        headers=_idem(),
    )
    recibo_id = r.json()["recibo_id"]

    rd = client.post(
        "/notificaciones/descartar",
        json={"documento_tipo": "recibo", "documento_id": recibo_id},
        headers=AUTH,
    )
    assert rd.status_code == 200 and rd.json()["afectados"] == 1
    assert _pendientes(client) == []
    assert _notifs(db_conn)[0]["estado"] == "descartada"


# ── Fuzzy search unitario ─────────────────────────────────────────────────────


def test_fuzzy_score():
    from coop_api.fuzzy import score_nombre

    assert score_nombre("pedro", "Pedro Antonio", "Gómez Ruiz") >= 0.7
    assert score_nombre("Maria Lopez", "María", "López Herrera") >= 0.6
    assert score_nombre("xyz_no_existe", "Pedro", "Gómez") < 0.5


def test_fuzzy_nombre_distorsionado_rescata_por_apellido():
    """Whisper transcribe 'Magceider' como 'Max Eider'. El apellido (García)
    debe rescatar al socio correcto por encima del resto de García."""
    from coop_api.fuzzy import score_nombre

    ganador = score_nombre("Max Eider García", "Magceider", "García Luna")
    otro = score_nombre("Max Eider García", "Rodrigo", "García Castro")
    assert ganador >= 0.75
    assert ganador - otro >= 0.15


def test_fuzzy_prioriza_nombre_sobre_apellido():
    """Regresión: en la cooperativa hay muchos apellidos repetidos por parentesco.
    "Maritza Padilla" debe puntuar más alto contra Maritza que contra otros Padilla.
    """
    from coop_api.fuzzy import score_nombre

    score_maritza = score_nombre("Maritza Padilla", "Maritza Del S.", "Padilla Jojoa")
    score_fanny = score_nombre("Maritza Padilla", "Fanny Patricia", "Padilla Jojoa")
    score_francisco = score_nombre("Maritza Padilla", "Francisco Wilson", "Padilla Jojoa")

    assert score_maritza > score_fanny
    assert score_maritza > score_francisco
    assert score_maritza - score_fanny >= 0.15  # brecha suficiente para auto-pick


def test_fuzzy_tolerante_a_tildes_y_espacios_de_whisper():
    """Whisper suele meter tildes de más y espacios raros. La búsqueda debe ser
    tolerante a esas variaciones."""
    from coop_api.fuzzy import score_nombre

    # Con y sin tilde
    assert score_nombre("Jose David Ruano", "Jose David", "Ruano Burbano") >= 0.85
    assert score_nombre("José David Ruano", "Jose David", "Ruano Burbano") >= 0.85

    # Query mayúsculas / minúsculas
    assert score_nombre("PEDRO GOMEZ", "pedro", "gómez") >= 0.7


def test_fuzzy_brecha_amplia_cuando_solo_el_nombre_distingue():
    """Regresión de casos reales: al dar nombre completo con apellidos comunes,
    el ganador debe sacar >= 0.15 de brecha para que el bot lo auto-seleccione."""
    from coop_api.fuzzy import score_nombre

    # Maritza vs otros Padilla Jojoa
    ganador = score_nombre("Maritza Padilla Jojoa", "Maritza Del S.", "Padilla Jojoa")
    segundo = max(
        score_nombre("Maritza Padilla Jojoa", "Sonnia Mabel", "Padilla Jojoa"),
        score_nombre("Maritza Padilla Jojoa", "Fanny Patricia", "Padilla Jojoa"),
    )
    assert ganador - segundo >= 0.15

    # Marcela Salazar vs otros Salazar
    ganador2 = score_nombre("Marcela Salazar Flores", "Marcela", "Salazar Florez")
    segundo2 = max(
        score_nombre("Marcela Salazar Flores", "Mariana García", "Salazar"),
        score_nombre("Marcela Salazar Flores", "Isabella García", "Salazar"),
    )
    assert ganador2 - segundo2 >= 0.15


# ── Entregas reales de WhatsApp ──────────────────────────────────────────────


def _notif_con_wamid(db_conn: Any, wamid: str) -> int:
    from coop_core.repositories.notificaciones_repo import NotificacionesRepository
    from coop_core.repositories.socios_repo import SociosRepository

    sid = SociosRepository(db_conn).save("Ana", "Pérez", None, None, 0)
    repo = NotificacionesRepository(db_conn)
    nid = repo.create(sid, "+573001112233", "hola", "recordatorio_cuota", 7, '{"numero_cuota": "3"}')
    repo.update_estado(nid, "enviada", None, wamid)
    db_conn.commit()
    return nid


def test_patch_notificacion_guarda_el_wamid(client: TestClient, db_conn: Any):
    from coop_core.repositories.notificaciones_repo import NotificacionesRepository
    from coop_core.repositories.socios_repo import SociosRepository

    sid = SociosRepository(db_conn).save("Ana", "Pérez", None, None, 0)
    nid = NotificacionesRepository(db_conn).create(sid, "+573001112233", "hola")
    db_conn.commit()
    r = client.patch(f"/notificaciones/{nid}", json={"estado": "enviada", "wamid": "wamid.Z"}, headers=AUTH)
    assert r.status_code == 200
    fila = (
        db_conn.cursor().execute("SELECT wamid FROM notificaciones_whatsapp WHERE id = %s", (nid,)).fetchone()
    )
    assert fila[0] == "wamid.Z"


def test_entregas_por_avisar_y_marcarlas_avisadas(client: TestClient, db_conn: Any):
    from coop_core.repositories.notificaciones_repo import NotificacionesRepository

    nid = _notif_con_wamid(db_conn, "wamid.W1")
    assert client.get("/notificaciones/entregas-por-avisar", headers=AUTH).json()["entregas"] == []

    NotificacionesRepository(db_conn).registrar_entrega("wamid.W1", "failed", "131042: pago")
    db_conn.commit()
    entregas = client.get("/notificaciones/entregas-por-avisar", headers=AUTH).json()["entregas"]
    assert entregas == [
        {
            "id": nid,
            "socio_nombre": "Ana Pérez",
            "resultado": "failed",
            "documento_tipo": "recordatorio_cuota",
            "detalle": '{"numero_cuota": "3"}',
            "error": "131042: pago",
        }
    ]

    r = client.post("/notificaciones/entregas-avisadas", json={"ids": [nid]}, headers=AUTH)
    assert r.status_code == 200
    assert client.get("/notificaciones/entregas-por-avisar", headers=AUTH).json()["entregas"] == []


def test_entregas_por_avisar_exige_autenticacion(client: TestClient):
    assert client.get("/notificaciones/entregas-por-avisar").status_code in (401, 403)


# ── Sin mora, número de recibo y familias ─────────────────────────────────────


def _pagar_cuota_atrasada(client: TestClient, socio: int, letra: int, **extra: Any) -> dict:
    # La letra de la fixture arranca en 2025: la cuota 1 está muy atrasada.
    r = client.post(
        "/operaciones/pagos",
        json={
            "recibi_de_id": socio,
            "pagos": [{"socio_id": socio, "letra_id": letra, "n_cuotas": 1, **extra}],
        },
        headers=_idem(),
    )
    assert r.status_code == 201
    return r.json()["pagos"][0]


def test_pago_atrasado_cobra_mora_por_defecto(client: TestClient, socio_pedro, credito_pedro, db_conn):
    _pagar_cuota_atrasada(client, socio_pedro, credito_pedro)
    cur = db_conn.cursor()
    cur.execute("SELECT SUM(abono_mora) FROM detalle_recibo WHERE credito_letra = %s", (credito_pedro,))
    assert int(cur.fetchone()[0] or 0) > 0


def test_pago_sin_mora_no_cobra_mora(client: TestClient, socio_pedro, credito_pedro, db_conn):
    _pagar_cuota_atrasada(client, socio_pedro, credito_pedro, cobrar_mora=False)
    cur = db_conn.cursor()
    cur.execute("SELECT SUM(abono_mora) FROM detalle_recibo WHERE credito_letra = %s", (credito_pedro,))
    assert int(cur.fetchone()[0] or 0) == 0


def test_info_recibo_da_numero_y_fecha(client: TestClient, socio_pedro):
    r = client.post(
        "/operaciones/aportes",
        json={"recibi_de_id": socio_pedro, "aportes": [{"socio_id": socio_pedro, "monto": 50000}]},
        headers=_idem(),
    )
    recibo_id = r.json()["recibo_id"]
    info = client.get(f"/recibos/{recibo_id}/info", headers=AUTH)
    assert info.status_code == 200
    assert info.json()["recibo_id"] == recibo_id
    assert info.json()["numero"] >= 1
    assert len(info.json()["fecha"]) == 10
    assert client.get("/recibos/999999/info", headers=AUTH).status_code == 404


def test_listar_familias_agrupa_miembros_activos(client: TestClient, socio_pedro, socio_maria, db_conn):
    cur = db_conn.cursor()
    cur.execute("INSERT INTO familias (nombre) VALUES ('Gómez')")
    cur.execute("SELECT id FROM familias WHERE nombre = 'Gómez'")
    fid = cur.fetchone()[0]
    cur.execute("UPDATE socios SET familia_id = %s WHERE id IN (%s, %s)", (fid, socio_pedro, socio_maria))
    db_conn.commit()

    r = client.get("/familias", headers=AUTH)
    assert r.status_code == 200
    familias = r.json()["familias"]
    assert [f["nombre"] for f in familias] == ["Gómez"]
    assert len(familias[0]["miembros"]) == 2

    r2 = client.get(f"/socios/{socio_pedro}/familia", headers=AUTH)
    assert r2.json()["nombre"] == "Gómez"


# ── Abono a capital: vista previa y las dos formas de registrarlo ─────────────


def test_vista_de_abono_coincide_con_lo_que_se_registra(client: TestClient, credito_pedro, socio_pedro):
    fecha.set_fecha_simulada(date(2025, 2, 11))  # la cuota 1 es del 2025-02-01
    try:
        url = f"/creditos/{credito_pedro}/abono"
        vista = client.get(url, params={"monto": 500_000}, headers=AUTH).json()
        # 100.000 + 24.000 de interés + 2.000 de mora
        assert [(c["nro_cuota"], c["total"]) for c in vista["vencidas"]] == [(1, 126_000)]
        assert vista["neto"] == {
            "abono": 500_000,
            "total": 626_000,
            "deuda_despues": 600_000,
            "n_vencidas": 1,
        }
        assert vista["entregado"] == {
            "abono": 374_000,
            "total": 500_000,
            "deuda_despues": 726_000,
            "n_vencidas": 1,
        }
        poco = client.get(url, params={"monto": 100_000}, headers=AUTH).json()
        assert poco["entregado"] is None

        pago = {"socio_id": socio_pedro, "letra_id": credito_pedro, "abono_capital": 500_000}
        r = client.post(
            "/operaciones/pagos",
            json={"recibi_de_id": socio_pedro, "pagos": [{**pago, "abono_es_total": True}]},
            headers=_idem(),
        )
        assert r.status_code == 201
        hecho = r.json()["pagos"][0]
        assert (hecho["total_pagado"], hecho["saldo_capital_despues"]) == (500_000, 726_000)
    finally:
        fecha.reset_fecha_normal()


def test_vista_de_abono_letra_inexistente(client: TestClient):
    assert client.get("/creditos/9999/abono", params={"monto": 1}, headers=AUTH).status_code == 404
