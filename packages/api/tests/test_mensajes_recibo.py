"""Textos de los comprobantes, imagen del recibo y botón «Descargar PDF»."""

from __future__ import annotations

import io
import re
from typing import Any

import pytest
from coop_api import mensajes_recibo as m
from coop_api.recibos.generador import LineaAporte, LineaPago, SocioBasico
from coop_api.recibos.imagen import pdf_a_png
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

AUTH = {"Authorization": "Bearer test-secret"}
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


def test_aporte_familiar_suma_los_aportes() -> None:
    msg = m.mensaje_aporte(401, [_aporte("JOSE CARLOS", 50000), _aporte("ANA MARIA", 30000)])
    assert msg.texto("Jose") == (
        "Hola Jose 👋\n\nRecibimos tu aporte de *$80.000*.\nEste es tu recibo N.º 401."
        "\n\n¡Que tengas un excelente día!"
    )


def test_pago_dice_letra_cuota_y_total_con_mora() -> None:
    msg = m.mensaje_pago(401, [_pago(442, 5, 5, mora=2000)])
    assert msg.variables == ("$118.000", "letra 442, cuota 5 de 12", "401")


def test_pago_de_varias_letras_va_en_lista() -> None:
    pagos = [_pago(442, 5, 7), _pago(450, "ABONO", "ABONO")]
    assert "• Total: *$232.000*\n• Letras: 442 (cuotas 5-7/12), 450 (abono)\n" in (
        m.mensaje_pago(401, pagos).texto("Jose")
    )
    muchas = m.mensaje_pago(401, [_pago(n, 1, 1) for n in range(440, 446)])
    assert muchas.variables[1] == "440, 441, 442, 443, 444, 445"


def test_combinado_separa_aporte_y_pago() -> None:
    msg = m.mensaje_combinado(401, [_aporte("JOSE", 50000)], [_pago(442, 5, 5)])
    assert msg.variables == ("$50.000", "$116.000", "442 (cuota 5/12)", "401")


def test_cantidad_de_variables_coincide_con_cada_plantilla() -> None:
    mensajes = [
        m.mensaje_aporte(1, [_aporte("JOSE", 1)]),
        m.mensaje_pago(1, [_pago(1, 1, 1)]),
        m.mensaje_pago(1, [_pago(1, 1, 1), _pago(2, 1, 1)]),
        m.mensaje_combinado(1, [_aporte("JOSE", 1)], [_pago(1, 1, 1)]),
        m.mensaje_retiro(1, 1),
        m.mensaje_credito(1, 1, 1),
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
