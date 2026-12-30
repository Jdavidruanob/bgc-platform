"""Textos de los comprobantes, imagen del recibo y botón «Descargar PDF»."""

from __future__ import annotations

import io
import re
from datetime import date
from typing import Any

import pytest
from coop_api import mensajes_recibo as m
from coop_api.recibos.generador import LineaAporte, LineaPago, SocioBasico
from coop_api.recibos.imagen import pdf_a_png
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

AUTH = {"Authorization": "Bearer test-secret"}
FECHA = date(2026, 12, 29)
NUM = "+573001234567"


def _aporte(nombres: str, monto: int) -> LineaAporte:
    return LineaAporte(SocioBasico(nombres, "Pérez"), monto, 0, monto)


def _pago(letra: int, inicio: int | str, fin: int | str, mora: int = 0) -> LineaPago:
    return LineaPago(
        SocioBasico("JOSE", "Pérez"), letra, inicio, fin, 12, 800000, 100000, 16000, 700000, mora
    )


def _pdf() -> bytes:
    """Hoja carta horizontal con un recuadro en una esquina, como los recibos."""
    hoja = Image.new("RGB", (1100, 850), "white")
    ImageDraw.Draw(hoja).rectangle((80, 80, 700, 500), outline="black", width=3)
    salida = io.BytesIO()
    hoja.save(salida, "PDF", resolution=100)
    return salida.getvalue()


@pytest.mark.parametrize("tipo", list(m.PLANTILLAS))
def test_plantillas_cumplen_las_reglas_de_meta(tipo: m.TipoMensaje) -> None:
    cuerpo = m.PLANTILLAS[tipo]
    variables = [int(n) for n in re.findall(r"\{\{(\d+)\}\}", cuerpo)]
    assert variables == list(range(1, len(variables) + 1))
    assert not cuerpo.startswith("{{") and not cuerpo.endswith("}}")
    assert "\n\n\n" not in cuerpo and len(cuerpo) < 700
    palabras = re.sub(r"\{\{\d+\}\}", "", cuerpo).split()
    assert len(palabras) >= 3 * len(variables)


def test_aporte_familiar_dice_cuanto_es_de_cada_uno() -> None:
    msg = m.mensaje_aporte(401, FECHA, [_aporte("JOSE CARLOS", 50000), _aporte("ANA MARIA", 30000)], 6000)
    assert msg.variables == (
        "401",
        "29 de diciembre de 2026",
        "$80.000 ($50.000 de Jose y $30.000 de Ana)",
        "$6.000",
        "$86.000",
    )


def test_pago_con_mora_la_muestra_en_el_total() -> None:
    msg = m.mensaje_pago(401, FECHA, [_pago(442, 5, 5, mora=2000)])
    assert msg.variables[2:] == (
        "$116.000 (letra 442, cuota 5 de 12)",
        "$118.000 (incluye $2.000 de mora)",
        "$700.000",
    )


def test_pago_de_varias_letras_y_abono() -> None:
    msg = m.mensaje_pago(401, FECHA, [_pago(442, 5, 7), _pago(450, "ABONO", "ABONO")])
    assert msg.variables[2] == (
        "$116.000 (letra 442, cuotas 5 a 7 de 12) y $116.000 (letra 450, abono a capital)"
    )
    assert msg.variables[4] == "$700.000 (letra 442) y $700.000 (letra 450)"


def test_combinado_suma_todo() -> None:
    msg = m.mensaje_combinado(401, FECHA, [_aporte("JOSE", 50000)], [_pago(442, 5, 5)], 3000)
    assert msg.variables[5] == "$169.000"


def test_cantidad_de_variables_coincide_con_cada_plantilla() -> None:
    mensajes = [
        m.mensaje_aporte(1, FECHA, [_aporte("JOSE", 1)], 0),
        m.mensaje_pago(1, FECHA, [_pago(1, 1, 1)]),
        m.mensaje_combinado(1, FECHA, [_aporte("JOSE", 1)], [_pago(1, 1, 1)], 0),
        m.mensaje_retiro(1, FECHA, 1, 0),
        m.mensaje_credito(1, FECHA, 1, 1, 1, FECHA),
    ]
    assert {x.tipo for x in mensajes} == set(m.PLANTILLAS)
    for x in mensajes:
        assert len(x.con_nombre("Jose")) == m.PLANTILLAS[x.tipo].count("{{")
        assert "{{" not in x.texto("Jose")


def test_imagen_recorta_los_bordes_y_no_queda_mas_alta_de_lo_que_muestra_whatsapp() -> None:
    imagen = Image.open(io.BytesIO(pdf_a_png(_pdf())))
    assert imagen.format == "PNG"
    assert 1.9 <= imagen.width / imagen.height <= 1.92
    assert imagen.height < 1000  # la hoja completa mediría 1700


# ── Endpoints y botón ────────────────────────────────────────────────────────


def _recibo_con_pdf(db_conn: Any, socio_id: int) -> int:
    from coop_api.recibos.repositorio import RecibosArchivosRepository

    cur = db_conn.cursor()
    cur.execute("INSERT INTO recibos (socio_id) VALUES (%s) RETURNING id", (socio_id,))
    recibo_id = int(cur.fetchone()[0])
    RecibosArchivosRepository(db_conn).guardar(recibo_id, "aporte", b"xlsx", _pdf())
    db_conn.commit()
    return recibo_id


def _notificacion(db_conn: Any, socio_id: int, tipo: str, documento_id: int) -> int:
    from coop_core.repositories.notificaciones_repo import NotificacionesRepository

    nid = NotificacionesRepository(db_conn).create(socio_id, NUM, "hola", tipo, documento_id)
    db_conn.commit()
    return nid


def _tocar(db_conn: Any, socio_id: int, boton_id: str, numero: str = NUM) -> Any:
    from coop_api.asistente import flujo
    from coop_api.asistente.entrada import MensajeEntrante
    from coop_api.asistente.whatsapp_cliente import ClienteFalso
    from fastapi import BackgroundTasks

    cliente, tareas = ClienteFalso(), BackgroundTasks()
    mensaje = MensajeEntrante(numero=numero, tipo="boton", boton_id=boton_id)
    flujo.atender(db_conn, cliente, tareas, numero, {"id": socio_id, "nombres": "Pedro"}, mensaje)
    for tarea in tareas.tasks:
        tarea.func(*tarea.args, **tarea.kwargs)
    return cliente


def test_endpoint_imagen_del_recibo(client: TestClient, db_conn: Any, socio_pedro: int) -> None:
    recibo_id = _recibo_con_pdf(db_conn, socio_pedro)
    r = client.get(f"/recibos/{recibo_id}/imagen", headers=AUTH)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert client.get("/recibos/9999/imagen", headers=AUTH).status_code == 404
    assert client.get("/creditos/9999/liquidacion/imagen", headers=AUTH).status_code == 404


def test_boton_manda_el_pdf(db_conn: Any, socio_pedro: int) -> None:
    recibo_id = _recibo_con_pdf(db_conn, socio_pedro)
    cliente = _tocar(db_conn, socio_pedro, f"doc:{_notificacion(db_conn, socio_pedro, 'recibo', recibo_id)}")
    assert len(cliente.documentos) == 1


def test_boton_manda_la_liquidacion(db_conn: Any, socio_pedro: int, credito_pedro: int) -> None:
    from coop_api.recibos.repositorio import LiquidacionesArchivosRepository

    LiquidacionesArchivosRepository(db_conn).guardar(credito_pedro, b"xlsx", _pdf())
    nid = _notificacion(db_conn, socio_pedro, "liquidacion", credito_pedro)
    assert len(_tocar(db_conn, socio_pedro, f"doc:{nid}").documentos) == 1


def test_boton_no_entrega_el_recibo_de_otro(db_conn: Any, socio_pedro: int) -> None:
    """Número ajeno, id inventado, y el caso de un recibo borrado cuyo número
    ahora es de otro socio."""
    from coop_core.repositories.socios_repo import SociosRepository

    otro = SociosRepository(db_conn).save("Ana", "Pérez", None, None, saldo=0)
    propio, ajeno = _recibo_con_pdf(db_conn, socio_pedro), _recibo_con_pdf(db_conn, otro)
    nid_propio = _notificacion(db_conn, socio_pedro, "recibo", propio)
    nid_reutilizado = _notificacion(db_conn, socio_pedro, "recibo", ajeno)

    for boton, numero in [
        (f"doc:{nid_propio}", "+573009998877"),
        (f"doc:{nid_reutilizado}", NUM),
        ("doc:9999", NUM),
        ("doc:abc", NUM),
    ]:
        cliente = _tocar(db_conn, socio_pedro, boton, numero)
        assert cliente.documentos == [], boton
        assert len(cliente.textos) == 1
