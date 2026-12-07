"""
Fuentes directas: páginas de empleo de empresas (Greenhouse, Lever, Recruitee,
Personio, Teamtailor, Workday, SmartRecruiters, Amazon), generalizadas por país y perfil.
"""

from __future__ import annotations

import datetime as dt
import html
import math
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup

from jobagent.diccionarios import Diccionario, ciudad_info, terms_regex
from jobagent.filtros import ReglasFiltro
from jobagent.perfil import Busqueda, Empresa, FiltrosWeb

TIMEOUT = 20                 # segundos por petición
RETRIES = 2                  # reintentos ante 429/5xx/timeout
DELAY = 1.0                  # pausa entre peticiones (educado con los servidores)
STALE_DAYS = 60              # más antigua que esto -> puede estar cerrada
MAX_PAGES = 10               # tope de paginación por fuente (evita bucles infinitos)
USER_AGENT = "Mozilla/5.0 (Macintosh) personal-job-search/1.0"

NUNCA = re.compile(r"(?!x)x")
PHD_RE = re.compile(r"\bphd\b|doctora", re.I)
REMOTE_RE = re.compile(r"remote|remoto|teletrabajo|anywhere", re.I)
MULTI_RE = re.compile(r"^\s*\d+\s+(locations|ubicaciones|localizaciones)", re.I)

_ZONAS_VALIDAS = {"ciudad", "remoto_pais", "remoto", "desconocida"}
_AMAZON_PAISES = {"es": "ESP", "mx": "MEX", "us": "USA"}


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def html_to_text(raw: str) -> str:
    if not raw:
        return ""
    raw = html.unescape(raw)  # Greenhouse manda el HTML escapado
    return re.sub(r"\s+", " ", BeautifulSoup(raw, "html.parser").get_text(" ")).strip()


@dataclass
class Job:
    source: str
    company: str
    title: str
    url: str
    location: str = ""
    posted: Optional[str] = None       # ISO YYYY-MM-DD si se conoce
    description: str = ""
    schedule: str = ""                 # full-time / part-time si la fuente lo dice
    flags: dict[str, Any] = field(default_factory=dict)


@dataclass
class RelevanciaWeb:
    """Patrones compilados para clasificar y filtrar ofertas de webs de empresas."""
    destacado: re.Pattern
    relacionado: re.Pattern
    practicas: re.Pattern
    senior: re.Pattern
    excluir: re.Pattern
    ciudad: re.Pattern
    pais: re.Pattern
    fuera: re.Pattern
    tipo: str  # "practicas" | "empleo" | "ambos"


def _regex_o_override(patron_override: str | None, defecto: re.Pattern) -> re.Pattern:
    if patron_override is not None:
        return re.compile(patron_override, re.I)
    return defecto


def relevancia_para(
    busqueda: Busqueda,
    reglas: ReglasFiltro,
    dic: Diccionario,
    filtros_web: FiltrosWeb | None = None,
) -> RelevanciaWeb:
    """Construye el `RelevanciaWeb` de una búsqueda combinando perfil, reglas, diccionario y overrides."""
    terminos_ciudad: list[str] = []
    for c in busqueda.ciudades:
        if norm(c).strip() in ("remoto", "remote"):
            continue
        info = ciudad_info(dic, c)
        terminos_ciudad.extend(info.alias)
        terminos_ciudad.extend(info.metro)

    fw = filtros_web
    return RelevanciaWeb(
        destacado=_regex_o_override(fw.destacado if fw else None, terms_regex(busqueda.puestos) or NUNCA),
        relacionado=_regex_o_override(fw.relacionado if fw else None, NUNCA),
        practicas=_regex_o_override(fw.practicas if fw else None, reglas.intern_re),
        senior=_regex_o_override(fw.senior if fw else None, reglas.senior_re),
        excluir=_regex_o_override(fw.excluir if fw else None, NUNCA),
        ciudad=_regex_o_override(fw.ciudad if fw else None, terms_regex(terminos_ciudad) or NUNCA),
        pais=_regex_o_override(fw.pais if fw else None, terms_regex(dic.pais) or NUNCA),
        fuera=_regex_o_override(fw.fuera if fw else None, terms_regex(dic.no_pais) or NUNCA),
        tipo=busqueda.tipo,
    )


def classify(job: Job, today: dt.date, rel: RelevanciaWeb) -> None:
    t, d, loc = norm(job.title), norm(job.description[:4000]), norm(job.location)
    is_intern = bool(rel.practicas.search(t))
    senior = bool(rel.senior.search(t)) and not is_intern
    ds_title = bool(rel.destacado.search(t)) and not rel.excluir.search(t)
    data_title = ds_title or bool(rel.relacionado.search(t))
    ds_desc = bool(rel.destacado.search(d))
    if rel.ciudad.search(loc):
        zone = "ciudad"
    elif rel.pais.search(rel.fuera.sub(" ", loc)) and REMOTE_RE.search(loc):   # "new mexico" no es México
        zone = "remoto_pais"
    elif rel.pais.search(rel.fuera.sub(" ", loc)):
        zone = "pais"
    elif REMOTE_RE.search(loc):
        zone = "fuera" if rel.fuera.search(loc) else "remoto"   # "US - Remote" no sirve
    elif not loc.strip() or MULTI_RE.search(loc):
        zone = "desconocida"   # Workday dice "2 Locations": no descartar
    else:
        zone = "fuera"
    age = None
    if job.posted:
        try:
            age = (today - dt.date.fromisoformat(job.posted[:10])).days
        except ValueError:
            age = None
    job.flags.update(
        intern=is_intern, senior=senior, ds_title=ds_title, ds=ds_title or (data_title and ds_desc),
        phd=bool(PHD_RE.search(t)),
        data=data_title, zone=zone, age_days=age,
        stale=age is not None and age > STALE_DAYS,
        full_time="full" in norm(job.schedule) or "completa" in norm(job.schedule),
    )


def short_loc(loc: str, limit: int = 70, ciudad_re: re.Pattern = NUNCA) -> str:
    if not loc:
        return "ubicación ¿?"
    if len(loc) <= limit:
        return loc
    # listas larguísimas de sedes (Seedtag): mostrar la ciudad si está, y cuántas más
    parts = [p.strip() for p in loc.split(",") if p.strip()]
    mad = [p for p in parts if ciudad_re.search(norm(p))]
    return (", ".join(mad) if mad else parts[0]) + " (+ otras sedes)"


def relevance(job: Job) -> str:
    """'ds_intern' (lo que buscas) > 'data_intern' > 'ds' > 'otra'."""
    f = job.flags
    if f.get("zone") == "fuera":
        return "otra"
    if f.get("intern") and f.get("ds"):
        return "ds_intern"
    if f.get("intern") and f.get("data"):
        return "data_intern"
    if f.get("ds_title") and not f.get("senior"):   # sin prácticas: solo si el título es de DS
        return "ds"
    return "otra"


def es_relevante(job: Job, rel: RelevanciaWeb) -> bool:
    """Indica si una oferta ya clasificada cumple el tipo y la zona de `rel`."""
    f = job.flags
    if f.get("zone") not in _ZONAS_VALIDAS:
        return False
    es_practicas = relevance(job) in ("ds_intern", "data_intern")
    es_empleo = bool(f.get("data") and not f.get("senior") and not f.get("intern"))
    if rel.tipo == "practicas":
        return es_practicas
    if rel.tipo == "empleo":
        return es_empleo
    return es_practicas or es_empleo


# ---------------------------------------------------------------------------
# HTTP robusto
# ---------------------------------------------------------------------------
class FetchError(Exception):
    pass


class Http:
    def __init__(self) -> None:
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "es-ES,es;q=0.9,en;q=0.8"})
        self.calls = 0

    def request(self, method: str, url: str, expect: str = "json", **kw: Any) -> Any:
        last = ""
        for attempt in range(RETRIES + 1):
            if self.calls:
                time.sleep(DELAY)
            self.calls += 1
            try:
                r = self.s.request(method, url, timeout=TIMEOUT, **kw)
            except requests.RequestException as exc:
                last = f"sin conexión ({type(exc).__name__})"
                time.sleep(2 * (attempt + 1))
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}"
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code == 404:
                raise FetchError("HTTP 404 (no existe: identificador mal o empresa cambió de sistema)")
            if r.status_code in (401, 403):
                raise FetchError(f"HTTP {r.status_code} (bloqueado o requiere sesión)")
            if r.status_code >= 400:
                raise FetchError(f"HTTP {r.status_code}")
            if expect == "json":
                try:
                    return r.json()
                except ValueError:
                    ctype = r.headers.get("content-type", "")
                    raise FetchError(f"no devolvió JSON ({ctype or 'tipo desconocido'}; ¿captcha o cambio de web?)")
            return r.text
        raise FetchError(last or "falló tras reintentos")

    def get(self, url: str, expect: str = "json", **kw: Any) -> Any:
        return self.request("GET", url, expect, **kw)

    def post(self, url: str, expect: str = "json", **kw: Any) -> Any:
        return self.request("POST", url, expect, **kw)


def iso_or_none(value: Any) -> Optional[str]:
    """Convierte fechas variadas a YYYY-MM-DD. Devuelve None si no se entiende."""
    if value is None or value == "" or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, (int, float)):  # epoch en ms o s
        ts = value / 1000 if value > 1e11 else value
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).date().isoformat()
    s = str(value).strip()
    if s.lower() in ("nan", "nat", "none"):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d",
                "%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%B %d, %Y", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else None


def workday_posted(text: str, today: dt.date) -> Optional[str]:
    t = norm(text)
    if "today" in t or "hoy" in t:
        return today.isoformat()
    if "yesterday" in t or "ayer" in t:
        return (today - dt.timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*(days|dias)", t)
    if m:
        return (today - dt.timedelta(days=int(m.group(1)))).isoformat()
    return None


# ---------------------------------------------------------------------------
# Adaptadores por plataforma
# ---------------------------------------------------------------------------
def fetch_greenhouse(http: Http, src: dict, today: dt.date) -> list[Job]:
    data, errors = None, []
    for token in src["tokens"]:
        for host in ("boards-api.greenhouse.io", "boards-api.eu.greenhouse.io"):
            try:
                data = http.get(f"https://{host}/v1/boards/{token}/jobs", params={"content": "true"})
                src["_used"] = f"token={token}"
                break
            except FetchError as exc:
                errors.append(f"{token}@{host.split('.')[1]}: {exc}")
        if data is not None:
            break
    if data is None:
        raise FetchError(" | ".join(errors))
    if not src.get("verified"):  # confirmar que el tablero es de esa empresa y no de otra con el mismo nombre
        try:
            meta = http.get(f"https://{host}/v1/boards/{token}")
            src["_used"] += f" (tablero: {meta.get('name', '¿?')})"
        except FetchError:
            pass
    jobs = []
    for j in data.get("jobs", []):
        jobs.append(Job(
            source=src["id"], company=src["company"], title=j.get("title", "").strip(),
            url=j.get("absolute_url", ""), location=(j.get("location") or {}).get("name", ""),
            posted=iso_or_none(j.get("first_published") or j.get("updated_at")),
            description=html_to_text(j.get("content", ""))))
    return jobs


def fetch_lever(http: Http, src: dict, today: dt.date) -> list[Job]:
    data, errors = None, []
    for host in ("api.lever.co", "api.eu.lever.co"):
        try:
            data = http.get(f"https://{host}/v0/postings/{src['token']}", params={"mode": "json"})
            if isinstance(data, list):
                break
            errors.append(f"{host}: respuesta inesperada")
            data = None
        except FetchError as exc:
            errors.append(f"{host}: {exc}")
    if data is None:
        raise FetchError(" | ".join(errors))
    jobs = []
    for p in data:
        cat = p.get("categories") or {}
        locs = cat.get("allLocations") or [cat.get("location") or ""]
        jobs.append(Job(
            source=src["id"], company=src["company"], title=(p.get("text") or "").strip(),
            url=p.get("hostedUrl", ""), location=", ".join(l for l in locs if l),
            posted=iso_or_none(p.get("createdAt")), description=(p.get("descriptionPlain") or "")[:4000],
            schedule=cat.get("commitment") or ""))
    return jobs


def fetch_recruitee(http: Http, src: dict, today: dt.date) -> list[Job]:
    data = http.get(f"https://{src['token']}.recruitee.com/api/offers/")
    jobs = []
    for o in data.get("offers", []):
        loc = o.get("location") or ", ".join(x for x in (o.get("city"), o.get("country")) if x)
        jobs.append(Job(
            source=src["id"], company=src["company"], title=(o.get("title") or "").strip(),
            url=o.get("careers_url") or "", location=loc, posted=iso_or_none(o.get("published_at")),
            description=html_to_text(o.get("description") or "")[:4000],
            schedule=o.get("employment_type_code") or ""))
    return jobs


def fetch_personio(http: Http, src: dict, today: dt.date) -> list[Job]:
    text, errors, used = None, [], ""
    for tld in ("de", "com"):
        try:
            used = f"https://{src['token']}.jobs.personio.{tld}"
            text = http.get(f"{used}/xml", expect="text", params={"language": "en"})
            if "<position" in text or "<workzag-jobs" in text:
                break
            errors.append(f".{tld}: respuesta sin ofertas reconocibles")
            text = None
        except FetchError as exc:
            errors.append(f".{tld}: {exc}")
    if text is None:
        raise FetchError(" | ".join(errors))
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise FetchError(f"XML inválido: {exc}")
    jobs = []
    for p in root.iter("position"):
        get = lambda tag: (p.findtext(tag) or "").strip()
        offices = [get("office")] + [o.text.strip() for o in p.findall("./additionalOffices/office") if o.text]
        desc = " ".join(html_to_text(v.text or "") for v in p.findall("./jobDescriptions/jobDescription/value"))
        jobs.append(Job(
            source=src["id"], company=src["company"], title=get("name"),
            url=f"{used}/job/{get('id')}", location=", ".join(o for o in offices if o),
            posted=iso_or_none(get("createdAt")), description=desc,
            schedule=f"{get('schedule')} {get('employmentType')}".strip()))
    return jobs


def fetch_teamtailor(http: Http, src: dict, today: dt.date) -> list[Job]:
    text = http.get(f"{src['url'].rstrip('/')}/jobs.rss", expect="text")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise FetchError("el RSS no es XML válido (¿no es Teamtailor o cambió?)")
    jobs = []
    for item in root.iter("item"):
        loc_parts = []
        for child in item.iter():
            tag = child.tag.split("}")[-1].lower()
            if tag in ("city", "location", "locations", "country") and child.text and child.text.strip():
                loc_parts.append(child.text.strip())
        jobs.append(Job(
            source=src["id"], company=src["company"], title=(item.findtext("title") or "").strip(),
            url=(item.findtext("link") or "").strip(), location=", ".join(dict.fromkeys(loc_parts)),
            posted=iso_or_none(item.findtext("pubDate")),
            description=html_to_text(item.findtext("description") or "")))
    return jobs


def fetch_workday(http: Http, src: dict, today: dt.date) -> list[Job]:
    site, errors = None, []
    for cand in src["sites"]:  # el nombre del portal no siempre es obvio: se prueba cada uno
        try:
            http.post(f"https://{src['host']}/wday/cxs/{src['tenant']}/{cand}/jobs",
                      json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""},
                      headers={"Content-Type": "application/json", "Accept": "application/json"})
            site = cand
            break
        except FetchError as exc:
            errors.append(f"{cand}: {exc}")
    if site is None:
        raise FetchError(" | ".join(errors))
    src["_used"] = f"portal={site}"
    api = f"https://{src['host']}/wday/cxs/{src['tenant']}/{site}/jobs"
    terms = src["_consultas"]   # Iván (Hito 5): consultas: [data, beca, intern, prácticas] en su perfil
    found: dict[str, Job] = {}
    for term in terms:
        offset, total = 0, None
        for _ in range(MAX_PAGES):
            data = http.post(api, json={"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term},
                             headers={"Content-Type": "application/json", "Accept": "application/json"})
            posts = data.get("jobPostings") or []
            for p in posts:
                path = p.get("externalPath", "")
                if not path or path in found:
                    continue
                found[path] = Job(
                    source=src["id"], company=src["company"], title=(p.get("title") or "").strip(),
                    url=f"https://{src['host']}/{site}{path}", location=p.get("locationsText", ""),
                    posted=workday_posted(p.get("postedOn", ""), today),
                    flags={"detail": f"https://{src['host']}/wday/cxs/{src['tenant']}/{site}{path}"})
            offset += 20
            if total is None:            # Workday solo da "total" en la 1.ª página
                total = data.get("total") or 0
            if not posts or len(posts) < 20 or (total and offset >= total):
                break
    return list(found.values())


def fetch_smartrecruiters(http: Http, src: dict, today: dt.date) -> list[Job]:
    pais = src.get("_pais") or "es"
    jobs, vistos = [], set()
    for q in src["_consultas"]:   # Iván (Hito 5): consultas: [data] en su perfil (producción usaba q="data")
        offset = 0
        for _ in range(MAX_PAGES):
            data = http.get(f"https://api.smartrecruiters.com/v1/companies/{src['token']}/postings",
                            params={"q": q, "country": pais, "limit": 100, "offset": offset})
            content = data.get("content") or []
            for p in content:
                if p.get("id") in vistos:   # la misma oferta en dos consultas
                    continue
                vistos.add(p.get("id"))
                loc = p.get("location") or {}
                loc_txt = ", ".join(x for x in (loc.get("city"), loc.get("country"),
                                                 "remote" if loc.get("remote") else "") if x)
                jobs.append(Job(
                    source=src["id"], company=src["company"], title=(p.get("name") or "").strip(),
                    url=f"https://jobs.smartrecruiters.com/{src['token']}/{p.get('id')}", location=loc_txt,
                    posted=iso_or_none(p.get("releasedDate")),
                    schedule=((p.get("typeOfEmployment") or {}).get("label") or ""),
                    flags={"detail": f"https://api.smartrecruiters.com/v1/companies/{src['token']}/postings/{p.get('id')}"}))
            offset += 100
            if not content or offset >= (data.get("totalFound") or 0):
                break
    return jobs


def fetch_amazon(http: Http, src: dict, today: dt.date) -> list[Job]:
    pais = src.get("_pais") or "es"
    country_code = _AMAZON_PAISES.get(pais, "ESP")
    queries = src["_consultas"]   # Iván (Hito 5): consultas: [data, scientist, intern] en su perfil
    found: dict[str, Job] = {}
    for query in queries:
        offset = 0
        for _ in range(MAX_PAGES):
            data = http.get("https://www.amazon.jobs/en/search.json", params={
                "base_query": query, "normalized_country_code[]": country_code,
                "result_limit": 100, "offset": offset, "sort": "recent"})
            items = data.get("jobs") or []
            for j in items:
                path = j.get("job_path", "")
                if not path or path in found:
                    continue
                found[path] = Job(
                    source=src["id"], company=src["company"], title=(j.get("title") or "").strip(),
                    url=urljoin("https://www.amazon.jobs", path),
                    location=j.get("normalized_location") or j.get("location") or "",
                    posted=iso_or_none(j.get("posted_date")),
                    description=html_to_text(" ".join(
                        j.get(k) or "" for k in ("description", "basic_qualifications", "preferred_qualifications"))
                        or j.get("description_short") or ""))
            offset += 100
            if not items or offset >= (data.get("hits") or 0):
                break
    return list(found.values())


FETCHERS: dict[str, Callable[[Http, dict, dt.date], list[Job]]] = {
    "greenhouse": fetch_greenhouse, "personio": fetch_personio, "teamtailor": fetch_teamtailor,
    "workday": fetch_workday, "smartrecruiters": fetch_smartrecruiters, "amazon": fetch_amazon,
    "lever": fetch_lever, "recruitee": fetch_recruitee,
}


def enrich(http: Http, job: Job) -> None:
    """Descarga la descripción completa cuando el listado no la trae (Workday, SmartRecruiters)."""
    url = job.flags.get("detail")
    if not url or len(job.description) >= 300:
        return
    try:
        data = http.get(url)
    except FetchError:
        return
    if "/wday/cxs/" in url:
        info = data.get("jobPostingInfo") or {}
        job.description = html_to_text(info.get("jobDescription") or "") or job.description
        job.schedule = job.schedule or info.get("timeType") or ""
    else:  # SmartRecruiters
        sections = ((data.get("jobAd") or {}).get("sections") or {}).values()
        text = " ".join(html_to_text((sec or {}).get("text") or "") for sec in sections)
        job.description = text.strip() or job.description


def _consultas_para(empresa: Empresa, pais: str, busquedas: list[tuple[Busqueda, RelevanciaWeb]]) -> tuple[str, ...]:
    """Las consultas de la empresa o, si no trae, los puestos de las búsquedas de su país (Workday, Amazon, SmartRecruiters)."""
    if empresa.consultas:
        return tuple(empresa.consultas)
    return tuple(dict.fromkeys(p for b, _ in busquedas if b.pais == pais for p in b.puestos))


def descargar(empresa: Empresa, busquedas: list[tuple[Busqueda, RelevanciaWeb]], http: Http,
              today: dt.date) -> list[Job]:
    """Ofertas de una empresa, sin filtrar (lo usan `collect` y `--check`). Lanza si la web falla."""
    pais = empresa.pais or (busquedas[0][0].pais if busquedas else "es")
    src = empresa.fuente()
    src["_pais"] = pais
    src["_consultas"] = _consultas_para(empresa, pais, busquedas)
    return FETCHERS[src["kind"]](http, src, today)


def collect(
    empresas: list[Empresa],
    busquedas: list[tuple[Busqueda, RelevanciaWeb]],
    log: Callable[[str], None] = print,
    today: Optional[dt.date] = None,
    http: Optional[Http] = None,
) -> pd.DataFrame:
    """
    Descarga las ofertas de `empresas` y devuelve un DataFrame con las relevantes
    para las `busquedas` del mismo país, con descripción completa.
    Nunca lanza excepciones por una fuente rota.
    """
    hoy = today or dt.date.today()
    cliente = http or Http()
    rows: list[dict[str, Any]] = []
    ok = 0
    for empresa in empresas:
        pais = empresa.pais or (busquedas[0][0].pais if busquedas else "es")
        try:
            jobs = descargar(empresa, busquedas, cliente, hoy)
            ok += 1
        except Exception as exc:  # una web rota no debe parar el agente
            log(f"Webs de empresas: {empresa.company} falló ({str(exc)[:100]})")
            continue

        busquedas_pais = [(b, rel) for b, rel in busquedas if b.pais == pais]
        for j in jobs:
            for b, rel in busquedas_pais:
                classify(j, hoy, rel)
                if es_relevante(j, rel):
                    enrich(cliente, j)
                    rows.append({
                        "id": None,
                        "site": f"web:{j.source}",
                        "title": j.title,
                        "company": j.company,
                        "job_url": j.url,
                        "location": j.location,
                        "description": j.description,
                        "date_posted": j.posted or "",
                        "job_type": j.schedule,
                        "company_industry": "",
                        "search_query": "web de la empresa",
                        "busqueda_id": b.id,
                    })
                    break
    log(f"Webs de empresas: {ok}/{len(empresas)} respondieron; {len(rows)} ofertas relevantes.")
    return pd.DataFrame(rows) if rows else pd.DataFrame()
