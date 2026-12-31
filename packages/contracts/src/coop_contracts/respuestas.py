"""Schemas de request y response para la API coop-api."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

# ── Request bodies ────────────────────────────────────────────────────────────


class AporteReqItem(BaseModel):
    socio_id: int
    monto: Annotated[int, Field(gt=0)]


class AportesRequest(BaseModel):
    recibi_de_id: int
    aportes: list[AporteReqItem] = Field(..., min_length=1)


class RetirosRequest(BaseModel):
    socio_id: int
    monto: Annotated[int, Field(gt=0)]


class DevolucionTotalRequest(BaseModel):
    socio_id: int


class PagoReqItem(BaseModel):
    socio_id: int
    letra_id: int
    n_cuotas: Annotated[int, Field(ge=0)] = 0
    abono_capital: Annotated[int, Field(ge=0)] = 0
    # False = `abono_capital` es el abono neto y las cuotas vencidas se cobran
    # aparte. True = es todo lo que entrega el socio: primero salen las vencidas.
    abono_es_total: bool = False
    # False = "sin mora": no se cobra mora a las cuotas de este pago. Por defecto
    # se cobra, como en la app de escritorio.
    cobrar_mora: bool = True


class PagosRequest(BaseModel):
    recibi_de_id: int
    pagos: list[PagoReqItem] = Field(..., min_length=1)


class CombinadosRequest(BaseModel):
    recibi_de_id: int
    aportes: list[AporteReqItem] = Field(default_factory=list)
    pagos: list[PagoReqItem] = Field(default_factory=list)


class CrearCreditoRequest(BaseModel):
    socio_ids: list[int] = Field(..., min_length=1)
    capital: Annotated[int, Field(gt=0)]
    n_cuotas: Annotated[int, Field(gt=0)]
    # Tasa mensual en fracción (0.01 = 1%). Si es None, el API usa el default.
    interes: float | None = None


class SalarioRequest(BaseModel):
    mes: str = Field(..., description="Mes que se paga, en palabra: 'Junio', 'Marzo'...")
    monto: Annotated[int, Field(gt=0)]


class EliminarReciboRequest(BaseModel):
    numero: Annotated[int, Field(gt=0)] = Field(..., description="Número del recibo en el año en curso")
    # La que devolvió la vista previa: garantiza que se borra lo que se confirmó.
    huella: str


# ── Respuestas de consulta ────────────────────────────────────────────────────


class HealthOk(BaseModel):
    status: str = "ok"
    version: str
    # 'produccion' o 'pruebas'. Permite confirmar desde fuera contra qué base
    # está escribiendo esta instancia de la API antes de operar con ella.
    entorno: str = "produccion"


class SocioSearchItem(BaseModel):
    id: int
    nombres: str
    apellidos: str
    nombre_completo: str
    score: float


class SociosSearchResponse(BaseModel):
    socios: list[SocioSearchItem]


class MiembroFamilia(BaseModel):
    id: int
    nombre_completo: str
    saldo: int


class FamiliaResponse(BaseModel):
    socio_id: int
    miembros: list[MiembroFamilia]
    # Nombre de la familia (None si el socio no tiene familia asignada).
    nombre: str | None = None


class FamiliaResumen(BaseModel):
    id: int
    nombre: str
    miembros: list[MiembroFamilia]


class FamiliasResponse(BaseModel):
    familias: list[FamiliaResumen]


class SocioDetalle(BaseModel):
    id: int
    nombres: str
    apellidos: str
    celular: str
    saldo: int
    creditos_activos: int


class CreditoResumen(BaseModel):
    letra_id: int
    capital_original: int
    interes_tasa: float
    n_cuotas_total: int
    fecha_inicio: str
    socios: list[str]


class CreditoSocio(BaseModel):
    id: int
    nombre_completo: str


class CreditoDetalle(BaseModel):
    letra_id: int
    capital: int
    interes_tasa: float
    n_cuotas_total: int
    fecha_inicio: str
    socios: list[CreditoSocio]


class CreditosResponse(BaseModel):
    creditos: list[CreditoResumen]


class CuotaPendiente(BaseModel):
    nro_cuota: int
    fecha_vencimiento: str
    valor_cuota: int
    interes_mes: int
    cuota_mensual: int
    mora_estimada: int
    estado: str  # "vencida" | "vigente" | "futuro"


class CuotasPendientesResponse(BaseModel):
    letra_id: int
    deuda_total_actual: int
    cuotas_pendientes: list[CuotaPendiente]


class CuotaVencidaAbono(BaseModel):
    nro_cuota: int
    capital: int
    interes: int
    mora: int
    total: int


class OpcionAbono(BaseModel):
    abono: int  # lo que baja la deuda, aparte de las cuotas vencidas
    total: int  # lo que entrega el socio
    deuda_despues: int
    n_vencidas: int  # cuántas de las vencidas se pagan, empezando por la más vieja


class VistaAbono(BaseModel):
    """Qué pasaría con un abono a capital, sin registrar nada."""

    letra_id: int
    monto: int
    vencidas: list[CuotaVencidaAbono]
    neto: OpcionAbono
    # Con `monto` como todo lo entregado; None si no alcanza ni para
    # la vencida más vieja.
    entregado: OpcionAbono | None


class CajaEstado(BaseModel):
    saldo_en_caja: int
    total_admin: int  # alias histórico = papelería (compatibilidad)
    porcentaje_mora: float
    papeleria: int = 0
    mora_acumulada: int = 0
    administracion_total: int = 0


class SalarioConfig(BaseModel):
    salario_guardado: int


# ── Respuestas de operación ───────────────────────────────────────────────────


class SocioRef(BaseModel):
    id: int
    nombre_completo: str


class AporteResultItem(BaseModel):
    socio_id: int
    nombre_completo: str
    monto: int
    saldo_anterior: int
    saldo_nuevo: int
    cobro_papeleria: bool


class AportesResponse(BaseModel):
    recibo_id: int
    fecha: str
    recibi_de: SocioRef
    aportes: list[AporteResultItem]
    papeleria_cobrada: int
    saldo_caja_nuevo: int


class RetiroResponse(BaseModel):
    recibo_id: int
    fecha: str
    socio: SocioRef
    monto_retirado: int
    saldo_anterior: int
    saldo_nuevo: int
    saldo_caja_nuevo: int


class DevolucionTotalResponse(BaseModel):
    recibo_id: int
    fecha: str
    socio: SocioRef
    monto_devuelto: int
    saldo_caja_nuevo: int


class PagoResultItem(BaseModel):
    socio_id: int
    nombre_completo: str
    letra_id: int
    cuotas_pagadas: list[int]
    capital_pagado: int
    intereses_pagados: int
    mora_pagada: int
    total_pagado: int
    saldo_capital_antes: int
    saldo_capital_despues: int


class PagosResponse(BaseModel):
    recibo_id: int
    fecha: str
    recibi_de: SocioRef
    pagos: list[PagoResultItem]
    saldo_caja_nuevo: int


class CombinadoResponse(BaseModel):
    recibo_id: int
    fecha: str
    recibi_de: SocioRef
    aportes: list[AporteResultItem]
    pagos: list[PagoResultItem]
    papeleria_cobrada: int
    saldo_caja_nuevo: int


class CuotaAmortizacion(BaseModel):
    nro_cuota: int
    fecha_vencimiento: str
    valor_cuota: int
    interes_mes: int
    cuota_mensual: int
    saldo_capital: int


class CrearCreditoResponse(BaseModel):
    letra_id: int
    fecha: str
    socios: list[SocioRef]
    capital: int
    interes: float
    n_cuotas: int
    saldo_caja_nuevo: int
    tabla_amortizacion: list[CuotaAmortizacion]


class SalarioResponse(BaseModel):
    recibo_id: int
    fecha: str
    mes: str
    monto: int
    saldo_caja_nuevo: int


class VistaEliminarRecibo(BaseModel):
    """Qué se desharía al eliminar un recibo. Con `bloqueos` no se puede."""

    numero: int
    fecha: str
    lineas: list[str]
    caja_delta: int
    bloqueos: list[str]
    # Socios a los que ya se les envió el recibo por WhatsApp.
    avisados: list[str]
    huella: str


class EliminarReciboResponse(BaseModel):
    recibo_id: int
    numero: int
    caja_delta: int
    saldo_caja_nuevo: int


# ── Notificaciones ────────────────────────────────────────────────────────────


class NotificacionPendiente(BaseModel):
    id: int
    socio_id: int
    numero_e164: str
    texto: str
    fecha_creacion: str
    # Nombre del socio, para poder avisarle al operador quién ya recibió.
    socio_nombre: str = ""
    # Resumen de la operación en una sola línea, para usarlo como variable de
    # la plantilla de Meta (las variables no admiten saltos de línea).
    detalle: str | None = None
    # Documento a adjuntar: 'recibo' | 'liquidacion' | None (solo texto).
    documento_tipo: str | None = None
    documento_id: int | None = None


class NotificacionesPendientesResponse(BaseModel):
    notificaciones: list[NotificacionPendiente]


class PatchNotificacionRequest(BaseModel):
    estado: str  # "enviada" | "fallida"
    error: str | None = None
    # wamid que devolvió Meta al aceptar el envío; permite cruzarlo después con
    # los estados de entrega (`statuses`) que llegan por el webhook.
    wamid: str | None = None


class EntregaPorAvisar(BaseModel):
    """Resultado REAL de una notificación de WhatsApp, pendiente de avisarle al
    operador. `resultado`: 'delivered' | 'failed' | 'sin_confirmacion' (Meta
    aceptó el mensaje pero no informó ningún estado a tiempo)."""

    id: int
    socio_nombre: str
    resultado: str
    documento_tipo: str | None = None
    detalle: str | None = None
    error: str | None = None


class EntregasPorAvisarResponse(BaseModel):
    entregas: list[EntregaPorAvisar]


class EntregasAvisadasRequest(BaseModel):
    ids: list[int]


class BorradorNotificacion(BaseModel):
    id: int
    socio_id: int
    socio_nombre: str


class BorradoresResponse(BaseModel):
    borradores: list[BorradorNotificacion]


class DocumentoNotificacionRequest(BaseModel):
    """Identifica el documento cuyos borradores se aprueban o descartan."""

    documento_tipo: str  # "recibo" | "liquidacion"
    documento_id: int


class AccionBorradoresResponse(BaseModel):
    afectados: int
    socios: list[str]


# ── Errores ───────────────────────────────────────────────────────────────────


class ErrorDetail(BaseModel):
    codigo: str
    mensaje: str
    detalle: object | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail
