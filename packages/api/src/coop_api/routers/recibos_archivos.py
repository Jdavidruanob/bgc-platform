"""Endpoints para consultar los archivos de recibos generados (xlsx + pdf)."""

from __future__ import annotations

from coop_contracts.respuestas import VistaEliminarRecibo
from coop_core.repositories.config_repo import ConfigRepository
from coop_core.services.reversion_service import ReversionService
from coop_core.utils.numeracion import fecha_de_recibo, id_de_recibo, numero_de_recibo
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, Response

from coop_api.deps import AuthDep, DbDep
from coop_api.errors import not_found
from coop_api.recibos.firma import recibo_a_pdf
from coop_api.recibos.imagen import pdf_a_png
from coop_api.recibos.pdf_converter import PdfConversionError
from coop_api.recibos.repositorio import RecibosArchivosRepository

router = APIRouter(prefix="/recibos", tags=["recibos"])


def _nombre_archivo(db: DbDep, recibo_id: int, extension: str) -> str:
    """`Recibo_<número del año>_<YYYYMMDD>.<ext>`, como los nombra la app de escritorio."""
    numero = numero_de_recibo(db, recibo_id)
    fecha = fecha_de_recibo(db, recibo_id)
    sufijo = f"_{fecha.replace('-', '')}" if fecha else ""
    return f"Recibo_{numero}{sufijo}.{extension}"


@router.get("")
def listar_recibos(
    db: DbDep,
    _auth: AuthDep,
    desde: str | None = Query(default=None, description="ISO 8601, e.g. 2026-01-01"),
    hasta: str | None = Query(default=None, description="ISO 8601, e.g. 2026-12-31"),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, object]:
    repo = RecibosArchivosRepository(db)
    items = repo.listar(desde=desde, hasta=hasta, limit=limit)
    return {"recibos": items}


@router.get("/{recibo_id}/info", response_model=None)
def info_recibo(recibo_id: int, db: DbDep, _auth: AuthDep) -> dict[str, object] | JSONResponse:
    """Número que se muestra del recibo (arranca en 1 cada año fiscal) y su fecha."""
    fecha = fecha_de_recibo(db, recibo_id)
    if fecha is None:
        return not_found("RECIBO_NO_ENCONTRADO", f"No existe el recibo {recibo_id}.")
    return {"recibo_id": recibo_id, "numero": numero_de_recibo(db, recibo_id), "fecha": fecha}


@router.get("/numero/{numero}/eliminacion", response_model=None)
def vista_eliminar_recibo(numero: int, db: DbDep, _auth: AuthDep) -> VistaEliminarRecibo | JSONResponse:
    """Qué pasaría al eliminar el recibo `numero` del año en curso. No modifica nada."""
    recibo_id = id_de_recibo(db, numero)
    info = ReversionService(db, ConfigRepository(db)).analizar(recibo_id) if recibo_id else None
    if recibo_id is None or info is None:
        return not_found("RECIBO_NO_ENCONTRADO", f"No existe el recibo {numero} en el año contable actual.")
    return VistaEliminarRecibo(
        numero=info["numero"],
        fecha=fecha_de_recibo(db, recibo_id) or "",
        lineas=info["lineas"],
        caja_delta=info["caja_delta"],
        bloqueos=info["bloqueos"],
        avisados=info["avisados"],
        huella=info["huella"],
    )


def _obtener_pdf(recibo_id: int, db: DbDep) -> bytes | JSONResponse:
    repo = RecibosArchivosRepository(db)
    pdf = repo.obtener_pdf(recibo_id)
    if pdf is not None:
        return pdf
    # Los recibos creados desde la app de escritorio guardan solo el Excel:
    # el PDF se genera la primera vez que alguien lo pide y se guarda.
    xlsx = repo.obtener_xlsx(recibo_id)
    if xlsx is None:
        return not_found("RECIBO_NO_ENCONTRADO", f"No hay archivo PDF para el recibo {recibo_id}.")
    try:
        pdf = recibo_a_pdf(xlsx)
    except PdfConversionError:
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "codigo": "PDF_NO_DISPONIBLE",
                    "mensaje": f"No se pudo generar el PDF del recibo {recibo_id}.",
                    "detalle": None,
                }
            },
        )
    repo.guardar_pdf(recibo_id, pdf)
    db.commit()
    return pdf


@router.get("/{recibo_id}/imagen", response_model=None)
def descargar_imagen(recibo_id: int, db: DbDep, _auth: AuthDep) -> Response | JSONResponse:
    """El recibo como PNG, para mostrarlo directo en el chat de WhatsApp."""
    pdf = _obtener_pdf(recibo_id, db)
    if isinstance(pdf, JSONResponse):
        return pdf
    return Response(content=pdf_a_png(pdf), media_type="image/png")


@router.get("/{recibo_id}/pdf", response_model=None)
def descargar_pdf(recibo_id: int, db: DbDep, _auth: AuthDep) -> Response | JSONResponse:
    pdf = _obtener_pdf(recibo_id, db)
    if isinstance(pdf, JSONResponse):
        return pdf
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{_nombre_archivo(db, recibo_id, "pdf")}"'},
    )


@router.get("/{recibo_id}/xlsx", response_model=None)
def descargar_xlsx(recibo_id: int, db: DbDep, _auth: AuthDep) -> Response | JSONResponse:
    repo = RecibosArchivosRepository(db)
    xlsx = repo.obtener_xlsx(recibo_id)
    if xlsx is None:
        return not_found("RECIBO_NO_ENCONTRADO", f"No hay archivo Excel para el recibo {recibo_id}.")
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{_nombre_archivo(db, recibo_id, "xlsx")}"'},
    )
