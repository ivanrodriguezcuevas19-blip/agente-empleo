"""
Fuente de ofertas: índice abierto de Spanish Top Tech Companies.

https://spanishtoptechcompanies.com/api/v1/jobs.json reúne cada día las ofertas abiertas en
España de cientos de empresas, leídas de sus portales (Greenhouse, Workday, SuccessFactors...).
Datos con licencia CC BY-SA 4.0: "Spanish Top Tech Companies" (github.com/pugarte7/spanish-top-tech-companies).

El agente descarga el archivo una vez por ejecución (una sola petición), filtra en local las
prácticas de datos/IA en Madrid (o remoto desde España), y solo para las que el agente no ha
visto todavía descarga la página de la oferta para sacar la descripción (el índice no la trae).
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd
import requests

from jobagent.fuentes import empresas as pc

JOBS_URL = "https://spanishtoptechcompanies.com/api/v1/jobs.json"
CACHE_MAX_AGE_H = 72          # si la descarga falla, usa la copia de los últimos 3 días
MAX_AGE_DAYS = 180            # ofertas "abiertas" desde hace más de 6 meses: casi siempre fantasmas
MAX_DETAIL_FETCHES = 30       # descripciones por ejecución (solo ofertas nuevas y relevantes)
DETAIL_DELAY = 1.0
TIMEOUT = 60
CREDIT = "Spanish Top Tech Companies (CC BY-SA 4.0)"
USER_AGENT = "Mozilla/5.0 (Macintosh) personal-job-search/1.0 (+uso personal, una descarga al día)"


# ---------------------------------------------------------------------------
# Descarga con copia de respaldo
# ---------------------------------------------------------------------------
def _valid(index: Any) -> bool:
    return isinstance(index, dict) and isinstance(index.get("jobs"), list) and isinstance(index.get("generated_at"), str)


def download_index(
    cache_path: Path,
    log: Callable[[str], None] = print,
    session: Optional[requests.Session] = None,
) -> Optional[dict]:
    """Descarga el índice JSON de STC y lo guarda en caché; si falla, usa la copia si es reciente."""
    session = session or requests.Session()
    try:
        r = session.get(JOBS_URL, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        r.raise_for_status()
        index = r.json()
        if not _valid(index):
            raise ValueError("formato inesperado")
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache_path)
        return index
    except Exception as exc:
        try:
            age_h = (time.time() - cache_path.stat().st_mtime) / 3600
            if age_h <= CACHE_MAX_AGE_H:
                index = json.loads(cache_path.read_text(encoding="utf-8"))
                if _valid(index):
                    log(f"{CREDIT}: descarga fallida ({str(exc)[:80]}); uso la copia de hace {age_h:.0f} h.")
                    return index
        except (OSError, ValueError):
            pass
        log(f"{CREDIT}: no disponible hoy ({str(exc)[:100]}).")
        return None


# ---------------------------------------------------------------------------
# Filtro local
# ---------------------------------------------------------------------------
# remoto desde España o desde cualquier sitio sí; "remote-europe" suele pedir residir en otro país europeo
REMOTE_OK = {"remote-spain", "remote-global"}
ML_KEYWORDS = {
    "machine-learning", "deep-learning", "pytorch", "tensorflow", "statistics", "nlp",
    "computer-vision", "llm", "mlops", "data-science", "scikit-learn", "forecasting",
}


def _when(job: dict) -> Optional[dt.date]:
    for k in ("posted_at", "seen", "first_seen"):
        iso = pc.iso_or_none(job.get(k))
        if iso:
            try:
                return dt.date.fromisoformat(iso)
            except ValueError:
                continue
    return None


def to_probe_job(job: dict, today: dt.date, rel: pc.RelevanciaWeb) -> pc.Job:
    """Adapta una oferta del índice al Job de empresas para reutilizar su clasificador."""
    keywords = " ".join(str(k).replace("-", " ") for k in (job.get("keywords") or []))
    when = _when(job)
    location = str(job.get("location") or "").strip()
    if "MD" in (job.get("regions") or []) and not rel.ciudad.search(pc.norm(location)):
        location = f"{location}, Madrid".strip(", ")      # p. ej. "MADRID GENERAL OFFICE" ya vale; "Getafe Area" también
    j = pc.Job(
        source="stc",
        company=str(job.get("company") or "¿?").strip(),
        title=str(job.get("title") or "").strip(),
        url=str(job.get("url") or "").strip(),
        location=location,
        posted=when.isoformat() if when else None,
        description=keywords,
        schedule=str(job.get("workplace") or ""),
    )
    pc.classify(j, today, rel)
    return j


def is_relevant(job: dict, j: pc.Job, today: dt.date, rel: pc.RelevanciaWeb) -> Optional[str]:
    """None si sirve; si no, el motivo del descarte (para el resumen)."""
    if not j.title or not j.url.startswith("http"):
        return "incompleta"
    regions = set(job.get("regions") or [])
    classes = set(job.get("location_classes") or [])
    in_madrid = "MD" in regions or bool(rel.ciudad.search(pc.norm(j.location)))
    if not in_madrid and not (classes & REMOTE_OK):
        return "fuera de Madrid"
    intern = job.get("seniority") == "intern" or j.flags.get("intern")
    if not intern:
        return "no son prácticas"
    roles = set(job.get("roles") or [])
    data_role = bool(roles & {"data-scientist", "data-analyst"})
    # título sin rol claro ("Science Intern") pero palabras clave de ML: también cuenta
    ml_kw = len(set(job.get("keywords") or []) & ML_KEYWORDS)
    ml_by_keywords = ml_kw >= 2 and not (roles - {"data-scientist", "data-analyst", "software-engineer"})
    if not (data_role or ml_by_keywords or pc.relevance(j) in ("ds_intern", "data_intern")):
        return "no es de datos/IA"
    when = _when(job)
    if when and (today - when).days > MAX_AGE_DAYS:
        return "muy antigua"
    return None


# ---------------------------------------------------------------------------
# Descripción desde la página de la oferta (JSON-LD JobPosting > og:description)
# ---------------------------------------------------------------------------
LD_RE = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.S | re.I)
META_RES = [
    re.compile(r'<meta[^>]+(?:property|name)=["\'](?:og:)?description["\'][^>]+content=["\'](.*?)["\']', re.I | re.S),
    re.compile(r'<meta[^>]+content=["\'](.*?)["\'][^>]+(?:property|name)=["\'](?:og:)?description["\']', re.I | re.S),
]


def description_from_page(page: str) -> str:
    """Extrae la descripción de la oferta desde JSON-LD JobPosting o meta og:description."""
    for raw in LD_RE.findall(page):
        try:
            data = json.loads(raw.strip())
        except ValueError:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                t = node.get("@type")
                types = set(t) if isinstance(t, list) else {t}
                if "JobPosting" in types and isinstance(node.get("description"), str):
                    text = pc.html_to_text(node["description"])
                    if len(text) > 80:
                        return text[:8000]
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
    for rx in META_RES:
        for m in rx.finditer(page):
            text = re.sub(r"\s+", " ", html.unescape(m.group(1))).strip()
            if len(text) > 80:
                return text
    return ""


def enrich(jobs: list[pc.Job], session: requests.Session, cap: int = MAX_DETAIL_FETCHES) -> int:
    """Descarga la página de cada oferta nueva hasta `cap` para completar su descripción."""
    done = 0
    for j in jobs:
        if done >= cap:
            break
        try:
            time.sleep(DETAIL_DELAY)
            r = session.get(j.url, timeout=20, headers={"User-Agent": USER_AGENT})
            done += 1
            if r.status_code < 400:
                desc = description_from_page(r.text)
                if desc:
                    j.description = desc
        except requests.RequestException:
            done += 1
    return done


def salary_fields(job: dict) -> dict[str, Any]:
    """Salario publicado -> columnas de JobSpy (min_amount, max_amount, currency, interval)."""
    s = job.get("salary")
    if not isinstance(s, dict):
        return {}
    interval = {"year": "yearly", "month": "monthly", "hour": "hourly", "week": "weekly", "day": "daily"}.get(
        str(s.get("period", "")).lower())
    if not interval:
        return {}
    return {
        "min_amount": s.get("min"),
        "max_amount": s.get("max"),
        "currency": str(s.get("currency") or "").upper(),
        "interval": interval,
    }


# ---------------------------------------------------------------------------
# Para el pipeline del agente
# ---------------------------------------------------------------------------
def collect(
    rel: pc.RelevanciaWeb,
    cache_path: Path,
    is_new: Callable[[str, str, str], bool],
    busqueda_id: str,
    log: Callable[[str], None] = print,
    today: Optional[dt.date] = None,
    index: Optional[dict] = None,
    session: Optional[requests.Session] = None,
) -> pd.DataFrame:
    """
    Devuelve un DataFrame con las filas listas para el agente (mismas columnas que JobSpy + busqueda_id).
    is_new(url, title, company) evita descargar la descripción de ofertas ya evaluadas. Nunca lanza excepciones.
    """
    try:
        session = session or requests.Session()
        index = index if index is not None else download_index(cache_path, log, session)
        if not index:
            return pd.DataFrame()
        today = today or dt.date.today()
        drops: dict[str, int] = {}
        keep: list[tuple[dict, pc.Job]] = []
        seen_urls: set[str] = set()
        for job in index["jobs"]:
            if not isinstance(job, dict):
                continue
            j = to_probe_job(job, today, rel)
            why = is_relevant(job, j, today, rel)
            if why:
                drops[why] = drops.get(why, 0) + 1
                continue
            if j.url in seen_urls:
                continue
            seen_urls.add(j.url)
            keep.append((job, j))
        new = [(job, j) for job, j in keep if is_new is None or is_new(j.url, j.title, j.company)]
        # primero las de DS, luego el resto: si se agota el tope de descripciones, que sea en las menos útiles
        new.sort(key=lambda p: (pc.relevance(p[1]) != "ds_intern",))
        n = enrich([j for _, j in new], session)
        log(
            f"{CREDIT}: {len(index['jobs'])} ofertas en el índice ({index['generated_at'][:10]}); "
            f"{len(keep)} prácticas de datos/IA en Madrid, {len(new)} nuevas para ti; "
            f"descripciones consultadas: {n}."
        )
        rows = []
        for job, j in new:
            rows.append({
                "id": None,
                "site": "web:stc",
                "title": j.title,
                "company": j.company,
                "job_url": j.url,
                "location": j.location,
                "description": (
                    j.description if len(j.description) > 80 else
                    f"(Sin descripción en el índice; palabras clave: {j.description or 'ninguna'}. "
                    f"Modalidad: {job.get('workplace') or 'no indicada'}.)"
                ),
                "date_posted": j.posted or "",
                "job_type": "",
                "company_industry": "",
                "search_query": "Spanish Top Tech Companies",
                "busqueda_id": busqueda_id,
                **salary_fields(job),
            })
        return pd.DataFrame(rows)
    except Exception as exc:  # nunca tumbar el agente por esta fuente extra
        log(f"{CREDIT}: error inesperado ({exc}); la salto hoy.")
        return pd.DataFrame()
