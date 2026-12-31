from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

_FECHA_SIMULADA: date | None = None

# Los servidores corren en UTC: después de las 7 pm en Colombia ya es "mañana"
# para el reloj del servidor. La cooperativa vive en hora de Colombia (UTC-5 fijo).
_ZONA_COLOMBIA = ZoneInfo("America/Bogota")

# Una cuota está VENCIDA cuando pasan estos días desde SU PROPIA fecha (la del 1
# de enero, desde el 11). Es la misma regla en pantalla y en los abonos, e igual
# que `config.DIAS_GRACIA_VENCIDA` en BGC-software. No confundir con
# DIAS_GRACIA_MORA, el plazo aparte antes de cobrar mora.
DIAS_GRACIA_VENCIDA = 10


def get_hoy() -> date:
    if _FECHA_SIMULADA is not None:
        return _FECHA_SIMULADA
    return datetime.now(_ZONA_COLOMBIA).date()


def get_hoy_str() -> str:
    return get_hoy().strftime("%Y-%m-%d")


def parse_db_date(valor: object) -> date | None:
    """Fecha de la base como `date`, venga como texto, date o datetime."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    return datetime.strptime(str(valor)[:10], "%Y-%m-%d").date()


def esta_vencida(fecha_vencimiento: object, hoy: date | None = None) -> bool:
    """True si ya pasaron los DIAS_GRACIA_VENCIDA días desde la fecha de la cuota."""
    f_venc = parse_db_date(fecha_vencimiento)
    if f_venc is None:
        return False
    return (hoy or get_hoy()) >= f_venc + timedelta(days=DIAS_GRACIA_VENCIDA)


def fecha_limite_vencida(hoy: date | None = None) -> str:
    """'YYYY-MM-DD' tal que una cuota con fecha de vencimiento <= este valor ya
    está vencida. Pensada para comparar directo en SQL."""
    return ((hoy or get_hoy()) - timedelta(days=DIAS_GRACIA_VENCIDA)).strftime("%Y-%m-%d")


def set_fecha_simulada(nueva_fecha: date) -> None:
    global _FECHA_SIMULADA
    _FECHA_SIMULADA = nueva_fecha


def reset_fecha_normal() -> None:
    global _FECHA_SIMULADA
    _FECHA_SIMULADA = None
