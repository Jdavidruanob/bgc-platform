"""Cliente HTTP asíncrono de coop-api. Envuelve httpx, maneja errores e idempotencia."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

import httpx
from coop_contracts.respuestas import (
    AccionBorradoresResponse,
    AportesRequest,
    AportesResponse,
    BorradoresResponse,
    CajaEstado,
    CombinadoResponse,
    CombinadosRequest,
    CrearCreditoRequest,
    CrearCreditoResponse,
    CreditoDetalle,
    CreditosResponse,
    CuotasPendientesResponse,
    DevolucionTotalRequest,
    DevolucionTotalResponse,
    DocumentoNotificacionRequest,
    EliminarReciboRequest,
    EliminarReciboResponse,
    EntregasAvisadasRequest,
    EntregasPorAvisarResponse,
    FamiliaResponse,
    FamiliasResponse,
    NotificacionesPendientesResponse,
    PagosRequest,
    PagosResponse,
    PatchNotificacionRequest,
    RetiroResponse,
    RetirosRequest,
    SalarioConfig,
    SalarioRequest,
    SalarioResponse,
    SocioDetalle,
    SociosSearchResponse,
    VistaAbono,
    VistaEliminarRecibo,
)
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# Guardar una operación incluye generar el recibo, y armar un PDF tarda varios
# segundos. Cortar antes no cancela nada en el servidor: solo hace creer que falló.
_TIMEOUT_LENTO = httpx.Timeout(120.0, connect=10.0)

_MENSAJE_POR_STATUS = {
    401: (
        "NO_AUTORIZADO",
        "No se pudo autenticar con la API. Contacta al desarrollador para revisar la conexión.",
    ),
}
_MENSAJE_ERROR_DE_RED = "No se pudo conectar con el servidor. Intenta de nuevo en un momento."
_MENSAJE_SIN_RESPUESTA = (
    "⚠️ El servidor no alcanzó a responder, pero la operación pudo haber quedado guardada. "
    "No la repitas todavía: revisa primero la caja o el último recibo."
)
_MENSAJE_ERROR_INTERNO = (
    "ERROR_INTERNO",
    "Ocurrió un error interno en el servidor. Intenta de nuevo en unos minutos.",
)


class ApiError(Exception):
    """Error devuelto por coop-api (o su mock), ya traducido a un mensaje en español."""

    def __init__(
        self,
        codigo: str,
        mensaje: str,
        status_code: int,
        detalle: object | None = None,
    ) -> None:
        super().__init__(mensaje)
        self.codigo = codigo
        self.mensaje = mensaje
        self.status_code = status_code
        self.detalle = detalle


class ApiClient:
    """Cliente de coop-api. La URL base y el token se leen de `Config`, nunca hardcoded."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            headers={"Authorization": f"Bearer {token}"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> ApiClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ── Consultas ────────────────────────────────────────────────────────────

    async def buscar_socios(self, q: str, limit: int = 10) -> SociosSearchResponse:
        return await self._get("/socios", {"q": q, "limit": limit}, SociosSearchResponse)

    async def listar_socios(self) -> SociosSearchResponse:
        return await self._get("/socios/lista", {}, SociosSearchResponse)

    async def listar_familias(self) -> FamiliasResponse:
        return await self._get("/familias", {}, FamiliasResponse)

    async def get_familia(self, socio_id: int) -> FamiliaResponse:
        return await self._get(f"/socios/{socio_id}/familia", {}, FamiliaResponse)

    async def get_socio(self, socio_id: int) -> SocioDetalle:
        return await self._get(f"/socios/{socio_id}", {}, SocioDetalle)

    async def get_creditos_socio(self, socio_id: int) -> CreditosResponse:
        return await self._get(f"/socios/{socio_id}/creditos", {}, CreditosResponse)

    async def get_credito(self, letra_id: int) -> CreditoDetalle:
        """Detalle del crédito por letra (incluye sus socios). La letra es única."""
        return await self._get(f"/creditos/{letra_id}", {}, CreditoDetalle)

    async def get_vista_abono(self, letra_id: int, monto: int, cobrar_mora: bool) -> VistaAbono:
        """Qué pasaría con un abono a capital (cuotas vencidas y total). No registra nada."""
        params = {"monto": monto, "cobrar_mora": "true" if cobrar_mora else "false"}
        return await self._get(f"/creditos/{letra_id}/abono", params, VistaAbono)

    async def get_proxima_letra(self) -> int:
        """Número de letra que tomaría el próximo crédito (informativo)."""
        response = await self._pedir(lambda: self._client.get("/creditos/proxima-letra"))
        if response.is_error:
            self._lanzar_error(response)
        return int(response.json()["letra"])

    async def get_cuotas_pendientes(self, letra_id: int) -> CuotasPendientesResponse:
        return await self._get(f"/creditos/{letra_id}/cuotas-pendientes", {}, CuotasPendientesResponse)

    async def get_caja(self) -> CajaEstado:
        return await self._get("/caja", {}, CajaEstado)

    # ── Notificaciones ───────────────────────────────────────────────────────

    async def get_notificaciones_pendientes(self) -> NotificacionesPendientesResponse:
        return await self._get("/notificaciones/pendientes", {}, NotificacionesPendientesResponse)

    async def get_entregas_por_avisar(self) -> EntregasPorAvisarResponse:
        """Resultado real en WhatsApp (entregado / fallido / sin confirmación)
        de mensajes que Meta aceptó y de los que aún no se avisó al operador."""
        return await self._get("/notificaciones/entregas-por-avisar", {}, EntregasPorAvisarResponse)

    async def marcar_entregas_avisadas(self, ids: list[int]) -> None:
        body = EntregasAvisadasRequest(ids=ids)
        response = await self._pedir(
            lambda: self._client.post("/notificaciones/entregas-avisadas", json=body.model_dump(mode="json"))
        )
        if response.is_error:
            self._lanzar_error(response)

    async def patch_notificacion(
        self, notificacion_id: int, estado: str, error: str | None = None, wamid: str | None = None
    ) -> None:
        body = PatchNotificacionRequest(estado=estado, error=error, wamid=wamid)
        response = await self._pedir(
            lambda: self._client.patch(
                f"/notificaciones/{notificacion_id}", json=body.model_dump(mode="json")
            )
        )
        if response.is_error:
            self._lanzar_error(response)

    async def generar_recordatorios_mora(self) -> int:
        """Dispara el job diario de recordatorios de cuota próxima a vencer
        (ver ADR-010). Devuelve cuántas notificaciones quedaron encoladas."""
        response = await self._pedir(lambda: self._client.post("/recordatorios/cuotas-proximas"))
        if response.is_error:
            self._lanzar_error(response)
        return int(response.json()["encoladas"])

    async def get_borradores(self, documento_tipo: str, documento_id: int) -> BorradoresResponse:
        return await self._get(
            f"/notificaciones/borradores/{documento_tipo}/{documento_id}", {}, BorradoresResponse
        )

    async def aprobar_borradores(self, documento_tipo: str, documento_id: int) -> AccionBorradoresResponse:
        return await self._accion_borradores("/notificaciones/aprobar", documento_tipo, documento_id)

    async def descartar_borradores(self, documento_tipo: str, documento_id: int) -> AccionBorradoresResponse:
        return await self._accion_borradores("/notificaciones/descartar", documento_tipo, documento_id)

    async def _accion_borradores(
        self, path: str, documento_tipo: str, documento_id: int
    ) -> AccionBorradoresResponse:
        body = DocumentoNotificacionRequest(documento_tipo=documento_tipo, documento_id=documento_id)
        response = await self._pedir(lambda: self._client.post(path, json=body.model_dump(mode="json")))
        if response.is_error:
            self._lanzar_error(response)
        return AccionBorradoresResponse.model_validate(response.json())

    # ── Operaciones ──────────────────────────────────────────────────────────

    async def registrar_aportes(self, body: AportesRequest, idempotency_key: str) -> AportesResponse:
        return await self._post("/operaciones/aportes", body, idempotency_key, AportesResponse)

    async def registrar_retiro(self, body: RetirosRequest, idempotency_key: str) -> RetiroResponse:
        return await self._post("/operaciones/retiros", body, idempotency_key, RetiroResponse)

    async def registrar_devolucion_total(
        self, body: DevolucionTotalRequest, idempotency_key: str
    ) -> DevolucionTotalResponse:
        return await self._post(
            "/operaciones/devoluciones-totales", body, idempotency_key, DevolucionTotalResponse
        )

    async def registrar_pagos(self, body: PagosRequest, idempotency_key: str) -> PagosResponse:
        return await self._post("/operaciones/pagos", body, idempotency_key, PagosResponse)

    async def registrar_combinado(self, body: CombinadosRequest, idempotency_key: str) -> CombinadoResponse:
        return await self._post("/operaciones/combinados", body, idempotency_key, CombinadoResponse)

    async def crear_credito(self, body: CrearCreditoRequest, idempotency_key: str) -> CrearCreditoResponse:
        return await self._post("/operaciones/creditos", body, idempotency_key, CrearCreditoResponse)

    async def get_salario_config(self) -> SalarioConfig:
        return await self._get("/config/salario", {}, SalarioConfig)

    async def pagar_salario(self, body: SalarioRequest, idempotency_key: str) -> SalarioResponse:
        return await self._post("/operaciones/salario", body, idempotency_key, SalarioResponse)

    async def vista_eliminar_recibo(self, numero: int) -> VistaEliminarRecibo:
        """Qué se desharía al eliminar ese recibo del año en curso (no modifica nada)."""
        return await self._get(f"/recibos/numero/{numero}/eliminacion", {}, VistaEliminarRecibo)

    async def eliminar_recibo(
        self, body: EliminarReciboRequest, idempotency_key: str
    ) -> EliminarReciboResponse:
        return await self._post(
            "/operaciones/eliminaciones-recibo", body, idempotency_key, EliminarReciboResponse
        )

    # ── Test utilities ───────────────────────────────────────────────────────

    async def resetear_mock(self) -> None:
        """Solo para tests: reinicia el estado del mock server (`POST /test/reset`)."""
        await self._client.post("/test/reset")

    # ── Recibos ──────────────────────────────────────────────────────────────

    async def info_recibo(self, recibo_id: int) -> tuple[int, str | None]:
        """(número que se muestra del recibo, fecha 'YYYY-MM-DD'). El número
        arranca en 1 cada año fiscal y no es el id. Si el API no lo responde se
        cae al id: un nombre de archivo feo es mejor que perder el comprobante."""
        try:
            response = await self._pedir(lambda: self._client.get(f"/recibos/{recibo_id}/info"))
            if response.is_error:
                return recibo_id, None
            datos = response.json()
            return int(datos["numero"]), str(datos["fecha"])
        except (ApiError, ValueError, KeyError, TypeError):
            return recibo_id, None

    async def descargar_pdf_recibo(self, recibo_id: int) -> bytes | None:
        """Devuelve los bytes del PDF del recibo generado por el API.

        None si el API responde 404 (no hay archivo aún, p.ej. entorno de dev
        sin LibreOffice). Cualquier otro error se propaga como ApiError.
        """
        response = await self._pedir(
            lambda: self._client.get(f"/recibos/{recibo_id}/pdf", timeout=_TIMEOUT_LENTO)
        )
        if response.status_code == 404:
            return None
        if response.is_error:
            self._lanzar_error(response)
        return response.content

    async def descargar_imagen(self, documento_tipo: str, documento_id: int) -> bytes | None:
        """PNG del recibo o de la liquidación. None si el API responde 404."""
        ruta = (
            f"/creditos/{documento_id}/liquidacion/imagen"
            if documento_tipo == "liquidacion"
            else f"/recibos/{documento_id}/imagen"
        )
        response = await self._pedir(lambda: self._client.get(ruta, timeout=_TIMEOUT_LENTO))
        if response.status_code == 404:
            return None
        if response.is_error:
            self._lanzar_error(response)
        return response.content

    async def descargar_pdf_liquidacion(self, letra_id: int) -> bytes | None:
        """PDF de la liquidación de un crédito. None si el API responde 404."""
        response = await self._pedir(
            lambda: self._client.get(f"/creditos/{letra_id}/liquidacion/pdf", timeout=_TIMEOUT_LENTO)
        )
        if response.status_code == 404:
            return None
        if response.is_error:
            self._lanzar_error(response)
        return response.content

    async def descargar_pdf_liquidacion_actual(self, letra_id: int) -> bytes | None:
        """PDF con el estado actual de la liquidación (no se guarda; es de consulta).
        None si la letra no existe."""
        response = await self._pedir(
            lambda: self._client.get(f"/creditos/{letra_id}/liquidacion-actual/pdf", timeout=_TIMEOUT_LENTO)
        )
        if response.status_code == 404:
            return None
        if response.is_error:
            self._lanzar_error(response)
        return response.content

    # ── Excel bajo pedido (el bot siempre manda PDF; Excel solo si lo piden) ──

    async def descargar_xlsx_recibo(self, recibo_id: int) -> bytes | None:
        response = await self._pedir(lambda: self._client.get(f"/recibos/{recibo_id}/xlsx"))
        if response.status_code == 404:
            return None
        if response.is_error:
            self._lanzar_error(response)
        return response.content

    async def descargar_xlsx_liquidacion(self, letra_id: int) -> bytes | None:
        response = await self._pedir(lambda: self._client.get(f"/creditos/{letra_id}/liquidacion/xlsx"))
        if response.status_code == 404:
            return None
        if response.is_error:
            self._lanzar_error(response)
        return response.content

    async def descargar_xlsx_liquidacion_actual(self, letra_id: int) -> bytes | None:
        response = await self._pedir(
            lambda: self._client.get(f"/creditos/{letra_id}/liquidacion-actual/xlsx")
        )
        if response.status_code == 404:
            return None
        if response.is_error:
            self._lanzar_error(response)
        return response.content

    # ── Internos ─────────────────────────────────────────────────────────────

    async def _get(self, path: str, params: dict[str, Any], modelo: type[T]) -> T:
        params_no_vacios = {k: v for k, v in params.items() if v not in (None, "")}
        response = await self._pedir(lambda: self._client.get(path, params=params_no_vacios))
        if response.is_error:
            self._lanzar_error(response)
        return modelo.model_validate(response.json())

    async def _post(self, path: str, body: BaseModel, idempotency_key: str, modelo: type[T]) -> T:
        response = await self._pedir(
            lambda: self._client.post(
                path,
                json=body.model_dump(mode="json"),
                headers={"Idempotency-Key": idempotency_key},
                timeout=_TIMEOUT_LENTO,
            ),
            guarda=True,
        )
        if response.is_error:
            self._lanzar_error(response)
        return modelo.model_validate(response.json())

    async def _pedir(
        self, hacer_request: Callable[[], Coroutine[Any, Any, httpx.Response]], *, guarda: bool = False
    ) -> httpx.Response:
        """`guarda`: la petición registra una operación. Si se envió y no hubo
        respuesta no se sabe si quedó, y decir «intenta de nuevo» la duplicaría."""
        try:
            return await hacer_request()
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise ApiError(codigo="ERROR_DE_RED", mensaje=_MENSAJE_ERROR_DE_RED, status_code=0) from exc
        except httpx.HTTPError as exc:
            raise ApiError(
                codigo="SIN_RESPUESTA" if guarda else "ERROR_DE_RED",
                mensaje=_MENSAJE_SIN_RESPUESTA if guarda else _MENSAJE_ERROR_DE_RED,
                status_code=0,
            ) from exc

    def _lanzar_error(self, response: httpx.Response) -> None:
        """Traduce el body de error del servidor a un ApiError.

        El mock (y la API real) no siempre usan el shape uniforme
        `{"error": {"codigo", "mensaje", "detalle"}}`: los errores de auth/
        idempotencia de FastAPI vienen como `{"detail": "texto plano"}`,
        mientras que los de negocio vienen como
        `{"detail": {"error": {...}}}`. Hay que soportar ambos.
        """
        try:
            body = response.json()
        except ValueError:
            body = None

        detail = body.get("detail", body) if isinstance(body, dict) else body

        if isinstance(detail, dict) and isinstance(detail.get("error"), dict):
            error = detail["error"]
            raise ApiError(
                codigo=error.get("codigo", "ERROR_DESCONOCIDO"),
                mensaje=error.get("mensaje", "Ocurrió un error al llamar a la API."),
                status_code=response.status_code,
                detalle=error.get("detalle"),
            )

        if response.status_code in _MENSAJE_POR_STATUS:
            codigo, mensaje = _MENSAJE_POR_STATUS[response.status_code]
            raise ApiError(codigo=codigo, mensaje=mensaje, status_code=response.status_code)

        if response.status_code >= 500:
            codigo, mensaje = _MENSAJE_ERROR_INTERNO
            raise ApiError(codigo=codigo, mensaje=mensaje, status_code=response.status_code)

        mensaje = detail if isinstance(detail, str) else "Ocurrió un error al llamar a la API."
        raise ApiError(
            codigo="ERROR_DESCONOCIDO",
            mensaje=mensaje,
            status_code=response.status_code,
        )
