"""Pipeline completo sin red: JobSpy falso (sys.modules), Gemini falso (client_factory) y pausas a cero.

Trasladado de tests/test_agent.py y tests/test_optim.py del agente original, más los casos nuevos del Hito 1.
"""
import datetime as dt
import re
import shutil
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from google.genai.errors import APIError

import run as run_cli
from jobagent import pipeline
from jobagent.pipeline import Opciones

RAIZ = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "fase1_mx_us.csv"
PAD = " Somos una empresa líder en el sector con sede en Madrid y un equipo internacional." * 4

PERFIL_ES = """\
nombre: Prueba
busquedas:
  - id: es-ds
    tipo: {tipo}
    pais: es
    ciudades: [Madrid]
    puestos: [data science]
    horas_max_semana: 30
fuentes: {{indeed: true, linkedin: true, glassdoor: true, stc: false, empresas: false}}
linkedin: {{max_busquedas: 4, pausa_s: 0, espera_bloqueo_s: 0}}
"""

PERFIL_ES_US = """\
nombre: Amiga
busquedas:
  - id: es-remoto
    tipo: empleo
    pais: es
    ciudades: [Madrid]
    puestos: [data scientist]
  - id: us-remoto
    tipo: empleo
    pais: us
    ciudades: [Remote]
    puestos: [data scientist]
fuentes: {indeed: true, linkedin: false, glassdoor: false, stc: false, empresas: false}
"""


def jobspy_df(site, rows, desc="Python, machine learning, modelos predictivos." + PAD):
    return pd.DataFrame([{
        "id": f"{site[:2]}-{i}-{abs(hash(u))}", "site": site, "title": t, "company": c, "job_url": u,
        "location": "Madrid", "description": desc, "date_posted": "2026-11-30", "job_type": "internship",
        "company_industry": "", "min_amount": float("nan"), "max_amount": float("nan"), "currency": "",
        "interval": ""} for i, (t, c, u) in enumerate(rows)])


def respuesta_por_defecto(title, prompt):
    ds = "data scien" in title.lower()
    return dict(match_score=85 if ds else 65, tipo="practicas", categoria="data science" if ds else "otro",
                ubicacion="ciudad", horas_semana=25, idioma="Both", idioma_oferta="es", why_it_fits="encaja",
                missing_skills=[], red_flags=[], requisito_legal=[])


def quota_error():
    return APIError(429, {"error": {"code": 429, "message": "Quota exceeded for metric: requests per day",
                                    "status": "RESOURCE_EXHAUSTED"}})


class FakeGemini:
    """Cliente falso: responde con el esquema que pide el pipeline y apunta cada evaluación correcta."""

    def __init__(self, plan, calls):
        self.plan, self.calls, self.models = plan, calls, self

    def generate_content(self, model, contents, config):
        title = re.search(r"^- Title: (.*)$", contents, re.M).group(1)
        if config.response_schema.__name__ == "CoverLetter":   # las cartas no cuentan como evaluaciones
            self.calls["cartas"].append(title)
            return SimpleNamespace(parsed=config.response_schema(letter="Carta", review_notes=[]), text=None)
        if self.plan["interrumpir"]:
            raise KeyboardInterrupt
        if self.plan["quota_after"] is not None and len(self.calls["eval"]) >= self.plan["quota_after"]:
            raise quota_error()
        if title in self.plan["fail_titles"]:
            raise RuntimeError("boom")
        self.calls["eval"].append(title)
        self.calls["prompts"].append(contents)
        valores = self.plan["respuesta"](title, contents)
        return SimpleNamespace(parsed=config.response_schema.model_validate(valores), text=None)


@pytest.fixture
def env(monkeypatch, tmp_path):
    inst = tmp_path / "inst"
    inst.mkdir()
    perfil_dir = tmp_path / "perfil"
    perfil_dir.mkdir()
    (perfil_dir / "cv_para_gemini.md").write_text("CV de prueba: Python, estadística.", encoding="utf-8")

    def escribir_perfil(texto, nombre="perfil.yaml"):
        p = perfil_dir / nombre
        p.write_text(texto, encoding="utf-8")
        return p

    perfil = escribir_perfil(PERFIL_ES.format(tipo="practicas"))
    monkeypatch.setattr(pipeline, "PAUSA_GEMINI_S", 0)
    monkeypatch.setattr(pipeline, "PAUSA_JOBSPY_S", 0)
    monkeypatch.setattr("jobagent.evaluador.time.sleep", lambda *_: None)
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    plan = {"sites": {}, "quota_after": None, "fail_titles": set(), "extras": [], "interrumpir": False,
            "respuesta": respuesta_por_defecto}
    calls = {"scrape": [], "eval": [], "prompts": [], "keys": [], "cartas": []}

    def fake_scrape_jobs(site_name, search_term, location, country_indeed, hours_old, results_wanted,
                         is_remote, verbose, **kw):
        site = site_name[0]
        calls["scrape"].append(dict(site=site, q=search_term, location=location, country=country_indeed,
                                    hours_old=hours_old, results_wanted=results_wanted))
        h = plan["sites"].get(site)
        if callable(h):
            return h(search_term)
        return h.copy() if h is not None else pd.DataFrame()

    fake_jobspy = types.ModuleType("jobspy")
    fake_jobspy.scrape_jobs = fake_scrape_jobs
    monkeypatch.setitem(sys.modules, "jobspy", fake_jobspy)
    cliente = FakeGemini(plan, calls)

    def factory(key):
        calls["keys"].append(key)
        return cliente

    def correr(perfil_path=None, **kw):
        kw = {"no_linkedin": True, "no_glassdoor": True, **kw}
        opts = Opciones(perfil_path=perfil_path or perfil, datos_dir=inst, **kw)
        return pipeline.run(opts, client_factory=factory, fuentes_extra=plan["extras"])

    results = inst / "results"
    return SimpleNamespace(plan=plan, calls=calls, run=correr, inst=inst, results=results,
                           pending=results / "pendientes.csv", perfil=perfil, perfil_dir=perfil_dir,
                           escribir_perfil=escribir_perfil, factory=factory)


def digest(env):
    return (env.results / "latest_digest.md").read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# Trasladados de test_agent.py
# --------------------------------------------------------------------------
def test_quota_leftovers_go_to_pending_and_ds_first(env):
    rows = [(f"Marketing Intern {i}", "M", f"https://es.indeed.com/viewjob?jk=m{i}") for i in range(3)]
    rows += [(f"Data Science Intern {i}", "D", f"https://es.indeed.com/viewjob?jk=d{i}") for i in range(3)]
    env.plan["sites"]["indeed"] = jobspy_df("indeed", rows)
    env.plan["quota_after"] = 2
    assert env.run() == 0
    assert env.calls["eval"] == ["Data Science Intern 0", "Data Science Intern 1"]   # DS primero
    pend = pd.read_csv(env.pending)
    assert len(pend) == 4 and pend["title"].iloc[0] == "Data Science Intern 2"

    # día siguiente: ya no aparecen en la búsqueda, pero salen de la cola
    env.plan["sites"]["indeed"] = pd.DataFrame()
    env.plan["quota_after"] = None
    env.calls["eval"].clear()
    assert env.run() == 0
    assert sorted(env.calls["eval"]) == sorted(["Data Science Intern 2"] + [f"Marketing Intern {i}" for i in range(3)])
    assert pd.read_csv(env.pending).empty


def test_max_evals_leftovers(env):
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [(f"Data Science Intern {i}", "D", f"https://i/viewjob?jk={i}")
                                                        for i in range(5)])
    assert env.run(max_evals=2) == 0
    assert len(env.calls["eval"]) == 2 and len(pd.read_csv(env.pending)) == 3


def test_dry_run_does_not_touch_pending(env):
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Intern", "A", "https://i?jk=1")])
    assert env.run(dry_run=True) == 0
    assert not env.pending.exists() and not env.calls["eval"]
    bruto = list(env.results.glob("bruto_*.csv"))
    assert len(bruto) == 1 and len(pd.read_csv(bruto[0])) == 1
    assert not (env.inst / "datos" / ".last_run_date").exists()
    assert env.calls["keys"] == []                                        # sin Gemini


def test_ctrl_c_saves_pending(env):
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [(f"Data Science Intern {i}", "D", f"https://i?jk={i}")
                                                        for i in range(3)])
    env.plan["interrumpir"] = True                                        # Ctrl+C en la primera evaluación
    assert env.run() == 0
    assert len(pd.read_csv(env.pending)) == 3


def test_cross_source_duplicate_evaluated_once(env):
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Intern", "Clarity AI", "https://i?jk=1")])
    env.plan["extras"] = [lambda: pd.DataFrame([{
        "id": None, "site": "web:clarity", "title": "Data Science Intern", "company": "Clarity AI",
        "job_url": "https://gh/1", "location": "Madrid", "description": "", "date_posted": "", "job_type": "",
        "company_industry": "", "search_query": ""}])]
    assert env.run() == 0
    assert env.calls["eval"] == ["Data Science Intern"]


def test_todo_falla_devuelve_2(env):
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Intern", "A", "https://i?jk=1")])
    env.plan["fail_titles"] = {"Data Science Intern"}
    assert env.run() == 2
    assert not (env.inst / "datos" / ".last_run_date").exists()
    pend = pd.read_csv(env.pending)
    assert pend["pending_reason"].tolist() == ["fallo_gemini"]


def test_fallo_save_pending_no_escribe_last_run(env, monkeypatch):
    def boom(*a, **k):
        raise OSError("disco lleno")
    monkeypatch.setattr(pipeline, "save_pending", boom)
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Intern", "A", "https://i?jk=1")])
    assert env.run() == 2   # el modo automático lo reintentará
    assert not (env.inst / "datos" / ".last_run_date").exists()
    assert "Data Science Intern" in digest(env)   # el informe se guarda igual


# --------------------------------------------------------------------------
# Trasladados de test_optim.py
# --------------------------------------------------------------------------
def test_prefilter_in_loop_saves_gemini_and_audits(env):
    df = jobspy_df("indeed", [
        ("Profesor/a de Biología", "SEK", "https://i?jk=prof"),
        ("Prácticas Data Science 40h", "Acme", "https://i?jk=40h"),
        ("Prácticas Data Science", "Bueno", "https://i?jk=ok"),
    ])
    df.loc[0, "description"] = "Buscamos docente con 3 años de experiencia." + PAD
    df.loc[1, "description"] = "Prácticas de 40 horas semanales." + PAD
    env.plan["sites"]["indeed"] = df
    assert env.run() == 0
    assert env.calls["eval"] == ["Prácticas Data Science"]                # solo una llega a Gemini
    audit = pd.read_csv(next(env.results.glob("descartadas_sin_gemini_*.csv")))
    assert set(audit["title"]) == {"Profesor/a de Biología", "Prácticas Data Science 40h"}
    assert "descartadas sin gastar Gemini: 2" in digest(env)
    assert pd.read_csv(env.pending).empty                                 # no se quedan en la cola
    env.calls["eval"].clear()
    assert env.run() == 0                                                 # al día siguiente: ya vistas
    assert env.calls["eval"] == []


def test_background_source_crash_or_hang_is_contained(env, monkeypatch):
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Prácticas Data Science", "A", "https://i?jk=1")])
    stop = threading.Event()

    def boom():
        raise RuntimeError("explota en el hilo")

    def hang():
        stop.wait(5)
        return pd.DataFrame()
    env.plan["extras"] = [boom, hang]
    monkeypatch.setattr(pipeline, "BACKGROUND_TIMEOUT_S", 0.2)
    t0 = time.time()
    assert env.run() == 0
    assert time.time() - t0 < 4 and env.calls["eval"] == ["Prácticas Data Science"]
    stop.set()


def test_fuente_colgada_no_retrasa_la_salida(env, monkeypatch):
    stop = threading.Event()
    hilos = []

    def colgada():
        hilos.append(threading.current_thread())
        stop.wait(30)
        return pd.DataFrame()
    env.plan["extras"] = [colgada]
    monkeypatch.setattr(pipeline, "BACKGROUND_TIMEOUT_S", 0.3)
    t0 = time.time()
    assert env.run() == 0
    assert time.time() - t0 < 2
    assert hilos[0].daemon   # el proceso puede terminar sin esperarla
    stop.set()


def test_plazo_comun(env, monkeypatch):
    def lenta(nombre):
        def f():
            time.sleep(0.25)
            return jobspy_df("web:x", [(f"Prácticas Data Science {nombre}", "A", f"https://w/{nombre}")])
        f.__name__ = nombre
        return f
    env.plan["extras"] = [lenta("a"), lenta("b"), lenta("c")]
    monkeypatch.setattr(pipeline, "BACKGROUND_TIMEOUT_S", 0.6)
    t0 = time.time()
    assert env.run() == 0
    assert time.time() - t0 < 1.5   # en paralelo y con un único plazo, no 3 × 0.6 s
    assert sorted(env.calls["eval"]) == [f"Prácticas Data Science {n}" for n in "abc"]


def test_sin_fuentes_extra_usa_las_del_perfil(env, monkeypatch):
    vistos = []

    def del_perfil(perfil, ctxs, datos_dir, opts):
        vistos.append((datos_dir, opts.no_stc, opts.no_empresas))
        return []
    monkeypatch.setattr(pipeline, "fuentes_del_perfil", del_perfil)
    opts = Opciones(perfil_path=env.perfil, datos_dir=env.inst, no_linkedin=True, no_glassdoor=True, no_stc=True)
    assert pipeline.run(opts, client_factory=env.factory) == 0
    assert vistos == [(env.inst, True, False)]


def test_empresas_del_perfil_llegan_a_gemini(env, monkeypatch):
    from jobagent.fuentes import empresas
    perfil = env.escribir_perfil(PERFIL_ES.format(tipo="practicas").replace("empresas: false", "empresas: true")
                                 + "empresas:\n  - {id: cabify, company: Cabify, kind: greenhouse, tokens: [cabify]}\n")
    recibido = {}

    def collect(lista, busquedas, log, today):
        recibido.update(empresas=[e.id for e in lista], busquedas=[b.id for b, _ in busquedas],
                        destacado=busquedas[0][1].destacado)
        return jobspy_df("web:cabify", [("Prácticas Data Science", "Cabify", "https://cabify/1")]).assign(
            busqueda_id="es-ds")
    monkeypatch.setattr(empresas, "collect", collect)
    opts = Opciones(perfil_path=perfil, datos_dir=env.inst, no_linkedin=True, no_glassdoor=True, no_indeed=True)
    assert pipeline.run(opts, client_factory=env.factory) == 0
    assert recibido["empresas"] == ["cabify"] and recibido["busquedas"] == ["es-ds"]
    assert recibido["destacado"].search("practicas data science")
    assert env.calls["eval"] == ["Prácticas Data Science"]
    recibido.clear()
    opts.no_empresas = True
    assert pipeline.run(opts, client_factory=env.factory) == 0
    assert recibido == {}


def test_stc_para_la_busqueda_de_madrid(env, monkeypatch):
    from jobagent.fuentes import stc
    perfil = env.escribir_perfil(PERFIL_ES.format(tipo="practicas").replace("stc: false", "stc: true"))
    recibido = {}

    def collect(rel, cache_path, is_new, busqueda_id, log, today):
        recibido.update(cache=cache_path, bid=busqueda_id, madrid=bool(rel.ciudad.search("las rozas, madrid")),
                        nueva=is_new("https://stc/1", "Prácticas Data Science", "Acme"))
        return jobspy_df("web:stc", [("Prácticas Data Science", "Acme", "https://stc/1")]).assign(busqueda_id="es-ds")
    monkeypatch.setattr(stc, "collect", collect)
    opts = Opciones(perfil_path=perfil, datos_dir=env.inst, no_linkedin=True, no_glassdoor=True, no_indeed=True)
    assert pipeline.run(opts, client_factory=env.factory) == 0
    assert recibido == {"cache": env.inst / "datos" / "stc_cache.json", "bid": "es-ds", "madrid": True, "nueva": True}
    assert env.calls["eval"] == ["Prácticas Data Science"]
    recibido.clear()   # ya evaluada: is_new la reconoce; y con --no-stc no se lanza
    opts.no_stc = True
    assert pipeline.run(opts, client_factory=env.factory) == 0
    assert recibido == {}


def test_background_sources_run_while_jobspy_searches(env):
    marks = {}

    def slow_jobspy(q):
        marks.setdefault("jobspy_start", time.time())
        time.sleep(0.05)
        marks["jobspy_end"] = time.time()
        return pd.DataFrame()
    env.plan["sites"]["indeed"] = slow_jobspy

    def extra():
        marks["extra_start"] = time.time()
        marks["extra_thread"] = threading.current_thread().name
        return pd.DataFrame()
    env.plan["extras"] = [extra]
    assert env.run() == 0
    assert marks["extra_start"] < marks["jobspy_end"]                      # en paralelo, no después
    assert marks["extra_thread"].startswith("fuente")


def test_ctrl_c_during_jobspy_does_not_hang(env):
    def interrupt(q):
        raise KeyboardInterrupt
    env.plan["sites"]["indeed"] = interrupt
    stop = threading.Event()
    env.plan["extras"] = [lambda: (stop.wait(5), pd.DataFrame())[1]]
    t0 = time.time()
    with pytest.raises(KeyboardInterrupt):
        env.run()
    assert time.time() - t0 < 2
    stop.set()


# --------------------------------------------------------------------------
# Nuevos del Hito 1
# --------------------------------------------------------------------------
def test_e2e_perfil_mx(env):
    perfil = env.perfil_dir / "perfil_mx.yaml"
    shutil.copy(RAIZ / "perfil.ejemplo.yaml", perfil)
    fixture = pd.read_csv(FIXTURE)
    env.plan["sites"]["indeed"] = fixture[fixture["site"] == "indeed"].reset_index(drop=True)
    env.plan["sites"]["glassdoor"] = fixture[fixture["site"] == "glassdoor"].reset_index(drop=True)

    def empleo(title, prompt):
        remoto_us = "- Location: Remote, USA" in prompt   # R25: el remoto no se corrige; decide Gemini
        return {**respuesta_por_defecto(title, prompt), "tipo": "empleo", "match_score": 80,
                "categoria": "backend developer", "ubicacion": "fuera" if remoto_us else "ciudad"}
    env.plan["respuesta"] = empleo
    assert env.run(perfil_path=perfil, no_glassdoor=False) == 0

    texto = digest(env)
    assert "Ofertas para Ana" in texto
    assert {c["site"] for c in env.calls["scrape"]} == {"indeed"}       # perfil mx: sin Glassdoor
    assert {c["country"] for c in env.calls["scrape"]} == {"mexico"}
    ofertas = pd.read_csv(next(env.results.glob("ofertas_*.csv")))
    assert len(ofertas) > 0
    assert ofertas["location"].str.contains("Mexico").all()              # ninguna fila fuera de México
    us = fixture[fixture["location"].str.contains("USA")]
    evaluadas_us = set(us["title"]) & set(env.calls["eval"])
    assert evaluadas_us                                                   # llegaron a Gemini y se corrigieron
    tabla = [linea for linea in texto.splitlines() if linea.startswith("| **")]
    assert tabla and not any(f"| {t} |" in linea for t in evaluadas_us for linea in tabla)
    assert int(re.search(r"fuera de zona: (\d+)", texto).group(1)) >= len(evaluadas_us)
    hoy = dt.date.today().isoformat()
    assert (env.inst / "datos" / ".last_run_date").read_text(encoding="utf-8").strip() == hoy
    assert (env.inst / "datos" / "seen_jobs.db").exists()


def test_sin_descripcion_espera_y_luego_evalua(env):
    env.plan["sites"]["linkedin"] = jobspy_df(
        "linkedin", [("Data Science Intern", "Vacía", "https://www.linkedin.com/jobs/view/1")], desc="")
    for i in range(2):
        assert env.run(no_linkedin=False) == 0
        assert env.calls["eval"] == [], f"ejecución {i + 1}"
        pend = pd.read_csv(env.pending)
        assert pend["pending_reason"].tolist() == ["sin_descripcion"] and pend["pending_tries"].tolist() == [i + 1]
        assert "sin descripción: 1" in digest(env)
    assert env.run(no_linkedin=False) == 0
    assert env.calls["eval"] == ["Data Science Intern"]
    assert "(Sin descripción en linkedin. Puesto: Data Science Intern en Vacía.)" in env.calls["prompts"][0]
    assert "⚠️ evaluada sin descripción" in digest(env)
    assert pd.read_csv(env.pending).empty


def test_sin_descripcion_llega_con_descripcion_por_indeed(env):
    env.plan["sites"]["linkedin"] = jobspy_df(
        "linkedin", [("Data Science Intern", "Vacía", "https://www.linkedin.com/jobs/view/1")], desc="")
    assert env.run(no_linkedin=False) == 0
    assert env.calls["eval"] == []
    env.plan["sites"]["indeed"] = jobspy_df(
        "indeed", [("Data Science Intern", "Vacía", "https://es.indeed.com/viewjob?jk=v1")],
        desc="Descripción completa desde Indeed con Python y SQL." + PAD)
    assert env.run(no_linkedin=False) == 0
    assert env.calls["eval"] == ["Data Science Intern"]
    assert "Descripción completa desde Indeed" in env.calls["prompts"][0]
    assert "⚠️ evaluada sin descripción" not in digest(env)


def test_misma_oferta_dos_busquedas_una_evaluacion(env):
    perfil = env.escribir_perfil(PERFIL_ES_US, "perfil_es_us.yaml")
    env.plan["sites"]["indeed"] = lambda q: jobspy_df(
        "indeed", [("Data Scientist (Remote)", "Global", "https://www.indeed.com/viewjob?jk=same")]
    ).assign(location="Remote")

    def empleo(title, prompt):
        return {**respuesta_por_defecto(title, prompt), "tipo": "empleo", "ubicacion": "remoto_pais"}
    env.plan["respuesta"] = empleo
    assert env.run(perfil_path=perfil) == 0
    assert {c["country"] for c in env.calls["scrape"]} == {"spain", "usa"}
    assert env.calls["eval"] == ["Data Scientist (Remote)"]               # una sola evaluación
    assert "in Spain" in env.calls["prompts"][0]                          # contexto de la primera búsqueda
    ofertas = pd.read_csv(next(env.results.glob("ofertas_*.csv")))
    assert ofertas["busqueda_id"].tolist() == ["es-remoto"]


@pytest.mark.parametrize("buscado,devuelto", [("empleo", "practicas"), ("practicas", "empleo"),
                                              ("practicas", "no_claro")])
def test_tipo_empleo_descarta_practicas(env, buscado, devuelto):
    perfil = env.escribir_perfil(PERFIL_ES.format(tipo=buscado))
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Analyst", "A", "https://i?jk=1")])
    env.plan["respuesta"] = lambda t, p: {**respuesta_por_defecto(t, p), "tipo": devuelto}
    assert env.run(perfil_path=perfil) == 0
    assert env.calls["eval"] == ["Data Science Analyst"]
    texto = digest(env)
    assert "tipo no buscado: 1" in texto and "Hoy no hay ofertas nuevas" in texto


def test_tipo_empleo_acepta_no_claro(env):
    perfil = env.escribir_perfil(PERFIL_ES.format(tipo="empleo"))
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Analyst", "A", "https://i?jk=1")])
    env.plan["respuesta"] = lambda t, p: {**respuesta_por_defecto(t, p), "tipo": "no_claro"}
    assert env.run(perfil_path=perfil) == 0
    assert "tipo no buscado: 0" in digest(env)
    assert len(pd.read_csv(next(env.results.glob("ofertas_*.csv")))) == 1


PERFIL_MX = """\
nombre: Ana
busquedas:
  - id: mx-ds
    tipo: empleo
    pais: mx
    ciudades: [Ciudad de México]
    puestos: [data science]
fuentes: {indeed: true, linkedin: false, glassdoor: false, stc: false, empresas: false}
"""


@pytest.mark.parametrize("location,fuera", [
    ("Remoto", False), ("NLE", False), ("Austin, TX, USA", True), ("Monterrey, NLE, Mexico", False)])
def test_correccion_fuera_mx_solo_con_otro_pais(env, location, fuera):
    perfil = env.escribir_perfil(PERFIL_MX, "perfil_mx.yaml")
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Analyst", "A", "https://i?jk=1")]
                                            ).assign(location=location)
    env.plan["respuesta"] = lambda t, p: {**respuesta_por_defecto(t, p), "tipo": "empleo"}
    assert env.run(perfil_path=perfil) == 0
    texto = digest(env)
    assert ("fuera de zona: 1" in texto) is fuera
    assert ("Hoy no hay ofertas nuevas" in texto) is fuera


def test_tipo_ambos_acepta_los_dos(env):
    perfil = env.escribir_perfil(PERFIL_ES.format(tipo="ambos"))
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Analyst", "A", "https://i?jk=1"),
                                                        ("Data Science Intern", "B", "https://i?jk=2")])
    env.plan["respuesta"] = lambda t, p: {**respuesta_por_defecto(t, p),
                                          "tipo": "practicas" if "Intern" in t else "empleo"}
    assert env.run(perfil_path=perfil) == 0
    assert len(pd.read_csv(next(env.results.glob("ofertas_*.csv")))) == 2


def test_ventana_usa_last_run(env):
    datos = env.inst / "datos"
    datos.mkdir()
    (datos / ".last_run_date").write_text((dt.date.today() - dt.timedelta(days=5)).isoformat(), encoding="utf-8")
    assert env.run() == 0
    indeed = [c for c in env.calls["scrape"] if c["site"] == "indeed"]
    assert indeed and all(c["hours_old"] == 7 * 24 and c["results_wanted"] == 40 for c in indeed)


def test_sweep_fuerza_ventana(env):
    assert env.run(sweep=20) == 0
    assert {c["hours_old"] for c in env.calls["scrape"]} == {20 * 24}


def test_run_sin_env_no_imprime_clave(env, monkeypatch, capsys, caplog):
    monkeypatch.setenv("GEMINI_API_KEY", "clave-secreta-prueba")
    monkeypatch.setattr(pipeline, "cliente_gemini", env.factory)
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Intern", "A", "https://i?jk=1")])
    caplog.set_level("DEBUG")
    rc = run_cli.main(["--perfil", str(env.perfil), "--datos", str(env.inst), "--no-linkedin", "--no-glassdoor"])
    assert rc == 0 and env.calls["keys"] == ["clave-secreta-prueba"]     # la clave llega al cliente...
    out = capsys.readouterr()
    assert "clave-secreta-prueba" not in out.out + out.err + caplog.text  # ...pero nunca a la salida
    assert (env.results / "latest_digest.md").exists()


def test_run_sin_clave_sale_con_1(env, monkeypatch, caplog):
    monkeypatch.delenv("GEMINI_API_KEY")
    rc = run_cli.main(["--perfil", str(env.perfil), "--datos", str(env.inst), "--no-linkedin", "--no-glassdoor"])
    assert rc == 1 and "Falta GEMINI_API_KEY" in caplog.text
    assert env.calls["scrape"] == []                                      # falla antes de buscar


def test_run_perfil_mal_sale_con_1_sin_traceback(env, caplog, capsys):
    malo = env.escribir_perfil("nombre: X\nbusquedas: []\nfuentes: auto\n", "malo.yaml")
    rc = run_cli.main(["--perfil", str(malo), "--datos", str(env.inst)])
    out = capsys.readouterr()
    assert rc == 1 and "hace falta al menos una búsqueda" in caplog.text
    assert "Traceback" not in out.out + out.err + caplog.text


def test_run_sweep_fuera_de_rango(env):
    with pytest.raises(SystemExit):
        run_cli.main(["--perfil", str(env.perfil), "--datos", str(env.inst), "--sweep", "400"])


def test_run_logs_utf8_en_consola_no_utf8(tmp_path, monkeypatch):
    """Una consola que no es UTF-8 (p. ej. LANG=C o una consola ascii) no rompe los logs con tildes ni eñes."""
    import io
    import logging

    salida = {n: io.TextIOWrapper(io.BytesIO(), encoding="ascii") for n in ("stdout", "stderr")}
    monkeypatch.setattr(sys, "stdout", salida["stdout"])
    monkeypatch.setattr(sys, "stderr", salida["stderr"])
    monkeypatch.setattr(logging.root, "handlers", [])   # basicConfig crea su handler sobre nuestro stderr
    monkeypatch.setattr(logging.root, "level", logging.root.level)
    errores = []
    monkeypatch.setattr(logging.Handler, "handleError", lambda self, record: errores.append(sys.exc_info()[1]))

    def falso(opts):
        logging.getLogger("jobagent").info("Búsqueda en México ñ")
        print("Resumen: México ñ")
        return 0

    monkeypatch.setattr(run_cli.pipeline, "run", falso)
    assert run_cli.main(["--perfil", str(tmp_path / "perfil.yaml"), "--datos", str(tmp_path)]) == 0
    for s in salida.values():
        s.flush()
    assert errores == []
    assert "Búsqueda en México ñ".encode("utf-8") in salida["stderr"].buffer.getvalue()
    assert "Resumen: México ñ".encode("utf-8") in salida["stdout"].buffer.getvalue()
    assert re.search(rb"\| INFO +\| B", salida["stderr"].buffer.getvalue())   # mismo formato de log


# --------------------------------------------------------------------------
# Cambios de agent.py del 2026-12-02 (commit 159962e)
# --------------------------------------------------------------------------
def test_pausa_gemini_cuenta_desde_el_inicio_de_la_peticion(env, monkeypatch):
    reloj, sleeps = [0.0], []

    def responde_en_2s(title, prompt):
        reloj[0] += 2
        return respuesta_por_defecto(title, prompt)
    monkeypatch.setattr(pipeline, "PAUSA_GEMINI_S", 6.0)
    monkeypatch.setattr(pipeline, "time", SimpleNamespace(monotonic=lambda: reloj[0], sleep=sleeps.append))
    env.plan["respuesta"] = responde_en_2s
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [(f"Data Science Intern {i}", "D", f"https://i?jk={i}")
                                                        for i in range(2)])
    assert env.run() == 0
    assert [s for s in sleeps if s] == [4.0, 4.0]


def test_forget_today_usa_el_dia_local(env, monkeypatch):
    recibido = []
    monkeypatch.setattr(pipeline.SeenJobsStore, "forget_since", lambda self, iso: recibido.append(iso) or 0)
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Intern", "A", "https://i?jk=1")])
    assert env.run(forget_today=True) == 0
    desde = dt.datetime.fromisoformat(recibido[0])
    assert desde.tzinfo is not None                                   # comparable con evaluated_at (UTC con zona)
    assert desde == dt.datetime.combine(dt.date.today(), dt.time()).astimezone()   # medianoche local


def test_digest_vacio_con_linea_en_blanco(env):
    assert env.run() == 0
    assert digest(env).endswith("filtro.\n")                          # si no, un "---" posterior la vuelve título


# --------------------------------------------------------------------------
# Hito 2, Task 3: cartas
# --------------------------------------------------------------------------
@pytest.fixture
def cartas_llamadas(env, monkeypatch):
    llamadas = []
    monkeypatch.setattr(pipeline, "generate_cover_letters", lambda *a, **k: llamadas.append({**k, "matches": a[2]}))
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Intern", "A", "https://i?jk=1")])
    return llamadas


def test_pipeline_letters_por_defecto_usa_el_perfil(env, cartas_llamadas):
    assert env.run() == 0
    assert [k["top_n"] for k in cartas_llamadas] == [2]                   # cartas.max_por_ejecucion por defecto
    m = cartas_llamadas[0]["matches"][0]
    assert m["idioma_oferta"] == "es" and m["busqueda_id"] == "es-ds"


def test_pipeline_letters_cero(env, cartas_llamadas):
    assert env.run(letters=0) == 0 and cartas_llamadas == []


def test_pipeline_cartas_desactivadas(env, cartas_llamadas):
    p = env.escribir_perfil(PERFIL_ES.format(tipo="practicas") + "cartas: {activar: false}\n", "sin_cartas.yaml")
    assert env.run(perfil_path=p, letters=3) == 0 and cartas_llamadas == []


def test_pipeline_ctrl_c_sin_cartas(env, cartas_llamadas):
    env.plan["interrumpir"] = True
    assert env.run() == 0 and cartas_llamadas == []


def test_cli_letters(monkeypatch, tmp_path):
    vistos = []
    monkeypatch.setattr(pipeline, "run", lambda opts: vistos.append(opts.letters) or 0)
    assert run_cli.main(["--letters", "1", "--datos", str(tmp_path)]) == 0
    assert run_cli.main(["--datos", str(tmp_path)]) == 0
    assert vistos == [1, None]


def test_pipeline_genera_cartas_de_verdad(env, tmp_path):
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Intern", "A", "https://i?jk=1")])
    assert env.run() == 0
    assert env.calls["cartas"] == ["Data Science Intern"]
    assert len(list((env.results / "cartas").glob("*.md"))) == 1 and "Carta de motivación (borrador)" in digest(env)


def test_error_en_cartas_no_tumba_la_ejecucion(env, monkeypatch):
    def boom(*a, **k):
        raise PermissionError("results/cartas de solo lectura")
    monkeypatch.setattr(pipeline, "generate_cover_letters", boom)
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Intern", "A", "https://i?jk=1")])
    assert env.run() == 0 and "Data Science Intern" in digest(env)


def test_sin_cuota_no_pide_cartas(env, cartas_llamadas):
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [(f"Data Science Intern {i}", "D", f"https://i?jk={i}")
                                                        for i in range(3)])
    env.plan["quota_after"] = 1
    assert env.run() == 0 and cartas_llamadas == []


def test_tras_tres_fallos_seguidos_no_pide_cartas(env, cartas_llamadas):
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [(f"Data Science Intern {i}", "D", f"https://i?jk={i}")
                                                        for i in range(4)])
    env.plan["fail_titles"] = {f"Data Science Intern {i}" for i in (1, 2, 3)}
    assert env.run() == 0
    assert env.calls["eval"][0] == "Data Science Intern 0"   # hubo un match antes de los 3 fallos
    assert cartas_llamadas == []


def test_e2e_perfil_mx_con_empresas(env, monkeypatch):
    """Perfil MX con una web de empresa: la relevancia real (diccionario mx) decide y las filas web van tras JobSpy."""
    from jobagent.fuentes import empresas
    perfil = env.escribir_perfil(PERFIL_MX.replace("empresas: false", "empresas: true")
                                 + "empresas:\n  - {id: acme, company: Acme, kind: greenhouse, tokens: [acme]}\n")
    ofertas = [("Data Science Analyst", "Ciudad de México, CDMX"), ("Data Science Lead", "Ciudad de México"),
               ("Data Science Analyst II", "Madrid, Spain"), ("Contador", "Ciudad de México")]

    def greenhouse(http, src, hoy):
        return [empresas.Job(source=src["id"], company="Acme", title=t, url=f"https://acme/{i}", location=loc,
                             description="Python, SQL y modelos." * 30) for i, (t, loc) in enumerate(ofertas)]
    monkeypatch.setitem(empresas.FETCHERS, "greenhouse", greenhouse)
    env.plan["sites"]["indeed"] = jobspy_df("indeed", [("Data Science Jr", "B", "https://i?jk=9")])
    env.plan["respuesta"] = lambda title, prompt: {**respuesta_por_defecto(title, prompt), "tipo": "empleo"}
    opts = Opciones(perfil_path=perfil, datos_dir=env.inst, no_linkedin=True, no_glassdoor=True)
    assert pipeline.run(opts, client_factory=env.factory) == 0   # sin fuentes_extra: las del perfil
    # "Lead" es senior, Madrid está fuera de México y "Contador" no es el puesto: solo una de la web
    assert env.calls["eval"] == ["Data Science Jr", "Data Science Analyst"]


def test_forget_today_antes_de_las_fuentes_en_segundo_plano(env, monkeypatch):
    """STC solo devuelve ofertas no vistas: con --forget-today hay que olvidar antes de lanzarla."""
    orden = []
    monkeypatch.setattr(pipeline.SeenJobsStore, "forget_since", lambda self, desde: orden.append("olvidar") or 0)

    def fuente():
        orden.append("fuente")
        return pd.DataFrame()
    opts = Opciones(perfil_path=env.escribir_perfil(PERFIL_ES.format(tipo="practicas")), datos_dir=env.inst,
                    no_linkedin=True, no_glassdoor=True, no_indeed=True, forget_today=True)
    assert pipeline.run(opts, client_factory=env.factory, fuentes_extra=[fuente]) == 0
    assert orden == ["olvidar", "fuente"]
