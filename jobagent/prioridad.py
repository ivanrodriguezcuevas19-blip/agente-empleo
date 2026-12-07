"""Salario mensual en la moneda del país y puntuación de prioridad (spec §9.3)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from .almacen import clean_str
from .evaluador import _cat_default, categorias_efectivas, zonas_efectivas
from .perfil import Busqueda, Perfil

# Factores a mensual (de agent.py `monthly_from_jobspy`).
FACTOR_JOBSPY = {"yearly": 1 / 12, "monthly": 1, "weekly": 4.33, "daily": 21, "hourly": 160}
FACTOR_GEMINI = {"year": 1 / 12, "month": 1, "week": 4.33, "day": 21, "hour": 160}
PERIODO_TXT_JOBSPY = {"yearly": "año", "monthly": "mes", "weekly": "semana", "daily": "día", "hourly": "hora"}
PERIODO_TXT_GEMINI = {"year": "año", "month": "mes", "week": "semana", "day": "día", "hour": "hora"}
# Rango razonable de salario mensual por moneda; fuera de él se descarta (probable error de periodo).
RANGO_MENSUAL = {"EUR": (100, 10000), "MXN": (1000, 500000), "USD": (100, 50000)}
MONEDA_PAIS = {"mx": "MXN", "es": "EUR", "us": "USD"}

UBICACION_DEFECTO = {"ciudad": 8, "zona_metropolitana": 4, "remoto_pais": 3, "fuera": -25}


@dataclass
class Pesos:
    match: float = 0.6
    categoria: dict[str, float] = field(default_factory=dict)
    ubicacion: dict[str, float] = field(default_factory=dict)
    salario_max: float = 20
    categorias_principales: list[str] = field(default_factory=list)


def _num(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _media(a: Any, b: Any) -> Optional[float]:
    vals = [x for x in (_num(a), _num(b)) if x is not None]
    return sum(vals) / len(vals) if vals else None


def _fuentes(ev: Any, row: dict) -> list[tuple[Optional[float], Optional[float], str, str, float]]:
    """(min, max, moneda, texto de periodo, factor) de JobSpy y luego de Gemini, las que existan."""
    out = []
    interval = clean_str(row.get("interval")).lower()
    if interval in FACTOR_JOBSPY and _media(row.get("min_amount"), row.get("max_amount")) is not None:
        out.append((_num(row.get("min_amount")), _num(row.get("max_amount")), clean_str(row.get("currency")).upper(),
                    PERIODO_TXT_JOBSPY[interval], FACTOR_JOBSPY[interval]))
    per = getattr(ev, "salario_periodo", None) if ev is not None else None
    if per in FACTOR_GEMINI and _media(getattr(ev, "salario_min", None), getattr(ev, "salario_max", None)) is not None:
        out.append((_num(ev.salario_min), _num(ev.salario_max), clean_str(ev.salario_moneda).upper(),
                    PERIODO_TXT_GEMINI[per], FACTOR_GEMINI[per]))
    return out


def salario_mensual(ev: Any, row: dict, moneda_pais: str) -> Optional[float]:
    """Mensual en la moneda del país: primero JobSpy, luego Gemini. Otra moneda o fuera de rango -> None."""
    fuentes = _fuentes(ev, row)
    if not fuentes:
        return None
    mn, mx, moneda, _, factor = fuentes[0]
    moneda = moneda or moneda_pais
    if moneda != moneda_pais:
        return None
    mensual = round(_media(mn, mx) * factor)
    lo, hi = RANGO_MENSUAL.get(moneda_pais, (1, float("inf")))
    return float(mensual) if lo <= mensual <= hi else None


def _fmt(x: float) -> str:
    return f"{x:,.0f}"


def salario_texto(ev: Any, row: dict) -> str:
    """Salario tal como lo dice la oferta (moneda y periodo originales), p. ej. "2,500 USD/mes"."""
    fuentes = _fuentes(ev, row)
    if not fuentes:
        return "no indicado"
    mn, mx, moneda, periodo, _ = fuentes[0]
    vals = [v for v in (mn, mx) if v is not None]
    cifras = _fmt(vals[0]) if len(set(vals)) == 1 else f"{_fmt(min(vals))}–{_fmt(max(vals))}"
    return f"{cifras} {moneda}/{periodo}" if moneda else f"{cifras}/{periodo}"


def pesos_para(perfil: Perfil, busqueda: Busqueda) -> Pesos:
    ov = perfil.prioridad
    cats = categorias_efectivas(perfil, busqueda)
    categoria: dict[str, float] = {}
    if not perfil.categorias:
        for i, p in enumerate(busqueda.puestos):
            categoria[p] = 10 if i == 0 else 5
        categoria[_cat_default(cats)] = -10
    categoria.update(ov.categoria)
    ubicacion = {} if perfil.zonas else dict(UBICACION_DEFECTO)
    ubicacion.update(ov.ubicacion)
    if ov.categorias_principales is not None:
        principales = list(ov.categorias_principales)
    else:
        principales = [c for c in cats if c != _cat_default(cats)]
    return Pesos(match=ov.match, categoria=categoria, ubicacion=ubicacion,
                 salario_max=ov.salario_max, categorias_principales=principales)


def _objetivo(busqueda: Busqueda) -> Optional[float]:
    if busqueda.salario_objetivo:
        return busqueda.salario_objetivo
    if busqueda.salario_minimo:
        return 1.5 * busqueda.salario_minimo
    return None


def prioridad(ev: Any, mensual: Optional[float], busqueda: Busqueda, pesos: Pesos) -> float:
    score = pesos.match * ev.match_score
    score += pesos.categoria.get(ev.categoria, 0)
    score += pesos.ubicacion.get(ev.ubicacion, 0)
    objetivo = _objetivo(busqueda)
    if mensual and objetivo:
        score += pesos.salario_max * min(1, mensual / objetivo)
    return round(score, 1)


def categoria_principal(ev: Any, pesos: Pesos) -> bool:
    return ev.categoria in pesos.categorias_principales


def _miles(x: float) -> str:
    return f"{x:,.0f}".replace(",", ".")


def red_flags_salario(mensual: Optional[float], busqueda: Busqueda) -> list[str]:
    if mensual is None or not busqueda.salario_minimo or mensual >= busqueda.salario_minimo:
        return []
    moneda = MONEDA_PAIS.get(busqueda.pais, "")
    return [f"Sueldo por debajo de tu mínimo ({_miles(mensual)} {moneda}/mes < {_miles(busqueda.salario_minimo)})"]
