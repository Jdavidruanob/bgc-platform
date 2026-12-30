import json

from coop_bot.adaptadores.telegram import _texto_aviso_operador
from coop_bot.api.cliente import ApiClient
from coop_bot.notificaciones.procesador import (
    EnvioRealizado,
    ResumenProcesamiento,
    _detallada,
    _procesar_una,
    procesar_pendientes,
)
from coop_contracts.notificador import MockNotificador, ResultadoEnvio
from coop_contracts.respuestas import NotificacionPendiente


class _NotificadorQueFalla:
    def enviar(self, numero_e164: str, texto: str) -> ResultadoEnvio:
        return ResultadoEnvio(exitoso=False, canal="cloud_api", error="rechazado por Meta")


class _NotificadorQueExplota:
    def enviar(self, numero_e164: str, texto: str) -> ResultadoEnvio:
        raise RuntimeError("boom")


async def test_procesa_la_notificacion_semilla_del_mock(api_client: ApiClient) -> None:
    notificador = MockNotificador()

    resumen = await procesar_pendientes(api_client, notificador)

    assert resumen.enviadas == 1
    assert resumen.fallidas == 0
    assert len(notificador.enviados) == 1
    assert notificador.enviados[0]["numero_e164"] == "+573112223344"

    pendientes = await api_client.get_notificaciones_pendientes()
    assert pendientes.notificaciones == []


async def test_resumen_registra_a_quien_se_le_envio(api_client: ApiClient) -> None:
    """El operador tiene que poder ver el nombre del socio que ya recibió."""
    resumen = await procesar_pendientes(api_client, MockNotificador())

    assert [e.socio_nombre for e in resumen.envios] == ["María López Herrera"]
    assert resumen.envios[0].entregado is True


async def test_resumen_registra_los_fallos_con_nombre(api_client: ApiClient) -> None:
    resumen = await procesar_pendientes(api_client, _NotificadorQueFalla())

    assert resumen.fallos == [("María López Herrera", "rechazado por Meta")]


# ── Aviso al operador ────────────────────────────────────────────────────────


def test_aviso_operador_lista_los_entregados() -> None:
    resumen = ResumenProcesamiento(envios=[EnvioRealizado(socio_nombre="Pedro Gómez", canal="mock")])

    aviso = _texto_aviso_operador(resumen)

    assert "Ya recibieron su comprobante" in aviso
    assert "Pedro Gómez" in aviso


def test_aviso_operador_separa_el_fallback_wa_me_de_lo_ya_entregado() -> None:
    """Un link wa.me NO es una entrega: el socio todavía no recibió nada."""
    resumen = ResumenProcesamiento(
        envios=[
            EnvioRealizado(
                socio_nombre="Pedro Gómez",
                canal="wa_me_link",
                wa_me_url="https://wa.me/573112223344?text=hola",
            )
        ]
    )

    aviso = _texto_aviso_operador(resumen)

    assert "Ya recibieron su comprobante" not in aviso
    assert "enviar a mano" in aviso
    assert "https://wa.me/573112223344?text=hola" in aviso


def test_aviso_operador_reporta_fallos() -> None:
    resumen = ResumenProcesamiento(fallos=[("Pedro Gómez", "rechazado por Meta")])

    aviso = _texto_aviso_operador(resumen)

    assert "No pude enviarle" in aviso
    assert "rechazado por Meta" in aviso


def test_aviso_operador_vacio_si_no_hubo_nada() -> None:
    assert _texto_aviso_operador(ResumenProcesamiento()) == ""


def test_aviso_operador_distingue_recordatorio_de_comprobante() -> None:
    """Un recordatorio de cuota no es un comprobante: llamarlo así confunde
    al operador (pensaría que fue un pago, ver feedback del usuario)."""
    resumen = ResumenProcesamiento(
        envios=[
            EnvioRealizado(
                socio_nombre="Pedro Gómez",
                canal="mock",
                documento_tipo="recordatorio_cuota",
                detalle=json.dumps({"numero_cuota": "3", "numero_letra": "12", "fecha_mora": "18/08/2026"}),
            )
        ]
    )

    aviso = _texto_aviso_operador(resumen)

    assert "Ya recibieron su comprobante" not in aviso
    assert "Te informo que le avisé a Pedro Gómez" in aviso
    assert "cuota #3" in aviso
    assert "crédito #12" in aviso
    assert "18/08/2026" in aviso


def test_aviso_operador_separa_recordatorios_de_comprobantes_en_el_mismo_lote() -> None:
    resumen = ResumenProcesamiento(
        envios=[
            EnvioRealizado(socio_nombre="María López", canal="mock"),
            EnvioRealizado(
                socio_nombre="Pedro Gómez",
                canal="mock",
                documento_tipo="recordatorio_cuota",
                detalle=json.dumps({"numero_cuota": "3", "numero_letra": "12", "fecha_mora": "18/08/2026"}),
            ),
        ]
    )

    aviso = _texto_aviso_operador(resumen)

    assert "Ya recibieron su comprobante por WhatsApp:\n• María López" in aviso
    assert "Te informo que le avisé a Pedro Gómez" in aviso


async def test_sin_pendientes_no_hace_nada(api_client: ApiClient) -> None:
    await procesar_pendientes(api_client, MockNotificador())  # consume la única semilla

    resumen = await procesar_pendientes(api_client, MockNotificador())

    assert resumen.enviadas == 0
    assert resumen.fallidas == 0
    assert resumen.errores == []


async def test_notificacion_fallida_se_marca_como_fallida_y_no_bloquea(
    api_client: ApiClient,
) -> None:
    resumen = await procesar_pendientes(api_client, _NotificadorQueFalla())

    assert resumen.enviadas == 0
    assert resumen.fallidas == 1
    assert "rechazado por Meta" in resumen.errores

    pendientes = await api_client.get_notificaciones_pendientes()
    assert pendientes.notificaciones == []  # ya no está "pendiente", quedó "fallida"


async def test_excepcion_del_notificador_se_captura_y_marca_fallida(
    api_client: ApiClient,
) -> None:
    resumen = await procesar_pendientes(api_client, _NotificadorQueExplota())

    assert resumen.fallidas == 1
    assert any("boom" in error for error in resumen.errores)


# ── Recordatorios de cuota próxima ──────────────────────────────────────────


class _ClienteSinDescargas:
    """Stub de ApiClient: solo implementa lo que necesita `_marcar` (PATCH). Los
    recordatorios no tienen documento adjunto, así que `_procesar_una` nunca
    debería intentar descargar nada a través de este cliente."""

    def __init__(self) -> None:
        self.patches: list[tuple[int, str, str | None]] = []
        self.wamids: list[str | None] = []

    async def patch_notificacion(
        self, notificacion_id: int, estado: str, error: str | None = None, wamid: str | None = None
    ) -> None:
        self.patches.append((notificacion_id, estado, error))
        self.wamids.append(wamid)


def _notificacion_recordatorio() -> NotificacionPendiente:
    return NotificacionPendiente(
        id=42,
        socio_id=7,
        numero_e164="+573112223344",
        texto="Hola, Pedro 👋\n\nTe informamos que la cuota #3 de tu crédito con letra #12 ...",
        fecha_creacion="2026-08-13T00:00:00",
        socio_nombre="Pedro Gómez",
        detalle=json.dumps(
            {
                "numero_cuota": "3",
                "numero_letra": "12",
                "fecha_pago_cuota": "13/08/2026",
                "fecha_mora": "18/08/2026",
                "monto_mora": "$2.000",
            }
        ),
        documento_tipo="recordatorio_cuota",
        documento_id=99,
    )


async def test_recordatorio_de_cuota_usa_enviar_recordatorio_con_los_params() -> None:
    notificador = MockNotificador()
    cliente = _ClienteSinDescargas()
    resumen = ResumenProcesamiento()

    await _procesar_una(cliente, notificador, _notificacion_recordatorio(), resumen)

    assert resumen.enviadas == 1
    assert cliente.patches == [(42, "enviada", None)]
    assert len(notificador.recordatorios_enviados) == 1
    enviado = notificador.recordatorios_enviados[0]
    assert enviado["numero_e164"] == "+573112223344"
    assert enviado["plantilla"] == {
        "nombre": "Pedro",
        "numero_cuota": "3",
        "numero_letra": "12",
        "fecha_pago_cuota": "13/08/2026",
        "fecha_mora": "18/08/2026",
        "monto_mora": "$2.000",
    }
    # No debe pasar por el camino de documento: ni recibo ni liquidación.
    assert notificador.documentos_enviados == []


# ── Cloud API: aceptado por Meta no es entregado ────────────────────────────


class _NotificadorCloudApi:
    """Como el real: Meta acepta (exitoso) y devuelve el wamid."""

    def enviar(self, numero_e164: str, texto: str) -> ResultadoEnvio:
        return ResultadoEnvio(exitoso=True, canal="cloud_api", mensaje_id="wamid.ABC")

    def enviar_recordatorio(self, numero_e164: str, texto: str, plantilla: object = None) -> ResultadoEnvio:
        return ResultadoEnvio(exitoso=True, canal="cloud_api", mensaje_id="wamid.ABC")


async def test_guarda_el_wamid_al_marcar_enviada() -> None:
    cliente = _ClienteSinDescargas()

    await _procesar_una(cliente, _NotificadorCloudApi(), _notificacion_recordatorio(), ResumenProcesamiento())

    assert cliente.patches == [(42, "enviada", None)]
    assert cliente.wamids == ["wamid.ABC"]


def test_aceptado_por_cloud_api_no_se_anuncia_como_entregado() -> None:
    """Lo único que se anuncia es lo que Meta confirme después por webhook."""
    resumen = ResumenProcesamiento(
        envios=[
            EnvioRealizado(socio_nombre="Pedro Gómez", canal="cloud_api", documento_tipo="recordatorio_cuota")
        ]
    )

    assert _texto_aviso_operador(resumen) == ""
    assert resumen.envios[0].esperando_confirmacion is True
    assert resumen.envios[0].entregado is False


class _ClienteConImagen:
    def __init__(self, imagen: bytes | None) -> None:
        self.imagen = imagen

    async def descargar_imagen(self, documento_tipo: str, documento_id: int) -> bytes | None:
        return self.imagen


async def test_detallada_arma_la_plantilla_y_cae_a_la_sencilla_si_falta_algo() -> None:
    def notificacion(detalle: str) -> NotificacionPendiente:
        return NotificacionPendiente(
            id=5,
            socio_id=1,
            numero_e164="+573112223344",
            texto="hola",
            fecha_creacion="2026-12-29",
            detalle=detalle,
            documento_tipo="recibo",
            documento_id=9,
        )

    completa = notificacion(json.dumps({"tipo": "aporte", "variables": ["Pedro", "27"]}))
    detallada = await _detallada(_ClienteConImagen(b"png"), completa)  # type: ignore[arg-type]  # doble mínimo
    assert detallada is not None
    assert (detallada.tipo, detallada.variables, detallada.boton_payload) == (
        "aporte",
        ["Pedro", "27"],
        "doc:5",
    )

    assert await _detallada(_ClienteConImagen(None), completa) is None  # type: ignore[arg-type]  # doble mínimo
    vieja = notificacion("recibo")
    assert await _detallada(_ClienteConImagen(b"png"), vieja) is None  # type: ignore[arg-type]  # doble mínimo
