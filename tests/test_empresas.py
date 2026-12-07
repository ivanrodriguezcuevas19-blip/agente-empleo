"""Pruebas sin red para jobagent.fuentes.empresas: se sustituye requests por respuestas falsas."""
from __future__ import annotations

import datetime as dt
import json
import re

import pytest
import requests

from jobagent.diccionarios import load_diccionario
from jobagent.filtros import reglas_para
from jobagent.fuentes import empresas as emp
from jobagent.perfil import Busqueda, Empresa, FiltrosWeb

TODAY = dt.date(2026, 11, 25)

# Regex literales de producción (probe_careers.py:81-96)
_DS_PAT = (
    r"data scien|ciencia de datos|cientific\w* de datos|machine learning|\bml\b|applied scien"
    r"|research scien|modelo\w* predictiv|predictive model|deep learning|\bquant"
)
_DATA_PAT = (
    r"\bdata\b(?!\s*cent)|\bdatos\b|analytics|business intelligence|\bbi\b|\bai\b|\bia\b"
    r"|inteligencia artificial|big data|analista de datos"
)
_INTERN_PAT = (
    r"\bintern\b|internship|practicas|becari|\bbeca\b|\bbecas\b|trainee|graduate program"
    r"|graduate programme|\bstudent\b|estudiante|working student"
)
_SENIOR_PAT = r"\b(senior|sr|lead|manager|head|director|principal|staff|vp|expert|experto|experta)\b"
_DATACENTER_PAT = r"data\s*cent"
_MADRID_PAT = r"madrid|boadilla|pozuelo|alcobendas|las rozas|tres cantos|getafe"
_SPAIN_PAT = r"spain|espana|\bes\b|\besp\b|barcelona|valencia|sevilla|bilbao|malaga"
_FOREIGN_PAT = (
    r"\b(us|usa|united states|canada|uk|united kingdom|india|brazil|brasil|mexico|latam|apac"
    r"|germany|france|portugal|poland|netherlands)\b"
)

REL_PRODUCCION = emp.RelevanciaWeb(
    destacado=re.compile(_DS_PAT, re.I),
    relacionado=re.compile(_DATA_PAT, re.I),
    practicas=re.compile(_INTERN_PAT, re.I),
    senior=re.compile(_SENIOR_PAT, re.I),
    excluir=re.compile(_DATACENTER_PAT, re.I),
    ciudad=re.compile(_MADRID_PAT, re.I),
    pais=re.compile(_SPAIN_PAT, re.I),
    fuera=re.compile(_FOREIGN_PAT, re.I),
    tipo="practicas",
)

WORKDAY_PROD = ("data", "beca", "intern", "prácticas")   # consultas de producción (probe_careers.py:407)


class FakeResp:
    def __init__(self, status=200, body="", ctype="application/json"):
        self.status_code, self._body, self.headers = status, body, {"content-type": ctype}
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


@pytest.fixture
def router(monkeypatch):
    routes, calls = {}, []
    monkeypatch.setattr(emp, "DELAY", 0)
    monkeypatch.setattr(emp.time, "sleep", lambda *_: None)

    def fake(self, method, url, timeout=None, params=None, json=None, headers=None, **kw):
        calls.append((method, url, params, json))
        for frag, handler in routes.items():
            if frag in url:
                r = handler(method, url, params, json) if callable(handler) else handler
                if isinstance(r, Exception):
                    raise r
                return r
        return FakeResp(404, "not found", "text/html")

    monkeypatch.setattr(requests.Session, "request", fake)
    return routes, calls


def gh(jobs):
    return FakeResp(200, {"jobs": [{"title": t, "absolute_url": u, "location": {"name": "Madrid"},
                                    "first_published": "2026-11-20T00:00:00Z", "content": ""} for t, u in jobs]})


# ---------------- filtros ----------------
@pytest.mark.parametrize("title,loc,rel", [
    ("Data Scientist Intern", "Madrid, Spain", "ds_intern"),
    ("Prácticas Ciencia de Datos", "Madrid", "ds_intern"),
    ("Becario/a Machine Learning", "Alcobendas", "ds_intern"),
    ("Data Analyst Internship", "Barcelona, ES", "data_intern"),
    ("Senior Data Scientist", "Madrid", "otra"),
    ("Data Scientist", "Madrid", "ds"),
    ("Data Scientist Intern", "London, UK", "otra"),
    ("Data Scientist Intern", "2 Locations", "ds_intern"),      # Workday multi-sede
    ("Data Scientist - Early Stage Startup", "Madrid", "ds"),   # 'stage' ya no es prácticas
    ("Marketing Intern", "Madrid", "otra"),
    ("Product Manager Intern", "Madrid", "otra"),
    ("Applied Scientist Intern", "Madrid, M, ESP", "ds_intern"),
])
def test_relevance(title, loc, rel):
    j = emp.Job("x", "Co", title, "u", location=loc)
    emp.classify(j, TODAY, REL_PRODUCCION)
    assert emp.relevance(j) == rel


def test_ds_by_description():
    j = emp.Job("x", "Co", "Data Intern", "u", location="Madrid", description="Trabajarás con machine learning")
    emp.classify(j, TODAY, REL_PRODUCCION)
    assert emp.relevance(j) == "ds_intern"


@pytest.mark.parametrize("raw,iso", [
    ("2026-11-20T10:00:00-05:00", "2026-11-20"), ("2026-11-20T10:00:00.123+00:00", "2026-11-20"),
    ("Thu, 19 Nov 2026 09:00:00 +0100", "2026-11-19"), ("November 20, 2026", "2026-11-20"),
    (1763600000000, "2025-11-20"), (float("nan"), None), ("nan", None), ("", None), (None, None),
    ("basura", None), ("2026-11-20", "2026-11-20"),
])
def test_dates(raw, iso):
    assert emp.iso_or_none(raw) == iso


@pytest.mark.parametrize("txt,iso", [
    ("Posted Today", "2026-11-25"), ("Posted Yesterday", "2026-11-24"),
    ("Posted 5 Days Ago", "2026-11-20"), ("Posted 30+ Days Ago", "2026-10-26"),
    ("Publicado hace 3 días", "2026-11-22"), ("", None),
])
def test_workday_dates(txt, iso):
    assert emp.workday_posted(txt, TODAY) == iso


def test_stale_flag():
    j = emp.Job("x", "Co", "Data Scientist Intern", "u", location="Madrid", posted="2026-08-01")
    emp.classify(j, TODAY, REL_PRODUCCION)
    assert j.flags["stale"] and j.flags["age_days"] == 116


# ---------------- adaptadores ----------------
def test_greenhouse_eu_fallback_and_html(router):
    routes, _ = router
    routes["boards-api.greenhouse.io"] = FakeResp(404, "nf", "text/html")
    routes["boards-api.eu.greenhouse.io"] = FakeResp(200, {"jobs": [{
        "title": " Data Science Intern ", "absolute_url": "https://g/1", "location": None,
        "first_published": "2026-11-20T10:00:00-05:00", "content": "&lt;p&gt;Python &amp; ML&lt;/p&gt;"}]})
    jobs = emp.fetch_greenhouse(emp.Http(), {"id": "g", "company": "G", "tokens": ["t"], "verified": True}, TODAY)
    assert jobs[0].title == "Data Science Intern" and jobs[0].location == ""
    assert jobs[0].description == "Python & ML" and jobs[0].posted == "2026-11-20"


def test_greenhouse_both_fail(router):
    with pytest.raises(emp.FetchError, match="404"):
        emp.fetch_greenhouse(emp.Http(), {"id": "g", "company": "G", "tokens": ["t"], "verified": True}, TODAY)


def test_html_instead_of_json(router):
    routes, _ = router
    routes["greenhouse"] = FakeResp(200, "<html>captcha</html>", "text/html")
    with pytest.raises(emp.FetchError, match="no devolvió JSON"):
        emp.fetch_greenhouse(emp.Http(), {"id": "g", "company": "G", "tokens": ["t"], "verified": True}, TODAY)


def test_retry_then_ok(router):
    routes, calls = router
    seq = iter([FakeResp(429), requests.Timeout(), FakeResp(200, {"jobs": []})])
    routes["boards-api.greenhouse.io"] = lambda *a: next(seq)
    assert emp.fetch_greenhouse(emp.Http(), {"id": "g", "company": "G", "tokens": ["t"], "verified": True}, TODAY) == []
    assert len(calls) == 3


def test_retry_exhausted(router):
    routes, _ = router
    routes["greenhouse"] = FakeResp(503)
    with pytest.raises(emp.FetchError, match="503"):
        emp.fetch_greenhouse(emp.Http(), {"id": "g", "company": "G", "tokens": ["t"], "verified": True}, TODAY)


PERSONIO_XML = """<?xml version="1.0" encoding="UTF-8"?><workzag-jobs>
<position><id>42</id><office>Madrid</office><additionalOffices><office>Remote</office></additionalOffices>
<name>Prácticas Data Science</name><schedule>part-time</schedule><employmentType>intern</employmentType>
<createdAt>2026-11-02T08:00:00+00:00</createdAt>
<jobDescriptions><jobDescription><name>Tasks</name><value><![CDATA[<p>Modelos predictivos</p>]]></value></jobDescription></jobDescriptions>
</position></workzag-jobs>"""


def test_personio_de_empty_com_ok(router):
    routes, _ = router
    routes["jobs.personio.de"] = FakeResp(200, "<html>landing</html>", "text/html")
    routes["jobs.personio.com"] = FakeResp(200, PERSONIO_XML, "text/xml")
    jobs = emp.fetch_personio(emp.Http(), {"id": "p", "company": "P", "token": "acme"}, TODAY)
    j = jobs[0]
    assert j.url == "https://acme.jobs.personio.com/job/42" and j.location == "Madrid, Remote"
    assert "Modelos predictivos" in j.description and "part-time" in j.schedule


def test_personio_zero_positions(router):
    routes, _ = router
    routes["jobs.personio.de"] = FakeResp(200, "<workzag-jobs/>", "text/xml")
    assert emp.fetch_personio(emp.Http(), {"id": "p", "company": "P", "token": "acme"}, TODAY) == []


def test_personio_bad_xml(router):
    routes, _ = router
    routes["jobs.personio.de"] = FakeResp(200, "<position><broken>", "text/xml")
    with pytest.raises(emp.FetchError, match="XML"):
        emp.fetch_personio(emp.Http(), {"id": "p", "company": "P", "token": "acme"}, TODAY)


def test_teamtailor_namespaced(router):
    routes, _ = router
    routes["jobs.rss"] = FakeResp(200, """<rss xmlns:tt="https://teamtailor.com/locations"><channel>
      <item><title>Data Scientist Intern</title><link>https://x/jobs/1</link>
      <pubDate>Thu, 19 Nov 2026 09:00:00 +0100</pubDate><description>&lt;p&gt;ML&lt;/p&gt;</description>
      <tt:locations><tt:location><tt:city>Madrid</tt:city><tt:country>Spain</tt:country></tt:location></tt:locations>
      </item></channel></rss>""", "application/rss+xml")
    j = emp.fetch_teamtailor(emp.Http(), {"id": "t", "company": "T", "url": "https://x/"}, TODAY)[0]
    assert j.location == "Madrid, Spain" and j.posted == "2026-11-19" and j.description == "ML"


def test_workday_pagination_total_only_first_page(router):
    routes, calls = router
    def wd(method, url, params, body):
        assert method == "POST"
        off = body["offset"]
        if body["searchText"] != "data" or body["limit"] == 1:
            return FakeResp(200, {"total": 0, "jobPostings": []})
        page = [{"title": f"Job {off+i}", "externalPath": f"/job/{off+i}", "locationsText": "Madrid",
                 "postedOn": "Posted 2 Days Ago"} for i in range(20 if off < 40 else 5)]
        return FakeResp(200, {"total": 45 if off == 0 else 0, "jobPostings": page})
    routes["/wday/cxs/"] = wd
    src = {"id": "w", "company": "W", "host": "h.wd3.myworkdayjobs.com", "tenant": "t", "sites": ["S"], "_consultas": WORKDAY_PROD}
    jobs = emp.fetch_workday(emp.Http(), src, TODAY)
    assert len(jobs) == 45 and jobs[0].url == "https://h.wd3.myworkdayjobs.com/S/job/0"
    assert sum(1 for c in calls if c[3]["searchText"] == "data") == 3  # no sigue más allá


def test_workday_dedupe_across_terms(router):
    routes, _ = router
    routes["/wday/cxs/"] = FakeResp(200, {"total": 1, "jobPostings": [
        {"title": "Beca Data", "externalPath": "/job/1", "locationsText": "Madrid", "postedOn": "Posted Today"}]})
    src = {"id": "w", "company": "W", "host": "h", "tenant": "t", "sites": ["S"], "_consultas": WORKDAY_PROD}
    assert len(emp.fetch_workday(emp.Http(), src, TODAY)) == 1


def test_workday_endless_api_is_capped(router):
    routes, calls = router
    n = iter(range(10**6))
    routes["/wday/cxs/"] = lambda *a: FakeResp(200, {"total": 0, "jobPostings": [
        {"title": "x", "externalPath": f"/j/{next(n)}"} for _ in range(20)]})
    src = {"id": "w", "company": "W", "host": "h", "tenant": "t", "sites": ["S"], "_consultas": WORKDAY_PROD}
    emp.fetch_workday(emp.Http(), src, TODAY)
    assert len(calls) == 1 + 4 * emp.MAX_PAGES   # 1 = comprobar el portal


def test_smartrecruiters(router):
    routes, _ = router
    routes["smartrecruiters"] = FakeResp(200, {"totalFound": 1, "content": [{
        "id": "7", "name": "Data Science Intern", "releasedDate": "2026-11-10T00:00:00.000Z",
        "location": {"city": "Madrid", "country": "es", "remote": False},
        "typeOfEmployment": {"label": "Internship"}}]})
    j = emp.fetch_smartrecruiters(emp.Http(), {"id": "s", "company": "S", "token": "DH", "_consultas": ("data",)}, TODAY)[0]
    assert j.location == "Madrid, es" and j.posted == "2026-11-10" and j.url.endswith("/DH/7")


def test_amazon(router):
    routes, _ = router
    routes["amazon.jobs"] = FakeResp(200, {"hits": 1, "jobs": [{
        "title": "Applied Scientist Intern", "job_path": "/en/jobs/1/x", "normalized_location": "Madrid, M, ESP",
        "posted_date": "November 20, 2026", "description_short": "ML"}]})
    j = emp.fetch_amazon(emp.Http(), {"id": "a", "company": "Amazon", "_consultas": ("data", "scientist", "intern")}, TODAY)[0]
    assert j.url == "https://www.amazon.jobs/en/jobs/1/x" and j.posted == "2026-11-20"


# ---------------- casos reales de la 1.ª prueba (25/11) ----------------
REAL_CASES = [
    ("Data Center Technician - 2027 Internship", "Zaragoza, Aragon, ESP", "otra"),
    ("Data Center Engineering Operations - 2027 Internship", "Zaragoza, Aragon, ESP", "otra"),
    ("Financial Analyst Intern 2027", "Madrid, Community of Madrid, ESP", "otra"),
    ("Business Intelligence Intern Spain", "Madrid, Community of Madrid, ESP", "data_intern"),
    ("DATA SCIENTIST EXPERT", "48001, BILBAO, Vizcaya", "otra"),
    ("CRM Business Analyst", "Madrid", "otra"),
    ("Strategy & Operations - Analyst", "Madrid", "otra"),
    ("Data Scientist / Engineer (Healthcare Payment Integrity)", "US - Remote", "otra"),
    ("Junior Data Scientist", "Barcelona, Spain, Madrid, Milano, Italy", "ds"),
    ("Beca Data Analytics", "Madrid, Spain", "data_intern"),
    ("Intern Data Science", "Remote", "ds_intern"),
]


@pytest.mark.parametrize("title,loc,rel", REAL_CASES)
def test_real_cases(title, loc, rel):
    j = emp.Job("x", "Co", title, "u", location=loc)
    emp.classify(j, TODAY, REL_PRODUCCION)
    assert emp.relevance(j) == rel


def test_short_loc():
    long = ", ".join(["Ouderkerk aan de Amstel", "Netherlands", "Barcelona", "Spain", "Hamburg", "London",
                      "United Kingdom", "Madrid", "Milano", "Italy", "Paris", "France"])
    assert emp.short_loc(long, ciudad_re=REL_PRODUCCION.ciudad) == "Madrid (+ otras sedes)"
    assert emp.short_loc("") == "ubicación ¿?"


def test_lever_us_404_eu_ok(router):
    routes, _ = router
    routes["api.lever.co"] = FakeResp(404, {"ok": False, "error": "Document not found"})
    routes["api.eu.lever.co"] = FakeResp(200, [{
        "text": "Data Science Intern", "hostedUrl": "https://jobs.lever.co/x/1", "createdAt": 1763600000000,
        "categories": {"location": "Madrid", "allLocations": ["Madrid", "Barcelona"], "commitment": "Internship"},
        "descriptionPlain": "ML"}])
    j = emp.fetch_lever(emp.Http(), {"id": "l", "company": "L", "token": "x"}, TODAY)[0]
    assert j.location == "Madrid, Barcelona" and j.posted == "2025-11-20" and j.schedule == "Internship"


def test_lever_unexpected_dict(router):
    routes, _ = router
    routes["lever.co"] = FakeResp(200, {"ok": False})
    with pytest.raises(emp.FetchError, match="inesperada"):
        emp.fetch_lever(emp.Http(), {"id": "l", "company": "L", "token": "x"}, TODAY)


def test_recruitee(router):
    routes, _ = router
    routes["metyisag.recruitee.com/api/offers"] = FakeResp(200, {"offers": [{
        "title": "Data & Analytics Intern - January 2027", "careers_url": "https://metyisag.recruitee.com/o/x",
        "location": "", "city": "Madrid", "country": "Spain", "published_at": "2026-11-01 10:00:00 UTC",
        "description": "<p>Machine learning</p>", "employment_type_code": "internship"}]})
    j = emp.fetch_recruitee(emp.Http(), {"id": "m", "company": "Metyis", "token": "metyisag"}, TODAY)[0]
    assert j.location == "Madrid, Spain" and j.posted == "2026-11-01"
    emp.classify(j, TODAY, REL_PRODUCCION)
    assert emp.relevance(j) == "ds_intern"   # "Data & Analytics" + ML en la descripción


def test_greenhouse_second_token_and_board_name(router):
    routes, _ = router
    def h(method, url, params, body):
        if "/boards/daznjobs/jobs" in url:
            return gh([("Data Scientist Intern", "https://d/1")])
        if url.endswith("/boards/daznjobs"):
            return FakeResp(200, {"name": "DAZN"})
        return FakeResp(404, "nf", "text/html")
    routes["greenhouse"] = h
    src = {"id": "dazn", "company": "DAZN", "kind": "greenhouse", "tokens": ["dazn", "daznjobs"], "verified": False}
    assert len(emp.fetch_greenhouse(emp.Http(), src, TODAY)) == 1
    assert src["_used"] == "token=daznjobs (tablero: DAZN)"


def test_workday_site_discovery(router):
    routes, _ = router
    def wd(method, url, params, body):
        if "/SantanderCareers/" in url:
            return FakeResp(404, "nf", "text/html")
        if "/Santander/" in url:
            return FakeResp(200, {"total": 1, "jobPostings": [
                {"title": "Beca Data Science", "externalPath": "/job/9", "locationsText": "Boadilla del Monte"}]})
        return FakeResp(500)
    routes["/wday/cxs/"] = wd
    src = {"id": "s", "company": "Santander", "host": "santander.wd3.myworkdayjobs.com", "tenant": "santander", "_consultas": WORKDAY_PROD, 
           "sites": ["SantanderCareers", "Santander", "External"]}
    jobs = emp.fetch_workday(emp.Http(), src, TODAY)
    assert jobs[0].url == "https://santander.wd3.myworkdayjobs.com/Santander/job/9" and src["_used"] == "portal=Santander"
    emp.classify(jobs[0], TODAY, REL_PRODUCCION)
    assert jobs[0].flags["zone"] == "ciudad"


def test_enrich_workday_and_smartrecruiters(router):
    routes, _ = router
    routes["/wday/cxs/t/S/job/1"] = FakeResp(200, {"jobPostingInfo": {
        "jobDescription": "<p>Modelos de <b>machine learning</b></p>", "timeType": "Part time"}})
    routes["/postings/9"] = FakeResp(200, {"jobAd": {"sections": {
        "jobDescription": {"text": "<p>Python</p>"}, "qualifications": {"text": "<p>SQL</p>"}}}})
    w = emp.Job("w", "W", "Beca Data", "u", flags={"detail": "https://h/wday/cxs/t/S/job/1"})
    s = emp.Job("s", "S", "Data Intern", "u", flags={"detail": "https://api.smartrecruiters.com/v1/companies/X/postings/9"})
    http = emp.Http()
    emp.enrich(http, w); emp.enrich(http, s)
    assert w.description == "Modelos de machine learning" and w.schedule == "Part time"
    assert s.description == "Python SQL"
    full = emp.Job("x", "X", "t", "u", description="a" * 400, flags={"detail": "https://h/wday/cxs/t/S/job/2"})
    emp.enrich(http, full)   # ya tiene descripción: no hace petición
    assert full.description == "a" * 400


def test_enrich_failure_is_silent(router):
    j = emp.Job("w", "W", "Beca Data", "u", flags={"detail": "https://h/wday/cxs/t/S/job/404"})
    emp.enrich(emp.Http(), j)
    assert j.description == ""


# ---------------- collect y generalización por país/perfil ----------------
def _busqueda_es() -> Busqueda:
    return Busqueda(id="es-1", tipo="practicas", pais="es", ciudades=["Madrid"], puestos=["data science"])


def test_collect_filters_and_survives(router):
    routes, _ = router
    routes["boards-api"] = gh([("Data Science Intern", "https://g/1"), ("Chef", "https://g/2"),
                               ("Senior Data Scientist", "https://g/3")])
    logs = []
    empresas = [
        Empresa(id="ok", company="Ok", kind="greenhouse", tokens=["ok"], verified=True, pais="es"),
        Empresa(id="rota", company="Rota", kind="lever", token="rota", verified=True, pais="es"),
    ]
    df = emp.collect(empresas, [(_busqueda_es(), REL_PRODUCCION)], log=logs.append, today=TODAY)
    assert list(df["title"]) == ["Data Science Intern"]
    assert list(df["site"]) == ["web:ok"]
    assert list(df["busqueda_id"]) == ["es-1"]
    assert any("Rota falló" in l for l in logs) and "1/2 respondieron" in logs[-1]


def test_collect_excludes_barcelona(router):
    routes, _ = router
    routes["boards-api"] = FakeResp(200, {"jobs": [
        {"title": "Data Analyst Intern", "absolute_url": "https://g/bcn", "location": {"name": "Barcelona, es"}},
        {"title": "Data Analyst Intern Madrid", "absolute_url": "https://g/mad", "location": {"name": "Madrid"}},
        {"title": "Data Science Intern", "absolute_url": "https://g/rem", "location": {"name": "Remote"}}]})
    empresas = [Empresa(id="ok", company="Ok", kind="greenhouse", tokens=["ok"], verified=True, pais="es")]
    df = emp.collect(empresas, [(_busqueda_es(), REL_PRODUCCION)], log=lambda m: None, today=TODAY)
    assert sorted(df["job_url"]) == ["https://g/mad", "https://g/rem"]


def test_perfil_mx(router):
    routes, calls = router
    dic_mx = load_diccionario("mx")
    b_mx = Busqueda(id="mx-1", tipo="empleo", pais="mx", ciudades=["Ciudad de México"], puestos=["backend developer"])
    rel_mx = emp.relevancia_para(b_mx, reglas_para(b_mx, dic_mx), dic_mx)

    routes["smartrecruiters"] = FakeResp(200, {"totalFound": 3, "content": [
        {"id": "1", "name": "Backend Developer", "releasedDate": "2026-11-20T00:00:00Z",
         "location": {"city": "Ciudad de México", "country": "CDMX", "remote": False},
         "typeOfEmployment": {"label": "Full-time"}},
        {"id": "2", "name": "Backend Developer", "releasedDate": "2026-11-20T00:00:00Z",
         "location": {"city": "Madrid", "country": "Spain", "remote": False},
         "typeOfEmployment": {"label": "Full-time"}},
        {"id": "3", "name": "Senior Backend Developer", "releasedDate": "2026-11-20T00:00:00Z",
         "location": {"city": "Ciudad de México", "country": "CDMX", "remote": False},
         "typeOfEmployment": {"label": "Full-time"}},
    ]})
    routes["amazon.jobs"] = FakeResp(200, {"hits": 0, "jobs": []})

    empresas = [
        Empresa(id="sr-mx", company="Acme MX", kind="smartrecruiters", token="AcmeMX", pais="mx"),
        Empresa(id="amz-mx", company="Amazon", kind="amazon", pais="mx"),
    ]
    df = emp.collect(empresas, [(b_mx, rel_mx)], log=lambda m: None, today=TODAY)
    assert list(df["title"]) == ["Backend Developer"]
    assert list(df["job_url"]) == ["https://jobs.smartrecruiters.com/AcmeMX/1"]
    assert list(df["busqueda_id"]) == ["mx-1"]

    sr_calls = [c for c in calls if "smartrecruiters.com" in c[1] and "/postings/" not in c[1]]
    assert sr_calls[0][2]["country"] == "mx"
    assert sr_calls[0][2]["q"] == "backend developer"   # los puestos, no el "data" de producción
    amz_calls = [c for c in calls if "amazon.jobs" in c[1]]
    assert amz_calls[0][2]["normalized_country_code[]"] == "MEX"
    assert amz_calls[0][2]["base_query"] == "backend developer"


def test_filtros_web_override():
    dic_es = load_diccionario("es")
    b_es = _busqueda_es()
    fw = FiltrosWeb(
        destacado=_DS_PAT,
        relacionado=_DATA_PAT,
        practicas=_INTERN_PAT,
        senior=_SENIOR_PAT,
        excluir=_DATACENTER_PAT,
        ciudad=_MADRID_PAT,
        pais=_SPAIN_PAT,
        fuera=_FOREIGN_PAT,
    )
    rel_fw = emp.relevancia_para(b_es, reglas_para(b_es, dic_es), dic_es, fw)
    for title, loc, expected in REAL_CASES:
        j = emp.Job("x", "Co", title, "u", location=loc)
        emp.classify(j, TODAY, rel_fw)
        assert emp.relevance(j) == expected


def test_fuente_rota_no_para_las_demas(router, monkeypatch):
    routes, _ = router
    def boom(*a):
        raise KeyError("campo")
    monkeypatch.setitem(emp.FETCHERS, "lever", boom)
    routes["boards-api"] = gh([("Data Science Intern", "https://g/1")])

    logs = []
    empresas = [
        Empresa(id="rota", company="Rota", kind="lever", token="rota", pais="es"),
        Empresa(id="ok", company="Ok", kind="greenhouse", tokens=["ok"], verified=True, pais="es"),
    ]
    df = emp.collect(empresas, [(_busqueda_es(), REL_PRODUCCION)], log=logs.append, today=TODAY)
    assert list(df["title"]) == ["Data Science Intern"]
    assert any("Rota falló" in l for l in logs) and "1/2 respondieron" in logs[-1]


def test_consultas_por_defecto_son_los_puestos_tambien_en_es():
    """Sin `consultas`, ni en España se usan las de Data Science de producción (son de Iván: van en su perfil)."""
    b = Busqueda(id="es-1", tipo="empleo", pais="es", ciudades=["Barcelona"], puestos=["backend developer"])
    e = Empresa(id="x", company="X", kind="workday", host="h", tenant="t", sites=["S"], pais="es")
    assert emp._consultas_para(e, "es", [(b, None)]) == ("backend developer",)
    e2 = Empresa(id="x", company="X", kind="workday", host="h", tenant="t", sites=["S"], pais="es", consultas=["data"])
    assert emp._consultas_para(e2, "es", [(b, None)]) == ("data",)


def test_smartrecruiters_sin_duplicados_entre_consultas(router):
    routes, calls = router
    routes["api.smartrecruiters.com"] = FakeResp(200, {"content": [{"id": "1", "name": "Backend Developer",
                                                                   "location": {"city": "Madrid"}}], "totalFound": 1})
    jobs = emp.fetch_smartrecruiters(emp.Http(), {"id": "s", "company": "S", "token": "T", "_consultas": ("a", "b")},
                                     TODAY)
    assert len(jobs) == 1
    assert [c[2]["q"] for c in calls] == ["a", "b"]


def test_mx_new_mexico_no_es_mexico():
    """`mexico` del diccionario mx encaja dentro de "New Mexico": lo de no_pais se quita antes de mirar el país."""
    dic = load_diccionario("mx")
    b = Busqueda(id="mx-1", tipo="empleo", pais="mx", ciudades=["Ciudad de México"], puestos=["backend developer"])
    rel = emp.relevancia_para(b, reglas_para(b, dic), dic)
    for loc, zona in (("Remote - New Mexico, USA", "fuera"), ("Remote, Mexico", "remoto_pais"),
                      ("Monterrey, Nuevo León, Mexico", "pais")):
        j = emp.Job(source="x", company="X", title="Backend Developer", url="u", location=loc)
        emp.classify(j, TODAY, rel)
        assert j.flags["zone"] == zona, loc
