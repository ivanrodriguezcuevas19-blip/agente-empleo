"""Filtros parametrizados por búsqueda y país: prefiltro sin Gemini, senioridad, orden y unión de fuentes."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable

import pandas as pd

from jobagent.almacen import clean_str, normalize_url
from jobagent.diccionarios import Diccionario, ciudad_info, norm_text, terms_regex
from jobagent.perfil import Busqueda

PREFILTER_MIN_DESC = 300   # con descripciones cortas o vacías no se descarta nada
_NUNCA = re.compile(r"(?!x)x")   # no casa con nada

def _norm(text: str) -> str:
    """Idéntico a `_norm` de agent.py: NFKD, sin marcas combinantes, minúsculas (sin tocar espacios)."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


_HOURS_WEEK = re.compile(
    r"\b([2-6]\d)\s*(?:h|hrs?|horas|hours)\b\.?\s*(?:/\s*|a la |por |per |a |de trabajo )?(?:semana|semanales|week|weekly)"
    r"|jornada (?:completa )?de ([2-6]\d)\s*(?:h|horas)\b", re.I)
_PART_TIME_HINT = re.compile(
    r"media jornada|part[- ]?time|jornada parcial|tiempo parcial|jornada reducida|flexible hours|horario flexible|"
    r"\b(1\d|2\d|30)\s*(?:-|–|a|to)?\s*\d{0,2}\s*(?:h|hrs?|horas|hours)\b", re.I)


@dataclass
class ReglasFiltro:
    intern_re: re.Pattern
    senior_re: re.Pattern
    regular_job_re: re.Pattern
    horas_max: int | None = None
    exigir_practicas: bool = False
    rank_res: list[re.Pattern] = field(default_factory=list)
    senior_excepcion_re: re.Pattern = _NUNCA
    rank_normalizar: list[bool] = field(default_factory=list)   # False: regex del perfil, sobre el título original
    senior_normalizar: bool = True   # False: regex `senior` del perfil, sobre el título original (agent.py:419)


def _compilar(patron: str) -> re.Pattern:
    return re.compile(patron, re.IGNORECASE)


def reglas_para(busqueda: Busqueda, dic: Diccionario, filtros: dict[str, str] | None = None) -> ReglasFiltro:
    """Reglas de una búsqueda. `filtros` (regex del perfil) sobrescribe: intern, senior, regular_job, rank_1, rank_2."""
    filtros = filtros or {}
    extra = [] if busqueda.palabras_practicas == "auto" else list(busqueda.palabras_practicas)
    intern = _compilar(filtros["intern"]) if "intern" in filtros else (
        terms_regex(dic.practicas + extra) or _NUNCA)
    senior = _compilar(filtros["senior"]) if "senior" in filtros else (
        terms_regex(dic.seniority + list(busqueda.excluir)) or _NUNCA)
    regular = _compilar(filtros["regular_job"]) if "regular_job" in filtros else (
        _compilar("|".join(f"(?:{p})" for p in dic.regular_job)) if dic.regular_job else _NUNCA)

    exc = filtros.get("senior_excepcion", dic.excepcion_senior)
    excepcion = _compilar(exc) if exc else _NUNCA

    rank: list[re.Pattern] = []
    if busqueda.puestos:
        rank.append(terms_regex([busqueda.puestos[0]]) or _NUNCA)
    if busqueda.tipo != "empleo":
        rank.append(intern)
    normalizar = [True] * len(rank)
    for i, clave in enumerate(("rank_1", "rank_2")):
        if clave in filtros:
            patron = _compilar(filtros[clave])
            if i < len(rank):
                rank[i], normalizar[i] = patron, False
            else:
                rank.append(patron)
                normalizar.append(False)
    return ReglasFiltro(intern_re=intern, senior_re=senior, regular_job_re=regular,
                        horas_max=busqueda.horas_max_semana,
                        exigir_practicas=busqueda.tipo == "practicas", rank_res=rank,
                        senior_excepcion_re=excepcion, rank_normalizar=normalizar,
                        senior_normalizar="senior" not in filtros)


def prefilter_reason(title: str, description: str, reglas: ReglasFiltro) -> str | None:
    """Motivo para descartar SIN llamar a Gemini, o None. Conservador: exige pruebas en el texto."""
    desc = _norm(description)
    if len(desc) < PREFILTER_MIN_DESC:
        return None
    if reglas.horas_max is not None:
        hours = [int(a or b) for a, b in _HOURS_WEEK.findall(desc)]
        if hours and min(hours) > reglas.horas_max and not _PART_TIME_HINT.search(desc):
            return f"jornada de {min(hours)} h/semana en la descripción"
    if reglas.exigir_practicas:
        text = _norm(title) + " " + desc
        if not reglas.intern_re.search(text) and reglas.regular_job_re.search(desc):
            return "no menciona prácticas y pide experiencia o contrato fijo"
    return None


def looks_senior(title: str, reglas: ReglasFiltro) -> bool:
    # La excepción se evalúa sobre el título original y por subcadena, igual que agent.py:417.
    if reglas.senior_excepcion_re.search(title):
        return False
    # El regex del diccionario va sin tildes; el del perfil, sobre el título original, como SENIOR_TITLE_PATTERN.
    return bool(reglas.senior_re.search(_norm(title) if reglas.senior_normalizar else title))


def title_rank(title: str, reglas: ReglasFiltro) -> int:
    """Orden de evaluación: con cuota limitada se evalúan primero las mejores (el primer patrón pesa más)."""
    # Los regex del perfil van sobre el título original (como agent.py:638); los del diccionario, sin tildes.
    norm = _norm(title)
    flags = reglas.rank_normalizar or [True] * len(reglas.rank_res)
    n = len(reglas.rank_res)
    return sum(2 ** (n - 1 - i) for i, r in enumerate(reglas.rank_res)
               if r.search(norm if flags[i] else title))


def _dedup(df: pd.DataFrame, col: str) -> pd.DataFrame:
    """Quita duplicados de `col`: sobrevive la primera fila tal cual, con la descripción más larga del grupo."""
    df = df.reset_index(drop=True)
    largas = df["description"].map(lambda d: len(clean_str(d)))
    mejor = df.loc[largas.sort_values(ascending=False, kind="stable").index].drop_duplicates(col)
    primera = df.drop_duplicates(col).copy()
    primera["description"] = primera[col].map(mejor.set_index(col)["description"])
    return primera


def merge_sources(*frames: pd.DataFrame, rank: Callable[[str, str], int]) -> pd.DataFrame:
    """Une fuentes, quita duplicados (misma URL o mismo puesto+empresa) y ordena por `rank(title, busqueda_id)`.

    Mismo orden que agent.py: filas con URL (sin duplicados), luego las sin URL, dedup por puesto+empresa y
    orden estable por rank. Entre duplicados la fila primera se conserva literal (busqueda_id, pending_tries,
    queued_at...) y solo toma la descripción más larga.
    """
    frames = [f for f in frames if f is not None and not f.empty]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    if "description" not in df.columns:
        df["description"] = ""
    if "busqueda_id" not in df.columns:
        df["busqueda_id"] = ""
    df["normalized_url"] = df["job_url"].map(lambda u: normalize_url(clean_str(u)))
    df["_key"] = (df["title"].map(lambda t: clean_str(t).lower()) + "|"
                  + df["company"].map(lambda c: clean_str(c).lower()))
    no_url = df["normalized_url"] == ""
    df = pd.concat([_dedup(df[~no_url], "normalized_url"), df[no_url]])
    df = _dedup(df, "_key")
    df["_rank"] = [rank(clean_str(t), clean_str(b)) for t, b in zip(df["title"], df["busqueda_id"])]
    df = df.sort_values("_rank", ascending=False, kind="stable")
    return df.drop(columns=["_key", "_rank"]).reset_index(drop=True)


def _term_in(text: str, terms: list[str]) -> bool:
    pat = terms_regex(terms)
    return bool(pat and pat.search(text))


def _contiene(text: str, terms: list[str]) -> bool:
    """Subcadena (sin límites de palabra), como los regex `_OTHER_CITY` del original."""
    return any(norm_text(t) in text for t in terms if norm_text(t))


def otra_ciudad(location: str, ciudad: str, dic: Diccionario) -> bool:
    """agent.py:1125: la ubicación nombra otra ciudad (`excluir`) y no menciona la ciudad pedida ni 'remot'."""
    info = ciudad_info(dic, ciudad)
    loc = _norm(clean_str(location))
    return _contiene(loc, info.excluir) and not _contiene(loc, info.alias + ["remot"])


def location_ok(location: object, pais: str, ciudad: str, dic: Diccionario,
                is_remote: bool = False) -> tuple[bool, bool]:
    """(es del país del diccionario, es de la ciudad pedida o remoto si se pidió remoto). `pais` es informativo."""
    loc = norm_text(location) if _present(location) else ""
    remote = bool(is_remote) if _present(is_remote) else False
    info = ciudad_info(dic, ciudad)
    wanted = norm_text(ciudad)
    in_country = _term_in(loc, dic.pais) and not _term_in(loc, dic.no_pais)
    if wanted in ("remoto", "remote"):
        return in_country, in_country and (remote or "remot" in loc)
    return in_country, bool(in_country and _term_in(loc, info.alias) and not _contiene(loc, info.excluir))


def metro_ok(location: object, pais: str, ciudad: str, dic: Diccionario) -> bool:
    """País correcto y (ciudad pedida o su zona metropolitana)."""
    in_country, in_city = location_ok(location, pais, ciudad, dic)
    if not in_country:
        return False
    if in_city:
        return True
    info = ciudad_info(dic, ciudad)
    loc = norm_text(location)
    return _term_in(loc, info.metro) and not _contiene(loc, info.excluir)


def _present(v: object) -> bool:
    if v is None:
        return False
    try:
        if pd.isna(v):
            return False
    except (TypeError, ValueError):
        pass
    return str(v).strip().lower() not in ("", "nan", "none", "nat")


def fuera_de_pais(location: object, dic: Diccionario) -> bool:
    """La ubicación nombra otro país (`no_pais`), ningún término del país (`pais`) y no es remota (R25).

    Como `otra_ciudad` (agent.py:1125): solo se corrige a Gemini con una prueba explícita en el texto.
    """
    loc = norm_text(location) if _present(location) else ""
    if not loc or "remot" in loc:
        return False
    return _term_in(loc, dic.no_pais) and not _term_in(loc, dic.pais)
