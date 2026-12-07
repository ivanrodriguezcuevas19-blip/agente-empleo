"""Búsqueda JobSpy sin red: módulo `jobspy` simulado vía sys.modules (patrón de test_agent.py)."""
import json
import logging
import sys
import threading
import time
import types

import pandas as pd
import pytest

from jobagent.consultas import Consulta
from jobagent.fuentes import jobspy_src as js
from jobagent.perfil import LinkedInCfg

N_LI = 12                      # como SEARCH_QUERIES en producción
LI = LinkedInCfg(max_busquedas=4, pausa_s=0, espera_bloqueo_s=0)


def jobspy_df(site, rows):
    return pd.DataFrame([{"site": site, "title": t, "company": c, "job_url": u, "location": "Madrid",
                          "description": "Python"} for t, c, u in rows])


def consultas(site, n, busqueda_id="b1"):
    return [Consulta(site=site, busqueda_id=busqueda_id, query=f"{site} q{i}", location="Madrid",
                     country_indeed="spain", is_remote=False, hours_old=72, results_wanted=15) for i in range(n)]


@pytest.fixture(autouse=True)
def jobspy_warnings():
    """Que los WARNING de jobspy.* lleguen al detector aunque otro test haya subido el nivel."""
    lg = logging.getLogger("jobspy")
    old = lg.level
    lg.setLevel(logging.NOTSET)
    yield
    lg.setLevel(old)


@pytest.fixture
def env(monkeypatch, tmp_path):
    """plan[site] = DataFrame o callable(query) -> DataFrame; calls = kwargs de cada llamada."""
    plan, calls = {}, []

    def fake_scrape_jobs(site_name, search_term, location, country_indeed, hours_old, results_wanted,
                         is_remote, verbose, fetch_description=False, **kw):
        site = site_name[0]
        calls.append(dict(site=site, q=search_term, location=location, country_indeed=country_indeed,
                          hours_old=hours_old, results_wanted=results_wanted, is_remote=is_remote,
                          verbose=verbose, fetch_description=fetch_description, kw=kw))
        h = plan.get(site)
        if callable(h):
            return h(search_term)
        return h if h is not None else pd.DataFrame()

    fake = types.ModuleType("jobspy")
    fake.scrape_jobs = fake_scrape_jobs
    monkeypatch.setitem(sys.modules, "jobspy", fake)
    return plan, calls, tmp_path / "linkedin_state.json"


def scrape(state, li=LI, **kw):
    kw.setdefault("delay_s", 0)
    kw.setdefault("dormir", lambda s: None)
    return js.scrape(kw.pop("consultas"), li, state, **kw)


def li_index(state):
    return json.loads(state.read_text())["next_index"]


# ---------------- detector ----------------
def test_detector_ignores_other_threads_logs():
    det = js.BlockDetector()
    rec = logging.LogRecord("job_agent", logging.WARNING, "", 0, "Webs de empresas: linkedin-ish falló (HTTP 429)", None, None)
    det.emit(rec)
    assert det.blocked == set()
    rec = logging.LogRecord("jobspy.linkedin", logging.ERROR, "", 0, "response status code 429 (blocked)", None, None)
    det.emit(rec)
    assert det.blocked == {"linkedin"}


def test_detector_zip_y_warning_429():
    det = js.BlockDetector()
    root = logging.getLogger("jobspy")
    root.addHandler(det)
    try:
        logging.getLogger("jobspy.ziprecruiter").error("response status code 403 (blocked: use a proxy)")
        logging.getLogger("jobspy.indeed").warning("job_type x isn't supported, ignoring it")
        logging.getLogger("jobspy.linkedin").warning("job 4494666647: response status code 429 (blocked: use a proxy)")
        assert det.blocked == {"zip_recruiter"}          # el 429 de una descripción no es bloqueo
        assert det.desc_429 == {"linkedin": 1}
        logging.getLogger("jobspy.linkedin").warning("response status code 429 (blocked: use a proxy)")
    finally:
        root.removeHandler(det)
    assert det.blocked == {"zip_recruiter", "linkedin"}  # otro WARNING con 429 sí lo es
    assert det.errors == {"zip_recruiter"}


# ---------------- Indeed / Glassdoor ----------------
def test_llamada_jobspy_y_columnas(env):
    plan, calls, state = env
    plan["indeed"] = lambda q: jobspy_df("indeed", [(f"Data {q}", "Acme", f"https://es.indeed.com/viewjob?jk={q[-1]}")])
    res = scrape(state, consultas={"indeed": consultas("indeed", 2, "bx")})
    assert calls[0] == dict(site="indeed", q="indeed q0", location="Madrid", country_indeed="spain", hours_old=72,
                            results_wanted=15, is_remote=False, verbose=1, fetch_description=True, kw={})
    assert list(res.df["search_query"]) == ["indeed q0", "indeed q1"]
    assert list(res.df["busqueda_id"]) == ["bx", "bx"]
    assert res.bloqueados == set() and res.desc_429 == 0


def test_glassdoor_error_stops_its_queries(env):
    plan, calls, state = env

    def gd(q):
        logging.getLogger("jobspy.glassdoor").error("403 Forbidden")
        return pd.DataFrame()
    plan["glassdoor"] = gd
    res = scrape(state, consultas={"indeed": consultas("indeed", 3), "glassdoor": consultas("glassdoor", 6)})
    assert len([c for c in calls if c["site"] == "glassdoor"]) == 1
    assert len([c for c in calls if c["site"] == "indeed"]) == 3
    assert "glassdoor" in res.bloqueados


def test_scrape_no_quita_duplicados_lo_hace_merge_sources(env):
    plan, calls, state = env
    plan["indeed"] = jobspy_df("indeed", [("A", "X", "https://i/v?jk=1&utm=a"), ("A2", "X", "https://i/v?jk=1&utm=b"),
                                          ("B", "Y", "https://i/v?jk=2")])
    plan["linkedin"] = jobspy_df("linkedin", [("B", "Y", "https://li/9")])
    res = scrape(state, consultas={"indeed": consultas("indeed", 1), "linkedin": consultas("linkedin", 1)},
                 li=LinkedInCfg(max_busquedas=1, pausa_s=0, espera_bloqueo_s=0))
    assert list(res.df["title"]) == ["A", "A2", "B", "B"]                # Indeed/Glassdoor primero: ganan en merge
    assert list(res.df["site"]) == ["indeed", "indeed", "indeed", "linkedin"]


def test_detector_se_quita_del_root(env):
    plan, calls, state = env
    antes = list(logging.getLogger().handlers)

    def ctrl_c(q):
        raise KeyboardInterrupt
    plan["indeed"] = ctrl_c
    with pytest.raises(KeyboardInterrupt):
        scrape(state, consultas={"indeed": consultas("indeed", 1)})
    assert logging.getLogger().handlers == antes


# ---------------- rotación de LinkedIn ----------------
def li_run(env, behaviour):
    plan, calls, state = env
    plan["linkedin"] = behaviour
    return scrape(state, consultas={"linkedin": consultas("linkedin", N_LI)})


def test_linkedin_network_error_does_not_advance_rotation(env):
    def down(q):
        logging.getLogger("jobspy.linkedin").error("HTTPSConnectionPool: Max retries exceeded")
        return pd.DataFrame()
    li_run(env, down)
    assert li_index(env[2]) == 0                                       # la próxima vez empieza por la misma
    assert len(env[1]) == 1


def test_linkedin_ok_but_empty_advances(env):
    li_run(env, lambda q: pd.DataFrame())                              # 0 resultados sin error: búsqueda hecha
    assert li_index(env[2]) == LI.max_busquedas % N_LI
    data = json.loads(env[2].read_text())
    assert set(data) == {"next_index", "next_query", "updated"} and data["next_query"] == "linkedin q4"


def test_linkedin_429_then_ok_advances_all(env):
    n = {"calls": 0}

    def flaky(q):
        n["calls"] += 1
        if n["calls"] == 3:
            logging.getLogger("jobspy.linkedin").error("response status code 429 (blocked: use a proxy)")
            return pd.DataFrame()
        return jobspy_df("linkedin", [(f"Data Science Intern {q}", "A", f"https://li/{n['calls']}")])
    sleeps = []
    plan, calls, state = env
    plan["linkedin"] = flaky
    li = LinkedInCfg(max_busquedas=4, pausa_s=60, espera_bloqueo_s=240)
    res = scrape(state, li=li, consultas={"linkedin": consultas("linkedin", N_LI)}, dormir=sleeps.append)
    assert li_index(state) == LI.max_busquedas % N_LI
    assert n["calls"] == LI.max_busquedas + 1                         # 1 reintento tras el 429
    assert sorted(sleeps) == [60, 60, 60, 240]                         # sin pausa tras la última
    assert "linkedin" not in res.bloqueados and len(res.df) == 4


def test_linkedin_rotation_wraps_around(env):
    plan, calls, state = env
    state.write_text(json.dumps({"next_index": N_LI - 1}))
    li_run(env, lambda q: pd.DataFrame())
    assert li_index(state) == (N_LI - 1 + LI.max_busquedas) % N_LI
    assert [c["q"] for c in calls] == ["linkedin q11", "linkedin q0", "linkedin q1", "linkedin q2"]


def test_linkedin_estado_corrupto_empieza_en_0(env):
    plan, calls, state = env
    state.write_text("{no es json")
    li_run(env, lambda q: pd.DataFrame())
    assert calls[0]["q"] == "linkedin q0"


def test_cuenta_descripciones_429(env):
    def li(q):
        if q == "linkedin q0":
            for i in range(5):
                logging.getLogger("jobspy.linkedin").warning(f"job {i}: response status code 429 (blocked: use a proxy)")
        return jobspy_df("linkedin", [(f"T {q}", "A", f"https://li/{q[-1]}")])
    res = li_run(env, li)
    assert res.desc_429 == 5
    assert "linkedin" not in res.bloqueados
    assert len(env[1]) == LI.max_busquedas                            # sin espera ni reintento
    assert li_index(env[2]) == LI.max_busquedas


# ---------------- hilos ----------------
def test_linkedin_en_paralelo_con_indeed(env):
    """Secuencial en cualquier orden, una de las dos esperas agota su timeout y el orden falla."""
    plan, calls, state = env
    eventos, li_empezo, indeed_acabo = [], threading.Event(), threading.Event()
    hilos = {}

    def li(q):
        hilos.setdefault("linkedin", threading.current_thread().name)
        eventos.append(f"li:{q}")
        li_empezo.set()
        return jobspy_df("linkedin", [(q, "A", f"https://li/{q[-1]}")])

    def indeed(q):
        hilos.setdefault("indeed", threading.current_thread().name)
        li_empezo.wait(2)
        eventos.append(f"in:{q}")
        if q == "indeed q2":
            indeed_acabo.set()
        return pd.DataFrame()

    def dormir(s):
        if s == 60:                                   # pausa de LinkedIn: espera simulada hasta que Indeed acabe
            indeed_acabo.wait(2)
            eventos.append("li:fin_pausa")
    plan.update(linkedin=li, indeed=indeed)
    res = scrape(state, li=LinkedInCfg(max_busquedas=2, pausa_s=60, espera_bloqueo_s=240), dormir=dormir,
                 consultas={"indeed": consultas("indeed", 3), "linkedin": consultas("linkedin", 5)})
    assert eventos == ["li:linkedin q0", "in:indeed q0", "in:indeed q1", "in:indeed q2", "li:fin_pausa",
                       "li:linkedin q1"]
    assert hilos["linkedin"] != hilos["indeed"]
    assert len(res.df) == 2


def test_ctrl_c_durante_jobspy_no_se_cuelga(env):
    """Ctrl+C en Indeed mientras LinkedIn duerme 240 s: ambos hilos paran enseguida y el error sube."""
    plan, calls, state = env
    li_hecha = threading.Event()

    def li(q):
        li_hecha.set()
        return jobspy_df("linkedin", [(q, "A", "https://li/1")])

    def indeed(q):
        li_hecha.wait(2)
        time.sleep(0.05)                              # LinkedIn ya está en su pausa
        raise KeyboardInterrupt
    plan.update(linkedin=li, indeed=indeed)
    t0 = time.time()
    with pytest.raises(KeyboardInterrupt):
        js.scrape({"indeed": consultas("indeed", 3), "linkedin": consultas("linkedin", 5)},
                  LinkedInCfg(max_busquedas=4, pausa_s=240, espera_bloqueo_s=240), state, delay_s=240)
    for t in threading.enumerate():
        if t.name.startswith("jobspy"):
            t.join(2)
            assert not t.is_alive()
    assert time.time() - t0 < 2
    assert len([c for c in calls if c["site"] == "linkedin"]) == 1
    assert not state.exists()                         # interrumpida: la rotación no avanza (como en producción)


# ---------------- cambios de agent.py del 2026-12-02 (commit 159962e) ----------------
def test_linkedin_no_espera_tras_la_ultima_aunque_haya_429(env):
    n = {"calls": 0}

    def ultima_parcial_429(q):
        n["calls"] += 1
        if n["calls"] == LI.max_busquedas:      # la última trae resultados y además un 429
            logging.getLogger("jobspy.linkedin").error("response status code 429")
        return jobspy_df("linkedin", [(f"Data Science Intern {q}", "A", f"https://li/{n['calls']}")])
    sleeps = []
    plan, calls, state = env
    plan["linkedin"] = ultima_parcial_429
    li = LinkedInCfg(max_busquedas=4, pausa_s=60, espera_bloqueo_s=240)
    scrape(state, li=li, consultas={"linkedin": consultas("linkedin", N_LI)}, dormir=sleeps.append)
    assert n["calls"] == LI.max_busquedas
    assert sleeps == [60, 60, 60]                                      # ni pausa ni 240 s tras la última


def test_filas_sin_url_no_se_fusionan(env):
    plan, calls, state = env
    plan["indeed"] = jobspy_df("indeed", [("Prácticas Data Science", "A", ""), ("Becario ML", "B", "")])
    res = scrape(state, consultas={"indeed": consultas("indeed", 1)})
    assert set(res.df["title"]) == {"Prácticas Data Science", "Becario ML"}   # los duplicados los quita merge_sources


# ---------------- un hilo que falla no tumba al otro (Hito 3, D4) ----------------
def log_que_falla_en(site):
    def log(msg):
        if f"en {site}" in msg:
            raise RuntimeError(f"fallo inesperado en {site}")
    return log


def test_excepcion_linkedin_sigue_con_indeed(env, caplog):
    plan, calls, state = env
    plan["indeed"] = jobspy_df("indeed", [("DS Intern", "A", "https://i/1")])
    plan["linkedin"] = jobspy_df("linkedin", [("ML Intern", "B", "https://l/1")])
    with caplog.at_level(logging.ERROR):
        res = scrape(state, consultas={"indeed": consultas("indeed", 1), "linkedin": consultas("linkedin", 2)},
                     log=log_que_falla_en("linkedin"))
    assert res.df["title"].tolist() == ["DS Intern"]
    assert any("LinkedIn" in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)
    assert not state.exists()   # la rotación no avanza si el hilo falla


def test_excepcion_indeed_sigue_con_linkedin(env, caplog):
    plan, calls, state = env
    plan["indeed"] = jobspy_df("indeed", [("DS Intern", "A", "https://i/1")])
    plan["linkedin"] = jobspy_df("linkedin", [("ML Intern", "B", "https://l/1")])
    with caplog.at_level(logging.ERROR):
        res = scrape(state, consultas={"indeed": consultas("indeed", 1), "linkedin": consultas("linkedin", 1)},
                     log=log_que_falla_en("indeed"))
    assert res.df["title"].tolist() == ["ML Intern"]
    assert any("Indeed" in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


def test_ctrl_c_en_linkedin_sigue_propagandose(env):
    plan, calls, state = env

    def ctrl_c(q):
        raise KeyboardInterrupt
    plan["linkedin"] = ctrl_c
    with pytest.raises(KeyboardInterrupt):
        scrape(state, consultas={"indeed": consultas("indeed", 1), "linkedin": consultas("linkedin", 1)})


def test_hilo_que_falla_conserva_lo_que_ya_tenia(env):
    plan, calls, state = env
    plan["linkedin"] = lambda q: jobspy_df("linkedin", [(f"ML {q}", "B", f"https://l/{q}")])
    vistos = []

    def log(msg):
        if "en linkedin" in msg:
            vistos.append(msg)
            if len(vistos) == 2:
                raise RuntimeError("fallo a mitad")
    res = scrape(state, consultas={"linkedin": consultas("linkedin", 3)}, log=log)
    assert res.df["title"].tolist() == ["ML linkedin q0"]   # la primera búsqueda no se pierde
    assert not state.exists()                               # la rotación no avanza
