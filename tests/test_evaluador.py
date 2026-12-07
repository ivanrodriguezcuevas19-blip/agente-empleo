import logging
from types import SimpleNamespace

import pytest
from google.genai import types
from google.genai.errors import APIError

from jobagent import evaluador
from jobagent.diccionarios import load_diccionario
from jobagent.evaluador import (DailyQuotaExhausted, build_prompt, build_schema, categorias_efectivas,
                                generate_structured, load_cv_gemini, zonas_efectivas)
from jobagent.perfil import Busqueda, Perfil

CATEGORIAS_IVAN = {
    "data_science": "Judge by the actual tasks, not the title. data_science = building statistical or "
                    "machine-learning models (prediction, classification, forecasting, credit-risk/scoring models).",
    "quant": "quant = quantitative finance/trading/pricing.",
    "data_analytics": "data_analytics = reporting, dashboards, BI, SQL/Excel analysis, KPIs, with no model building.",
    "ml_engineering": "ml_engineering = deploying ML/AI systems, MLOps, GenAI/LLM apps.",
    "data_engineering": "data_engineering = pipelines/ETL/warehousing.",
    "other": "other = anything else.",
}
ZONAS_IVAN = {
    "madrid_centro": "inside the M-30: Centro, Chamberí, Salamanca, Retiro, Arganzuela, Chamartín",
    "madrid_periferia": "Madrid region outside the M-30, e.g. Las Tablas, Alcobendas, Pozuelo",
    "madrid_sin_detalle": "only 'Madrid' with no address",
    "remote_spain": "remote within Spain",
    "outside_madrid": "any other place",
}

JOB = dict(title="Backend Developer", company="Acme", industry="tech", location="CDMX", site="indeed",
           job_type="fulltime", description="Construir APIs en Python.")


def perfil(**kw):
    base = dict(nombre="Ana", fuentes="auto",
                busquedas=[dict(id="mx1", tipo="empleo", pais="mx", ciudades=["Ciudad de México"],
                                puestos=["backend developer", "python developer"], horas_max_semana=45,
                                salario_minimo=30000)])
    base.update(kw)
    return Perfil.model_validate(base)


def valores(**kw):
    base = dict(match_score=80, tipo="empleo", categoria="backend developer", ubicacion="ciudad",
                idioma="Spanish", idioma_oferta="es", why_it_fits="x", missing_skills=[], red_flags=[],
                requisito_legal=[])
    base.update(kw)
    return base


def test_prompt_mx_no_menciona_madrid():
    p = perfil()
    b = p.busquedas[0]
    prompt = build_prompt(p, b, "CV: python", JOB, load_diccionario("mx"))
    for texto in ("México", "Ciudad de México", "backend developer", "empleo"):
        assert texto in prompt
    assert "Madrid" not in prompt and "M-30" not in prompt
    assert "Spanish" in prompt and "CV: python" in prompt and "Backend Developer" in prompt


def test_prompt_ivan_contiene_sus_categorias():
    p = perfil(categorias=CATEGORIAS_IVAN, zonas=ZONAS_IVAN)
    b = p.busquedas[0]
    prompt = build_prompt(p, b, "cv", JOB, load_diccionario("mx"))
    for k, v in {**CATEGORIAS_IVAN, **ZONAS_IVAN}.items():
        assert f"{k}: {v}" in prompt
    campos = build_schema(CATEGORIAS_IVAN, ZONAS_IVAN).model_fields
    for k in CATEGORIAS_IVAN:
        assert k in campos["categoria"].description
    assert "M-30" in campos["ubicacion"].description


def test_prompt_trunca_descripcion():
    p = perfil()
    job = dict(JOB, description="x" * 20000)
    assert build_prompt(p, p.busquedas[0], "cv", job, load_diccionario("mx")).count("x") <= 8000 + 50


def test_categorias_y_zonas_efectivas():
    p = perfil()
    b = p.busquedas[0]
    cats = categorias_efectivas(p, b)
    assert list(cats) == ["backend developer", "python developer", "otro"]
    zonas = zonas_efectivas(p, b)
    assert set(zonas) == {"ciudad", "zona_metropolitana", "remoto_pais", "fuera"}
    assert "Ciudad de México" in zonas["ciudad"]
    p2 = perfil(categorias=CATEGORIAS_IVAN, zonas=ZONAS_IVAN)
    assert categorias_efectivas(p2, b) == CATEGORIAS_IVAN
    assert zonas_efectivas(p2, b) == ZONAS_IVAN


def test_schema_valores_fuera_de_lista():
    p = perfil()
    S = build_schema(categorias_efectivas(p, p.busquedas[0]), zonas_efectivas(p, p.busquedas[0]))
    e = S(**valores(categoria="frontend", match_score=130, horas_semana=90, ubicacion="marte"))
    assert e.categoria == "otro" and e.match_score == 100 and e.horas_semana is None
    assert e.ubicacion == "ciudad"
    assert S(**valores(categoria="Backend Developer", match_score=-5, horas_semana=40)).categoria == "backend developer"
    assert S(**valores(match_score=-5, horas_semana=40)).match_score == 0
    assert S(**valores(horas_semana=40)).horas_semana == 40


def test_schema_ubicacion_por_defecto_madrid_sin_detalle():
    S = build_schema({"otro": "x"}, ZONAS_IVAN)
    assert S(**valores(categoria="otro", ubicacion="zzz")).ubicacion == "madrid_sin_detalle"
    S2 = build_schema({"otro": "x"}, {"a": "A", "b": "B"})
    assert S2(**valores(categoria="otro", ubicacion="zzz")).ubicacion == "a"


def test_schema_idioma_y_salario():
    S = build_schema({"otro": "x"}, {"ciudad": "c"})
    assert S(**valores(categoria="otro", ubicacion="ciudad", idioma="English and Spanish")).idioma == "Both"
    assert S(**valores(categoria="otro", ubicacion="ciudad", idioma="inglés")).idioma == "English"
    assert S(**valores(categoria="otro", ubicacion="ciudad", idioma="español")).idioma == "Spanish"
    assert S(**valores(categoria="otro", ubicacion="ciudad", idioma="?")).idioma == "Both"
    e = S(**valores(categoria="otro", ubicacion="ciudad", salario_min=1000.0, salario_max=2000.0,
                    salario_moneda="MXN", salario_periodo="month"))
    assert e.salario_periodo == "month" and e.salario_max == 2000.0


def test_schema_aceptado_por_google_genai():
    S = build_schema(CATEGORIAS_IVAN, ZONAS_IVAN)
    cfg = types.GenerateContentConfig(response_schema=S, response_mime_type="application/json")
    assert cfg.response_schema is S


# ---------------------------------------------------------------------------
# generate_structured
# ---------------------------------------------------------------------------
S_TEST = build_schema({"otro": "x"}, {"ciudad": "c"})
OK = S_TEST(**valores(categoria="otro", ubicacion="ciudad"))


class Cliente:
    def __init__(self, respuestas):
        self.respuestas = list(respuestas)
        self.llamadas = []
        self.models = self

    def generate_content(self, model, contents, config):
        self.llamadas.append(model)
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def api_error(code, msg="boom"):
    return APIError(code, {"error": {"code": code, "message": msg, "status": "X"}})


def ok_resp():
    return SimpleNamespace(parsed=OK, text=None)


@pytest.fixture
def sleeps(monkeypatch):
    llamadas = []
    monkeypatch.setattr("jobagent.evaluador.time.sleep", llamadas.append)
    return llamadas


def test_generate_structured_ok():
    c = Cliente([ok_resp()])
    assert generate_structured(c, "p", S_TEST, "m1", "m2") is OK
    assert c.llamadas == ["m1"]


def test_generate_structured_usa_texto_si_no_hay_parsed():
    c = Cliente([SimpleNamespace(parsed=None, text=OK.model_dump_json())])
    assert generate_structured(c, "p", S_TEST, "m1", "m2") == OK


def test_generate_structured_503_reintenta(sleeps):
    c = Cliente([api_error(503), api_error(503), ok_resp()])
    assert generate_structured(c, "p", S_TEST, "m1", "m2") is OK
    assert c.llamadas == ["m1"] * 3
    assert sleeps == [4.0, 8.0]


def test_generate_structured_404_pasa_al_respaldo(sleeps):
    c = Cliente([api_error(404, "not found"), ok_resp()])
    assert generate_structured(c, "p", S_TEST, "m1", "m2") is OK
    assert c.llamadas == ["m1", "m2"]
    assert sleeps == []


def test_generate_structured_503_agotado_pasa_al_respaldo(sleeps):
    c = Cliente([api_error(503)] * 4 + [ok_resp()])
    assert generate_structured(c, "p", S_TEST, "m1", "m2") is OK
    assert c.llamadas == ["m1"] * 4 + ["m2"]


def test_generate_structured_cuota_diaria_ultimo_modelo(sleeps):
    c = Cliente([api_error(429, "Quota exceeded: RequestsPerDay")])
    with pytest.raises(DailyQuotaExhausted):
        generate_structured(c, "p", S_TEST, "m1", "m1")
    assert c.llamadas == ["m1"]


def test_generate_structured_cuota_diaria_prueba_respaldo(sleeps, caplog):
    c = Cliente([api_error(429, "limit per day"), api_error(429, "limit per day")])
    with caplog.at_level(logging.WARNING, logger="jobagent"):
        with pytest.raises(DailyQuotaExhausted):
            generate_structured(c, "p", S_TEST, "m1", "m2")
    assert c.llamadas == ["m1", "m2"]
    assert "Cuota diaria de 'm1' agotada" in caplog.text


def test_generate_structured_error_no_reintentable():
    c = Cliente([api_error(400, "bad")])
    with pytest.raises(APIError):
        generate_structured(c, "p", S_TEST, "m1", "m2")


def test_generate_structured_error_generico_agota(sleeps):
    c = Cliente([ValueError("x")] * 8)
    with pytest.raises(RuntimeError, match="No se pudo generar"):
        generate_structured(c, "p", S_TEST, "m1", "m2")
    assert len(c.llamadas) == 8


def test_constantes():
    assert evaluador.DEFAULT_MODEL == "gemini-3.5-flash-lite"
    assert evaluador.FALLBACK_MODEL == "gemini-3.8-flash"
    assert evaluador.MAX_RETRIES == 4 and evaluador.INITIAL_BACKOFF_SECONDS == 4.0


# ---------------------------------------------------------------------------
# cv_para_gemini
# ---------------------------------------------------------------------------
def test_cv_gemini_obligatorio(tmp_path):
    (tmp_path / "cv.md").write_text("SECRETO nombre completo", "utf-8")
    with pytest.raises(FileNotFoundError) as e:
        load_cv_gemini(tmp_path, perfil())
    assert "cv_para_gemini.md" in str(e.value) and "python3 setup.py" in str(e.value)


def test_cv_gemini_lee_solo_cv_gemini(tmp_path):
    (tmp_path / "cv.md").write_text("SECRETO", "utf-8")
    (tmp_path / "cv_para_gemini.md").write_text("﻿Python, SQL", "utf-8")
    assert load_cv_gemini(tmp_path, perfil()) == "Python, SQL"


def test_cv_gemini_vacio(tmp_path):
    (tmp_path / "cv_para_gemini.md").write_text("  \n", "utf-8")
    with pytest.raises(ValueError, match="vacío"):
        load_cv_gemini(tmp_path, perfil())


def test_categoria_por_defecto_other_en_perfil_ivan():
    S = build_schema(CATEGORIAS_IVAN, ZONAS_IVAN)
    assert S(**valores(categoria="frontend", ubicacion="madrid_centro")).categoria == "other"
    p = perfil(categorias=CATEGORIAS_IVAN, zonas=ZONAS_IVAN)
    prompt = build_prompt(p, p.busquedas[0], "cv", JOB, load_diccionario("mx"))
    assert "'other'" in prompt and "'otro'" not in prompt


def _busq(ciudades, pais="mx"):
    return perfil(busquedas=[dict(id="b1", tipo="empleo", pais=pais, ciudades=ciudades,
                                  puestos=["backend developer"])])


def test_zonas_varias_ciudades_mencionan_todas():
    p = _busq(["Ciudad de México", "Monterrey"])
    b = p.busquedas[0]
    zonas = zonas_efectivas(p, b)
    for z in ("ciudad", "zona_metropolitana", "fuera"):
        assert "Ciudad de México" in zonas[z] and "Monterrey" in zonas[z], z
    prompt = build_prompt(p, b, "cv", JOB, load_diccionario("mx"))
    assert "Monterrey" in prompt and "Remoto" not in prompt


def test_zonas_solo_remoto_sin_ciudad_remoto():
    p = _busq(["Remoto"])
    b = p.busquedas[0]
    zonas = zonas_efectivas(p, b)
    assert set(zonas) == {"ciudad", "zona_metropolitana", "remoto_pais", "fuera"}
    assert all("Remoto" not in v and "Remote" not in v for v in zonas.values())
    assert "not applicable" in zonas["ciudad"] and "not applicable" in zonas["zona_metropolitana"]
    assert "on-site or hybrid" in zonas["fuera"]
    prompt = build_prompt(p, b, "cv", JOB, load_diccionario("mx"))
    assert "Remoto" not in prompt and "fully remote" in prompt


def test_zonas_remoto_primero_describe_la_ciudad():
    p = _busq(["Remoto", "Guadalajara"])
    b = p.busquedas[0]
    zonas = zonas_efectivas(p, b)
    assert "Guadalajara" in zonas["ciudad"] and "Guadalajara" in zonas["zona_metropolitana"]
    assert all("Remoto" not in v for v in zonas.values())
    assert "remote" in zonas["fuera"]          # el remoto en el país no es "fuera"
    assert "acceptable" in zonas["remoto_pais"]
    prompt = build_prompt(p, b, "cv", JOB, load_diccionario("mx"))
    assert "Guadalajara" in prompt and "Remoto" not in prompt


def test_cv_gemini_no_utf8(tmp_path):
    (tmp_path / "cv_para_gemini.md").write_bytes("Iván, Python".encode("cp1252"))
    with pytest.raises(ValueError) as e:
        load_cv_gemini(tmp_path, perfil())
    assert "UTF-8" in str(e.value) and "codec" not in str(e.value)
