"""run.py --check sin red: Gemini y scrape son dobles; la clave nunca debe salir en la salida."""
import sys
from types import SimpleNamespace

import pandas as pd
import pytest
from google.genai.errors import APIError

import run as run_cli
from jobagent import check
from jobagent.fuentes.jobspy_src import ScrapeResult

CLAVE = "AIzaSy-clave-secreta-de-prueba"
PERFIL = """\
nombre: Prueba
busquedas:
  - id: es-ds
    tipo: empleo
    pais: es
    ciudades: [Madrid]
    puestos: [data science]
fuentes: {indeed: true, linkedin: true, glassdoor: false, stc: false, empresas: false}
"""


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    (tmp_path / "perfil.yaml").write_text(PERFIL, encoding="utf-8")
    (tmp_path / "cv_para_gemini.md").write_text("Experiencia en Python y análisis de datos.", encoding="utf-8")
    (tmp_path / ".env").write_text("", encoding="utf-8")   # el contenido no se lee: la clave va por el entorno
    monkeypatch.setenv("GEMINI_API_KEY", CLAVE)
    monkeypatch.setattr(sys, "base_prefix", sys.prefix + "-base")   # simula estar dentro de un venv
    return tmp_path


def _cliente(error=None):
    def generate_content(**kw):
        if error:
            raise error
        return SimpleNamespace(text="ok")
    return lambda clave: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))


def _scrape(llamadas):
    def fn(consultas, li_cfg, state_path, **kw):
        llamadas.append(consultas)
        state_path.write_text("{}", encoding="utf-8")   # scrape real guarda la rotación de LinkedIn ahí
        site = next(iter(consultas))
        return ScrapeResult(pd.DataFrame([{"site": site, "title": "x"}]))
    return fn


def _comprobar(dir_, con_linkedin=False, error=None, llamadas=None):
    return check.comprobar(dir_ / "perfil.yaml", dir_, con_linkedin, client_factory=_cliente(error),
                           scrape_fn=_scrape([] if llamadas is None else llamadas))


def test_todo_ok(entorno, monkeypatch, capsys):
    llamadas = []
    res = _comprobar(entorno, llamadas=llamadas)
    assert res and all(ok for ok, _ in res), res
    assert all(c.results_wanted == 1 for d in llamadas for cs in d.values() for c in cs)
    monkeypatch.setattr(check, "comprobar", lambda *a, **k: res)
    assert run_cli.main(["--check", "--datos", str(entorno), "--perfil", str(entorno / "perfil.yaml")]) == 0
    assert "✅" in capsys.readouterr().out


@pytest.mark.parametrize("code", [400, 403])
def test_clave_no_valida_sin_mostrarla(entorno, code):
    err = APIError(code, {"error": {"code": code, "message": f"API key not valid {CLAVE}", "status": "X"}})
    res = _comprobar(entorno, error=err)
    malos = [m for ok, m in res if not ok]
    assert len(malos) == 1 and "clave no válida" in malos[0]
    assert CLAVE not in repr(res)


def test_sin_conexion(entorno):
    res = _comprobar(entorno, error=ConnectionError(f"fallo con {CLAVE}"))
    malos = [m for ok, m in res if not ok]
    assert len(malos) == 1 and "sin conexión" in malos[0]
    assert CLAVE not in repr(res)


def test_linkedin_solo_con_opcion(entorno):
    sin, con = [], []
    _comprobar(entorno, llamadas=sin)
    _comprobar(entorno, con_linkedin=True, llamadas=con)
    assert [next(iter(d)) for d in sin] == ["indeed"]
    assert sorted(next(iter(d)) for d in con) == ["indeed", "linkedin"]


def test_perfil_invalido_salta_lo_que_depende(entorno):
    (entorno / "perfil.yaml").write_text(PERFIL + "busquedas: []\n", encoding="utf-8")   # clave repetida
    llamadas = []
    res = _comprobar(entorno, llamadas=llamadas)
    malos = [m for ok, m in res if not ok]
    assert len(malos) == 1 and "clave repetida" in malos[0]
    assert llamadas == []
    assert not any("cv_para_gemini" in m for _, m in res)


def test_avisos_de_consultas_fallan(entorno, monkeypatch):
    monkeypatch.setattr(check, "build_consultas", lambda *a, **k: ({}, ["Indeed: demasiadas consultas"]))
    res = _comprobar(entorno)
    assert (False, "Indeed: demasiadas consultas") in res


def test_fuente_sin_resultados_falla(entorno):
    vacio = lambda consultas, *a, **k: ScrapeResult(pd.DataFrame(), {"indeed"})
    res = check.comprobar(entorno / "perfil.yaml", entorno, False, client_factory=_cliente(), scrape_fn=vacio)
    assert any(not ok and m.startswith("indeed") for ok, m in res)


def test_no_toca_la_rotacion_de_linkedin(entorno):
    _comprobar(entorno, con_linkedin=True)
    assert not (entorno / "datos" / "linkedin_state.json").exists()


def test_diccionario_roto_da_linea_y_no_traceback(entorno, monkeypatch):
    def roto(pais):
        raise ValueError(f"diccionarios/{pais}.yaml: falta termino_principal")
    monkeypatch.setattr(check, "load_diccionario", roto)
    res = _comprobar(entorno)
    assert (False, "diccionarios/es.yaml: falta termino_principal") in res


def test_sin_conexion_con_la_excepcion_real_de_google_genai(entorno):
    import httpx2   # el cliente HTTP que usa google-genai 3.6.1 (no httpx)
    res = _comprobar(entorno, error=httpx2.ConnectError("[Errno 8] nodename nor servname provided"))
    assert any(not ok and "sin conexión" in m for ok, m in res), res


def test_run_check_fuera_del_venv_explica_sin_traceback(monkeypatch, capsys):
    monkeypatch.setattr(run_cli, "pipeline", None)   # lo que deja run.py si falta pandas/pydantic al importarlo
    monkeypatch.setattr(run_cli, "_FALTA", "pandas")
    assert run_cli.main(["--check"]) == 1
    out = capsys.readouterr().out
    assert "pandas" in out and ".venv" in out


# ---------------- Hito 4: webs de empresas y STC ----------------
def _con_fuentes_web(dir_):
    p = dir_ / "perfil.yaml"
    p.write_text(p.read_text(encoding="utf-8").replace("stc: false, empresas: false", "stc: true, empresas: true")
                 + "empresas:\n  - {id: cabify, company: Cabify, kind: greenhouse, tokens: [cabify]}\n"
                 + "  - {id: otra, company: Otra, kind: lever, token: otra}\n", encoding="utf-8")


def test_empresas_y_stc_responden(entorno, monkeypatch):
    from jobagent.fuentes import empresas, stc
    _con_fuentes_web(entorno)
    pedidas = []
    monkeypatch.setattr(empresas, "descargar", lambda e, b, http, hoy: pedidas.append(e.id) or [object()] * 3)
    monkeypatch.setattr(stc, "download_index", lambda cache, log, session=None: {"jobs": [{}] * 40})
    res = _comprobar(entorno)
    assert (True, "Webs de empresas: Cabify responde (3 ofertas).") in res
    assert (True, "Spanish Top Tech Companies responde (40 ofertas en el índice).") in res
    assert pedidas == ["cabify"]   # solo la primera: volumen bajo


def test_empresas_y_stc_que_fallan(entorno, monkeypatch):
    from jobagent.fuentes import empresas, stc

    def rota(*a):
        raise empresas.FetchError("HTTP 404")
    _con_fuentes_web(entorno)
    monkeypatch.setattr(empresas, "descargar", rota)
    monkeypatch.setattr(stc, "download_index", lambda cache, log, session=None: None)
    res = _comprobar(entorno)
    assert (False, "Webs de empresas: Cabify no responde (HTTP 404); revisa sus datos en el perfil (token, url, host…).") in res
    assert (False, "Spanish Top Tech Companies no responde; prueba más tarde.") in res


def test_check_empresa_workday_usa_los_puestos(entorno, monkeypatch):
    from jobagent.fuentes import empresas
    p = entorno / "perfil.yaml"
    p.write_text(p.read_text(encoding="utf-8").replace("empresas: false", "empresas: true")
                 + "empresas:\n  - {id: w, company: W, kind: workday, host: h, tenant: t, sites: [S]}\n", encoding="utf-8")
    vistas = []
    p.write_text(p.read_text(encoding="utf-8").replace("puestos: [data science]", "puestos: [data science, data analyst]"),
                 encoding="utf-8")
    monkeypatch.setitem(empresas.FETCHERS, "workday", lambda http, src, hoy: vistas.append(src["_consultas"]) or [])
    _comprobar(entorno)
    assert vistas == [("data science",)]   # solo la primera consulta: volumen bajo   # no una consulta vacía que "responde" sin preguntar nada


def test_gemini_mantiene_vivo_el_cliente_durante_la_llamada():
    # google-genai cierra la conexión al liberar el Client: un temporal daba "error inesperado (RuntimeError)"
    import weakref

    class Cliente:
        def __init__(self):
            vivo = weakref.ref(self)

            def generate_content(**kw):
                if vivo() is None:
                    raise RuntimeError("Cannot send a request, as the client has been closed.")
                return SimpleNamespace(text="ok")
            self.models = SimpleNamespace(generate_content=generate_content)

    ok, msg = check._gemini(lambda clave: Cliente(), CLAVE)
    assert ok, msg
