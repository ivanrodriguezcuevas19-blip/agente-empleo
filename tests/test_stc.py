"""Pruebas de jobagent.fuentes.stc (índice de Spanish Top Tech Companies) sin red."""

import datetime as dt
import json
import os
import re
import time
from pathlib import Path

import pytest
import requests

from jobagent.fuentes import empresas as pc, stc
from jobagent.prioridad import salario_mensual

TODAY = dt.date.today()
RECENT = (TODAY - dt.timedelta(days=10)).isoformat() + "T00:00:00Z"

# Regex literales de producción (probe_careers.py:81-98) para Madrid / prácticas
REL_MADRID = pc.RelevanciaWeb(
    destacado=re.compile(
        r"data scien|ciencia de datos|cientific\w* de datos|machine learning|\bml\b|applied scien"
        r"|research scien|modelo\w* predictiv|predictive model|deep learning|\bquant",
        re.I,
    ),
    relacionado=re.compile(
        r"\bdata\b(?!\s*cent)|\bdatos\b|analytics|business intelligence|\bbi\b|\bai\b|\bia\b"
        r"|inteligencia artificial|big data|analista de datos",
        re.I,
    ),
    practicas=re.compile(
        r"\bintern\b|internship|practicas|becari|\bbeca\b|\bbecas\b|trainee|graduate program"
        r"|graduate programme|\bstudent\b|estudiante|working student",
        re.I,
    ),
    senior=re.compile(r"\b(senior|sr|lead|manager|head|director|principal|staff|vp|expert|experto|experta)\b", re.I),
    excluir=re.compile(r"data\s*cent", re.I),
    ciudad=re.compile(r"madrid|boadilla|pozuelo|alcobendas|las rozas|tres cantos|getafe", re.I),
    pais=re.compile(r"spain|espana|\bes\b|\besp\b|barcelona|valencia|sevilla|bilbao|malaga", re.I),
    fuera=re.compile(
        r"\b(us|usa|united states|canada|uk|united kingdom|india|brazil|brasil|mexico|latam|apac"
        r"|germany|france|portugal|poland|netherlands)\b",
        re.I,
    ),
    tipo="practicas",
)


def job(**kw):
    base = {
        "id": "x", "company": "Co", "slug": "co", "tier": "C", "title": "t", "url": "https://x/1",
        "ats": "greenhouse", "location": "Madrid, Spain", "location_classes": ["spain"],
        "workplace": None, "department": None, "posted_at": RECENT, "salary": None,
        "roles": [], "seniority": None, "years": None, "regions": ["MD"], "keywords": [],
    }
    base.update(kw)
    return base


# Casos reales del índice del 30/11/2026 (campos tal como los da find_jobs)
REAL = {
    "mckinsey": job(
        company="McKinsey", title="Data Scientist Intern - QuantumBlack, AI by McKinsey",
        url="https://www.mckinsey.com/careers/search-jobs/jobs/datascientistintern-quantumblackaibymckinsey-111767",
        posted_at=None, seen=(TODAY - dt.timedelta(days=5)).isoformat(), roles=["data-scientist"],
        seniority="intern", keywords=["python", "machine-learning", "llm", "statistics"],
    ),
    "allianz": job(
        company="Allianz", title="Operations Data Analyst Intern (AI & Automation)",
        url="https://careers.allianz.com/global/en/job/107845", workplace="hybrid", roles=["data-analyst"],
        seniority="intern", keywords=["python", "sql", "machine-learning"],
    ),
    "hpe": job(
        company="HPE", title="AI and Data Intern", url="https://careers.hpe.com/us/en/job/1218829",
        location="Las Rozas, Madrid, 28232; Las Rozas, Madrid, Spain", seniority="intern",
        keywords=["python", "machine-learning", "deep-learning"],
    ),
    "pg": job(
        company="Procter & Gamble", title="Data Engineer Internship (m/f/x)", location="MADRID GENERAL OFFICE",
        url="https://pg.wd5.myworkdayjobs.com/1000/job/MADRID-GENERAL-OFFICE/Data-Engineer-Internship_R000154644",
        seniority="intern", roles=["software-engineer"],
        salary={"min": 1200, "max": 1200, "currency": "EUR", "period": "month", "source": "description"},
    ),
    "airbus": job(
        company="Airbus",
        title="#Discover I 2027-2028 Health Management and Predictive Analytics Engineer Internship",
        location="Getafe Area", url="https://ag.wd3.myworkdayjobs.com/Airbus/job/Getafe-Area/x", seniority="intern",
    ),
    # descartes
    "senior": job(company="Cabify", title="Senior Backend Engineer", url="https://gh/cabify/1", seniority="senior"),
    "bcn": job(
        company="Glovo", title="Data Analyst Intern", url="https://sr/glovo/1", location="Barcelona, es",
        regions=["CT"], seniority="intern",
    ),
    "marketing": job(
        company="Globant", title="Digital Marketing Strategist Trainee - Madrid", url="https://globant/1",
        seniority="intern", keywords=["machine-learning", "seo"],
    ),
    "old": job(
        company="SDG Group", title="Convenio en Prácticas (remuneradas) - Data Analyst",
        url="https://careers.sdggroup.com/jobs/2332363", posted_at="2023-01-05T10:03:02.000Z",
        roles=["data-analyst"], seniority="intern",
    ),
    "remote_es": job(
        company="RemoteCo", title="Machine Learning Intern", url="https://lever/r/1",
        location="Remote - Spain", regions=[], location_classes=["remote-spain"], seniority="intern",
    ),
    "remote_eu": job(
        company="EuroCo", title="Machine Learning Intern", url="https://lever/e/1",
        location="Remote - Europe", regions=[], location_classes=["remote-europe"], seniority="intern",
    ),
    "remote_global_ml": job(
        company="Infor", title="Science Intern", url="https://careers.infor.com/en/postings/1",
        location="Remote", regions=[], location_classes=["remote-global"], seniority="intern",
        keywords=["python", "machine-learning", "pytorch", "statistics"],
    ),
    "revolut_po": job(
        company="Revolut", title="Internship Programme 2027: Product Owner (Technical)",
        url="https://revolut/1", location="Barcelona, Spain; Madrid, Spain; Remote, Spain",
        location_classes=["spain", "remote-spain"], seniority="intern", roles=["product-manager"],
    ),
}


def index_of(*jobs):
    return {"version": 1, "generated_at": TODAY.isoformat() + "T02:30:31Z", "boards": {}, "jobs": list(jobs)}


@pytest.mark.parametrize("key,why", [
    ("mckinsey", None), ("allianz", None), ("hpe", None), ("pg", None), ("airbus", None), ("remote_es", None),
    ("senior", "no son prácticas"), ("bcn", "fuera de Madrid"), ("marketing", "no es de datos/IA"),
    ("old", "muy antigua"), ("remote_eu", "fuera de Madrid"), ("remote_global_ml", None), ("revolut_po", "no es de datos/IA"),
])
def test_relevance_on_real_postings(key, why):
    j = stc.to_probe_job(REAL[key], TODAY, REL_MADRID)
    assert stc.is_relevant(REAL[key], j, TODAY, REL_MADRID) == why


def test_relevance_garbage_fields():
    bad = job(title=None, url=None, regions=None, location_classes=None, keywords=None, roles=None)
    j = stc.to_probe_job(bad, TODAY, REL_MADRID)
    assert stc.is_relevant(bad, j, TODAY, REL_MADRID) == "incompleta"


def test_salary_fields_and_agent_conversion():
    f = stc.salary_fields(REAL["pg"])
    assert f == {"min_amount": 1200, "max_amount": 1200, "currency": "EUR", "interval": "monthly"}
    assert round(salario_mensual(None, f, "EUR")) == 1200
    year = stc.salary_fields(job(salary={"min": 31388, "max": 31388, "currency": "EUR", "period": "year"}))
    assert round(salario_mensual(None, year, "EUR")) == 2616
    assert stc.salary_fields(job(salary={"min": 5, "currency": "EUR", "period": "lifetime"})) == {}
    assert stc.salary_fields(job(salary="mucho")) == {}


# ---------------- descarga y copia de respaldo ----------------
class Resp:
    def __init__(self, code=200, body=None, raise_json=False):
        self.status_code, self._body, self._raise = code, body, raise_json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        if self._raise:
            raise ValueError("no json")
        return self._body


class Sess:
    def __init__(self, resp):
        self.resp = resp

    def get(self, url, **kw):
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


@pytest.fixture
def cache(tmp_path):
    return tmp_path / "stc_cache.json"


def test_download_ok_writes_cache(cache):
    idx = index_of(REAL["mckinsey"])
    assert stc.download_index(cache, lambda m: None, Sess(Resp(body=idx))) == idx
    assert json.loads(cache.read_text())["jobs"][0]["company"] == "McKinsey"


def test_download_fails_uses_fresh_cache(cache):
    cache.write_text(json.dumps(index_of(REAL["hpe"])))
    logs = []
    idx = stc.download_index(cache, logs.append, Sess(requests.ConnectionError("caído")))
    assert idx["jobs"][0]["company"] == "HPE" and "copia" in logs[0]


def test_download_fails_with_stale_cache(cache):
    cache.write_text(json.dumps(index_of(REAL["hpe"])))
    old = time.time() - (stc.CACHE_MAX_AGE_H + 1) * 3600
    os.utime(cache, (old, old))
    logs = []
    assert stc.download_index(cache, logs.append, Sess(Resp(code=503))) is None and "no disponible" in logs[0]


@pytest.mark.parametrize("resp", [
    Resp(body={"jobs": "no es lista"}), Resp(body=[1, 2]), Resp(raise_json=True), Resp(code=404),
])
def test_download_bad_payload_no_cache(cache, resp):
    assert stc.download_index(cache, lambda m: None, Sess(resp)) is None
    assert not cache.exists()


# ---------------- descripción de la página ----------------
def test_description_jobposting_in_graph():
    ld = {
        "@context": "https://schema.org",
        "@graph": [
            {"@type": "Organization", "name": "X"},
            {
                "@type": ["JobPosting"],
                "title": "DS Intern",
                "description": (
                    "&lt;p&gt;Trabajarás en modelos de <b>machine learning</b> para predecir la demanda, "
                    "con Python, SQL y despliegue en la nube junto al equipo de datos.&lt;/p&gt;"
                ),
            },
        ],
    }
    page = f'<script type="application/ld+json">{json.dumps(ld)}</script>'
    d = stc.description_from_page(page)
    assert d.startswith("Trabajarás en modelos de machine learning") and "<" not in d


def test_description_og_fallback_and_short_ignored():
    og = (
        '<meta content="Buscamos estudiante de máster para el equipo de Data Science: modelos predictivos, '
        'Python y visualización. Jornada de 25 horas." property="og:description">'
    )
    assert "25 horas" in stc.description_from_page(og)
    assert stc.description_from_page('<meta property="og:description" content="Careers at X">') == ""
    assert stc.description_from_page('<script type="application/ld+json">{roto</script>') == ""


def test_enrich_cap_and_errors(monkeypatch):
    monkeypatch.setattr(stc, "DETAIL_DELAY", 0)
    long_desc = "Descripción larga del puesto de prácticas en ciencia de datos con Python y modelos. " * 2
    pages = {"https://a": Resp(), "https://b": requests.Timeout(), "https://c": Resp(code=404)}

    class S:
        def get(self, url, **kw):
            r = pages[url]
            if isinstance(r, Exception):
                raise r
            r.text = f'<meta property="og:description" content="{long_desc}">'
            return r

    jobs = [stc.to_probe_job(job(url=u), TODAY, REL_MADRID) for u in ("https://a", "https://b", "https://c")]
    assert stc.enrich(jobs, S(), cap=2) == 2
    assert jobs[0].description.startswith("Descripción larga") and "Descripción" not in jobs[2].description


# ---------------- extremo a extremo para el agente ----------------
def test_collect_for_agent_filters_new_only(monkeypatch, tmp_path):
    monkeypatch.setattr(stc, "enrich", lambda jobs, session, cap=30: 0)
    idx = index_of(*REAL.values(), REAL["mckinsey"], "basura", None)          # duplicado y entradas rotas
    seen_urls = {REAL["allianz"]["url"]}
    df = stc.collect(
        REL_MADRID,
        tmp_path / "stc_cache.json",
        is_new=lambda url, t, c: url not in seen_urls,
        busqueda_id="madrid",
        log=lambda m: None,
        today=TODAY,
        index=idx,
    )
    rows = df.to_dict("records")
    companies = sorted(r["company"] for r in rows)
    assert companies == ["Airbus", "HPE", "Infor", "McKinsey", "Procter & Gamble", "RemoteCo"]
    first = rows[0]
    assert first["company"] == "McKinsey"                                       # DS primero
    pg = next(r for r in rows if r["company"] == "Procter & Gamble")
    assert pg["interval"] == "monthly" and pg["min_amount"] == 1200
    assert "Sin descripción en el índice" in pg["description"]
    assert all(r["site"] == "web:stc" for r in rows)


def test_collect_for_agent_never_raises(monkeypatch, tmp_path):
    cache_path = tmp_path / "stc_cache.json"
    monkeypatch.setattr(
        stc, "download_index", lambda cp, log, session=None: (_ for _ in ()).throw(RuntimeError("x"))
    )
    logs = []
    df = stc.collect(REL_MADRID, cache_path, is_new=lambda u, t, c: True, busqueda_id="madrid", log=logs.append)
    assert df.empty and "error inesperado" in logs[0]
    monkeypatch.setattr(stc, "download_index", lambda cp, log, session=None: None)
    assert stc.collect(
        REL_MADRID, cache_path, is_new=lambda u, t, c: True, busqueda_id="madrid", log=lambda m: None
    ).empty


def test_real_index_subset_selection():
    """106 ofertas reales del índice (30/11): solo pasan las prácticas de datos/IA en Madrid o remoto."""
    idx = json.loads((Path(__file__).parent / "fixtures" / "stc" / "jobs_real_subset.json").read_text(encoding="utf-8"))
    today = dt.date(2026, 11, 30)
    kept = {
        (j["company"], j["title"])
        for j in idx["jobs"]
        if stc.is_relevant(j, stc.to_probe_job(j, today, REL_MADRID), today, REL_MADRID) is None
    }
    titles = " | ".join(t for _, t in kept)
    for must in (
        "Data Scientist Intern - QuantumBlack", "Data Engineer Internship", "Beca Talentum - AI engineer",
        "Science Intern", "Predictive Analytics",
    ):
        assert must in titles, must
    for never in (
        "Product Owner", "Account Manager", "Software Dev Engineer Intern", "AI Data Analyst Intern",
        "Growth Marketing", "Becario/a DevOps", "Machine Learning Intern/Co-op",
    ):
        assert never not in titles, never


def test_collect_devuelve_dataframe_con_busqueda_id(monkeypatch, tmp_path):
    monkeypatch.setattr(stc, "enrich", lambda jobs, session, cap=30: 0)
    idx = index_of(REAL["mckinsey"])
    df = stc.collect(
        REL_MADRID,
        tmp_path / "stc_cache.json",
        is_new=lambda u, t, c: True,
        busqueda_id="ds-madrid",
        log=lambda m: None,
        today=TODAY,
        index=idx,
    )
    assert len(df) == 1
    assert df.iloc[0]["busqueda_id"] == "ds-madrid"
    assert df.iloc[0]["site"] == "web:stc"
