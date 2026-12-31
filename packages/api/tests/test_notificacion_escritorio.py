"""Los recibos enviados desde la app de escritorio se encolan sin datos: el API
los completa para que salgan con la misma plantilla que los del asistente."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from coop_core.repositories.notificaciones_repo import NotificacionesRepository
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer test-secret"}
NUM = "+573001234567"


def _encolar_como_escritorio(
    db_conn: Any, socio_id: int, documento_id: int, tipo: str = "recibo", detalle: str = "recibo"
) -> None:
    NotificacionesRepository(db_conn).create(
        socio_id, NUM, "Aqui tienes tu recibo.", tipo, documento_id, detalle, estado="pendiente"
    )
    db_conn.commit()


def _pendiente(client: TestClient) -> dict[str, Any]:
    (n,) = client.get("/notificaciones/pendientes", headers=AUTH).json()["notificaciones"]
    return dict(n)


@pytest.mark.parametrize("operacion", ["aportes", "retiros", "cuotas", "abono", "combinado"])
def test_queda_igual_que_la_del_asistente(
    client: TestClient, db_conn: Any, socio_pedro: int, credito_pedro: int, operacion: str
) -> None:
    # Todas las cuotas a futuro: si no, el abono paga primero las vencidas.
    cur = db_conn.cursor()
    cur.execute("UPDATE creditos SET fecha_inicio = '2099-01-01'")
    cur.execute("UPDATE liquidaciones SET fecha_vencimiento = '2099-02-01'")
    db_conn.commit()
    aportes = [{"socio_id": socio_pedro, "monto": 80000}, {"socio_id": socio_pedro, "monto": 20000}]
    pago = {"socio_id": socio_pedro, "letra_id": credito_pedro}
    cuerpos: dict[str, tuple[str, dict[str, Any]]] = {
        "aportes": ("aportes", {"recibi_de_id": socio_pedro, "aportes": aportes}),
        "retiros": ("retiros", {"socio_id": socio_pedro, "monto": 50000}),
        "cuotas": ("pagos", {"recibi_de_id": socio_pedro, "pagos": [{**pago, "n_cuotas": 2}]}),
        "abono": ("pagos", {"recibi_de_id": socio_pedro, "pagos": [{**pago, "abono_capital": 300000}]}),
        "combinado": (
            "combinados",
            {"recibi_de_id": socio_pedro, "aportes": aportes, "pagos": [{**pago, "n_cuotas": 1}]},
        ),
    }
    ruta, cuerpo = cuerpos[operacion]
    r = client.post(
        f"/operaciones/{ruta}", json=cuerpo, headers={**AUTH, "Idempotency-Key": str(uuid.uuid4())}
    )
    assert r.status_code == 201, r.text
    cur.execute("SELECT texto, detalle FROM notificaciones_whatsapp")
    texto, detalle = cur.fetchone()

    _encolar_como_escritorio(db_conn, socio_pedro, r.json()["recibo_id"])
    n = _pendiente(client)
    assert json.loads(n["detalle"]) == json.loads(detalle)
    assert n["texto"] == texto


def test_la_liquidacion_y_lo_que_no_se_puede_armar_quedan_como_estaban(
    client: TestClient, db_conn: Any, socio_pedro: int, credito_pedro: int
) -> None:
    _encolar_como_escritorio(db_conn, socio_pedro, credito_pedro, "liquidacion", "liquidación")
    _encolar_como_escritorio(db_conn, socio_pedro, 9999)  # recibo borrado
    cur = db_conn.cursor()
    cur.execute("INSERT INTO recibos (socio_id) VALUES (%s) RETURNING id", (socio_pedro,))
    recibo_id = int(cur.fetchone()[0])
    cur.execute(
        "INSERT INTO detalle_recibo (recibo_id, tipo_operacion, socio_id, monto) "
        "VALUES (%s, 'devolucion_total', %s, 1000)",
        (recibo_id, socio_pedro),
    )
    _encolar_como_escritorio(db_conn, socio_pedro, recibo_id)
    ns = client.get("/notificaciones/pendientes", headers=AUTH).json()["notificaciones"]
    assert sorted(n["detalle"] for n in ns) == ["liquidación", "recibo", "recibo"]
    assert {n["texto"] for n in ns} == {"Aqui tienes tu recibo."}
