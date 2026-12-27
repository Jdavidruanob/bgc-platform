"""Familias de la cooperativa: grupos de socios (ver `socios.familia_id`)."""

from __future__ import annotations

from coop_contracts.respuestas import FamiliaResumen, FamiliasResponse, MiembroFamilia
from coop_core.repositories.socios_repo import SociosRepository
from fastapi import APIRouter

from coop_api.deps import AuthDep, DbDep

router = APIRouter(prefix="/familias", tags=["familias"])


@router.get("")
def listar_familias(db: DbDep, _auth: AuthDep) -> FamiliasResponse:
    por_familia: dict[int, FamiliaResumen] = {}
    for fila in SociosRepository(db).find_familias():
        familia = por_familia.setdefault(
            int(fila["familia_id"]),
            FamiliaResumen(id=int(fila["familia_id"]), nombre=str(fila["familia"]), miembros=[]),
        )
        familia.miembros.append(
            MiembroFamilia(
                id=int(fila["id"]),
                nombre_completo=f"{fila['nombres']} {fila['apellidos']}",
                saldo=int(fila["saldo"]),
            )
        )
    return FamiliasResponse(familias=list(por_familia.values()))
