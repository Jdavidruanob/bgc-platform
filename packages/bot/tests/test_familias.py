from coop_bot.dialogo.familias import buscar_familia, formatear_familia, formatear_lista_familias
from coop_contracts.respuestas import FamiliaResumen, MiembroFamilia


def _fam(id_: int, nombre: str, *miembros: tuple[str, int]) -> FamiliaResumen:
    return FamiliaResumen(
        id=id_,
        nombre=nombre,
        miembros=[
            MiembroFamilia(id=i, nombre_completo=n, saldo=s) for i, (n, s) in enumerate(miembros, start=1)
        ],
    )


FAMILIAS = [
    _fam(1, "Toro Luna", ("Karoll Toro", 300000), ("Luis Luna", 200000)),
    _fam(2, "Harvey", ("Harvey Ruano", 100000)),
    _fam(3, "Burbano Castro", ("Ana Burbano", 50000)),
]


def test_encuentra_por_nombre_exacto_con_o_sin_prefijo() -> None:
    for dicho in ("Toro Luna", "la familia Toro Luna", "familia de Toro Luna", "los Toro Luna", "toro luna"):
        familia = buscar_familia(FAMILIAS, dicho)
        assert familia is not None
        assert familia.id == 1


def test_encuentra_con_solo_una_parte_del_nombre() -> None:
    familia = buscar_familia(FAMILIAS, "los Burbano")
    assert familia is not None
    assert familia.nombre == "Burbano Castro"


def test_tolera_tildes_y_mayusculas() -> None:
    assert buscar_familia(FAMILIAS, "FAMILIA TÓRO LUNÁ") is not None


def test_no_adivina_si_no_hay_una_sola() -> None:
    assert buscar_familia(FAMILIAS, "Pedro Gómez") is None
    assert buscar_familia([_fam(1, "Ruano Cabrera"), _fam(2, "Ruano Pérez")], "Ruano") is None
    assert buscar_familia(FAMILIAS, "") is None


def test_formatea_con_total() -> None:
    texto = formatear_familia(FAMILIAS[0])
    assert "Familia Toro Luna (2 socios)" in texto
    assert "Karoll Toro: $300.000" in texto
    assert "Saldo total de la familia: $500.000" in texto


def test_lista_de_familias() -> None:
    texto = formatear_lista_familias(FAMILIAS)
    assert "Familias (3)" in texto
    assert "Toro Luna: Karoll, Luis" in texto
    assert formatear_lista_familias([]) == "No hay familias registradas."
