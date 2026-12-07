"""Ventana de antigüedad y consultas JobSpy por sitio a partir de un perfil."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import zip_longest
from datetime import date
from typing import Literal

from jobagent.diccionarios import Diccionario, ciudad_info, norm_text
from jobagent.perfil import Perfil

MAX_CONSULTAS_INDEED = 30
MAX_CONSULTAS_GLASSDOOR = 6   # GLASSDOOR_MAX_QUERIES de agent.py
SITIOS = ("indeed", "linkedin", "glassdoor")
_REMOTO = {"remoto", "remote"}


@dataclass
class Consulta:
    site: str
    busqueda_id: str
    query: str
    location: str | None
    country_indeed: str
    is_remote: bool
    hours_old: int
    results_wanted: int


def ventana_dias(antiguedad: Literal["auto"] | int, last_run: date | None, hoy: date) -> int:
    if antiguedad != "auto":
        return int(antiguedad)
    if last_run is None:
        return 14
    return min(14, max(3, (hoy - last_run).days + 2))


def results_wanted(site: str, dias: int) -> int:
    if site == "linkedin":
        return 10
    return 15 if dias <= 3 else 40


def _queries(busqueda, dic: Diccionario) -> list[str]:
    """Puestos y, si procede, su variante con el término principal de prácticas del país (`termino_principal`)."""
    termino = dic.termino_principal
    out: list[str] = []
    for puesto in busqueda.puestos:
        out.append(puesto)
        if busqueda.combinar_practicas and busqueda.tipo != "empleo" and termino:
            out.append(f"{termino} {puesto}")
    return out


def _clave(c: Consulta) -> tuple:
    """Dos consultas con la misma clave dan los mismos resultados en ese sitio."""
    return norm_text(c.query), norm_text(c.location or ""), c.is_remote, c.country_indeed


def _unir(grupos: list[list[Consulta]], tope: int | None) -> dict[tuple, Consulta]:
    """Elige una consulta por clave (gana la primera). Si no caben en `tope`, las reparte por turnos entre
    búsquedas; los duplicados se saltan sin gastar hueco, así la que se recorta en una búsqueda la cubre otra."""
    orden = [c for g in grupos for c in g]
    if tope is not None and len({_clave(c) for c in orden}) > tope:
        orden = [c for turno in zip_longest(*grupos) for c in turno if c is not None]
    elegidas: dict[tuple, Consulta] = {}
    for c in orden:
        if _clave(c) not in elegidas and (tope is None or len(elegidas) < tope):
            elegidas[_clave(c)] = c
    return elegidas


def build_consultas(perfil: Perfil, dics: dict[str, Diccionario], dias_por_busqueda: dict[str, int],
                    sweep: bool = False) -> tuple[dict[str, list[Consulta]], list[str]]:
    activos = [s for s in SITIOS if getattr(perfil.fuentes, s)]
    grupos: dict[str, dict[str, list[Consulta]]] = {s: {} for s in activos}   # sitio -> búsqueda -> consultas
    for b in perfil.busquedas:
        dic = dics[b.pais]
        dias = dias_por_busqueda.get(b.id, 14)
        for query in _queries(b, dic):
            for ciudad in b.ciudades:
                remoto = norm_text(ciudad) in _REMOTO
                info = None if remoto else ciudad_info(dic, ciudad)
                for site in activos:
                    if site == "glassdoor" and b.pais != "es":
                        continue
                    loc = dic.nombre_pais if remoto else info.jobspy.get(site, ciudad)
                    grupos[site].setdefault(b.id, []).append(Consulta(
                        site=site, busqueda_id=b.id, query=query, location=loc,
                        country_indeed=dic.country_indeed, is_remote=remoto,
                        hours_old=dias * 24, results_wanted=results_wanted(site, dias)))
    topes = {"indeed": MAX_CONSULTAS_INDEED, "glassdoor": None if sweep else MAX_CONSULTAS_GLASSDOOR}
    por_site: dict[str, list[Consulta]] = {}
    avisos: list[str] = []
    repetidas: dict[tuple, set] = {}   # (ganadora, perdedora, días, días) -> claves
    for site in activos:
        lista = list(grupos[site].values())
        elegidas = _unir(lista, topes.get(site))
        por_site[site] = [c for g in lista for c in g if elegidas.get(_clave(c)) is c]
        for c in (c for g in lista for c in g):
            w = elegidas.get(_clave(c))
            if w is not None and w.busqueda_id != c.busqueda_id and w.hours_old != c.hours_old:
                par = (w.busqueda_id, c.busqueda_id, w.hours_old // 24, c.hours_old // 24)
                repetidas.setdefault(par, set()).add((site, _clave(c)))
        unicas = {_clave(c) for g in lista for c in g}
        if site == "indeed" and len(unicas) > len(elegidas):
            pierden = []
            for bid, g in grupos[site].items():
                propias = {_clave(c) for c in g}
                fuera = len(propias - elegidas.keys())
                if fuera:
                    pierden.append(f"«{bid}» pierde {fuera} de {len(propias)}")
            avisos.append(f"Indeed: {len(unicas)} consultas superan el máximo de {MAX_CONSULTAS_INDEED}; "
                          f"se repartieron entre las búsquedas y quedan fuera {len(unicas) - len(elegidas)}: "
                          + ", ".join(pierden) + ".")
    for (gana, pierde, d_gana, d_pierde), claves in repetidas.items():
        avisos.append(f"«{pierde}» repite {len(claves)} consulta(s) de «{gana}» con otra antigüedad "
                      f"({d_gana} y {d_pierde} días); se usa la de «{gana}». Si quieres otra ventana, "
                      "cambia el puesto o la ciudad en una de las dos.")
    return por_site, avisos
