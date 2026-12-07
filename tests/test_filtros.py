import re

import pandas as pd
import pytest

from jobagent.diccionarios import CiudadInfo, ciudad_info, load_diccionario
from jobagent.filtros import (fuera_de_pais, location_ok, looks_senior, merge_sources, metro_ok, otra_ciudad, prefilter_reason,
                              reglas_para, title_rank)
from jobagent.almacen import normalize_url, clean_str
from jobagent.perfil import Busqueda

PAD = " Somos una empresa líder en el sector con sede en Madrid y un equipo internacional. " * 4


def busq(**kw):
    base = dict(id="b1", tipo="practicas", pais="es", ciudades=["Madrid"], puestos=["Data Science"],
                horas_max_semana=30)
    base.update(kw)
    return Busqueda(**base)


def reglas_ivan(**kw):
    return reglas_para(busq(**kw), load_diccionario("es"), {})


@pytest.mark.parametrize("title,desc,expected", [
    ("Prácticas Data Science", "Ofrecemos prácticas remuneradas de 40 horas semanales en el equipo de datos." + PAD, "40 h"),
    ("Data Science Intern", "Internship, 40 hours per week, Monday to Friday, with our ML team." + PAD, "40 h"),
    ("Becario/a IA", "Beca de 6 meses. Jornada de 40h/semana de lunes a viernes." + PAD, "40 h"),
    ("Becario/a IA", "Beca de 6 meses. 40 h. semanales en horario de oficina." + PAD, "40 h"),
    ("Beca Análisis", "Jornada completa de 37,5 horas... jornada de 38 horas en verano." + PAD, "38 h"),
    ("Prácticas Data Science", "Prácticas de 20-40 horas semanales según tu horario del máster." + PAD, None),
    ("Prácticas Data Science", "Jornada de 40 horas o media jornada para estudiantes de máster." + PAD, None),
    ("Prácticas Data Science", "Prácticas de 25 horas semanales compatibles con el máster." + PAD, None),
    ("Data Science Intern", "40 hours per week, but part-time is possible for master students." + PAD, None),
    ("Profesor/a de Biología", "Buscamos docente con al menos 3 años de experiencia en secundaria." + PAD, "no menciona"),
    ("AWS Cloud Engineer", "You have 5+ years of experience with AWS and Terraform." + PAD, "no menciona"),
    ("Analista de Desarrollo", "Contrato indefinido, incorporación inmediata." + PAD, "no menciona"),
    ("JOBMadrid'26", "Programa para estudiantes de último curso o recién titulados; 2 años de formación." + PAD, None),
    ("Junior de Modelos y Riesgo de Credito", "Beca en el área de riesgos, firma de convenio con tu universidad." + PAD, None),
    ("Inversión TMT & Data Science", "Prácticas en el equipo de inversión, 6 meses." + PAD, None),
    ("Data Scientist", "Modelos predictivos con Python y SQL en un equipo pequeño." + PAD, None),
    ("Data Scientist", "Corta.", None),
    ("Data Scientist", "", None),
    ("Graduate Programme 2027: Applied AI Engineer", "Graduate programme for 2026 graduates, 2 years rotation." + PAD, None),
])
def test_prefilter_reason(title, desc, expected):
    got = prefilter_reason(title, desc, reglas_ivan())
    if expected is None:
        assert got is None, got
    else:
        assert got and expected in got, got


def test_prefilter_respects_configured_hours():
    desc = "Prácticas de 35 horas semanales en el equipo de datos." + PAD
    assert prefilter_reason("Prácticas", desc, reglas_ivan())
    assert prefilter_reason("Prácticas", desc, reglas_ivan(horas_max_semana=40)) is None
    assert prefilter_reason("Prácticas", desc, reglas_ivan(horas_max_semana=None)) is None


def test_regla_experiencia_solo_para_practicas():
    desc = "You have 5 years experience with AWS and Terraform." + PAD
    assert prefilter_reason("Cloud Engineer", desc, reglas_ivan(tipo="practicas"))
    assert prefilter_reason("Cloud Engineer", desc, reglas_ivan(tipo="empleo")) is None


def test_palabras_extra_amplian_la_base_y_excluir_la_senioridad():
    r = reglas_ivan(palabras_practicas=["stage"], excluir=["freelance"])
    assert r.intern_re.search("stage data") and r.intern_re.search("becario")
    assert looks_senior("Freelance Data Scientist", r) and looks_senior("Senior Data Scientist", r)
    assert not looks_senior("Senior Data Intern", r)
    assert not looks_senior("Data Scientist", r)


def test_senior_excepcion_por_subcadena_como_ivan():
    r = reglas_ivan()
    assert looks_senior("International Senior Manager", r) is False
    assert looks_senior("Senior Data Scientist", r) is True
    orig_exc = _INTERN_TITLE                                            # agent.py desde 159962e
    orig_sen = re.compile(r"\b(senior|sr\.?|lead|manager|head|director|principal|staff|jefe|responsable)\b", re.I)
    for t in ["International Senior Manager", "Senior Data Scientist", "Internal Lead", "Becarios Senior", "Jefe de Prácticas",
              "Sr. Analyst", "Beca Lead", "Estudiante Manager", "Trainee Director", "Data Analyst",
              "Student Assistant – Head of Data Office", "Abeca Lead"]:
        assert looks_senior(t, r) == (False if orig_exc.search(t) else bool(orig_sen.search(t))), t
    assert looks_senior("International Senior Manager", reglas_para(busq(), load_diccionario("es"),
                                                                    {"senior_excepcion": "zzz"})) is True


def test_senior_equivale_a_ivan():
    orig = re.compile(r"\b(senior|sr\.?|lead|manager|head|director|principal|staff|jefe|responsable)\b", re.I)
    r = reglas_ivan()
    for t in ["Senior Data Scientist", "Sr. Analyst", "Lead ML", "Head of Data", "Jefe de Equipo", "Staffing Analyst",
              "Data Scientist", "Principal Engineer", "Responsable de datos", "Prácticas Manager"]:
        interno = _INTERN_TITLE.search(t)
        assert looks_senior(t, r) == (bool(orig.search(t)) and not interno), t


_DS_TITLE = re.compile(r"data scien|ciencia de datos|cient[ií]fic\w* de datos|machine learning|\bml\b|"
                       r"applied scien|modelo\w* predictiv|\bquant", re.IGNORECASE)
_INTERN_TITLE = re.compile(r"intern|pr[aá]cticas|becari|\bbeca|trainee|estudiante|student", re.IGNORECASE)


def test_title_rank_equivale_a_ivan():
    r = reglas_para(busq(), load_diccionario("es"), {"rank_1": _DS_TITLE.pattern, "rank_2": _INTERN_TITLE.pattern})
    for t in ["Data Science Intern", "Data Scientist", "Prácticas Marketing", "Contable",
              "Becario Machine Learning", "Quant Intern"]:
        assert title_rank(t, r) == 2 * bool(_DS_TITLE.search(t)) + bool(_INTERN_TITLE.search(t)), t
    assert title_rank("Becario Machine Learning", r) == 3 and title_rank("Contable", r) == 0


def test_title_rank_por_defecto():
    r = reglas_ivan(puestos=["Data Scientist"])
    assert title_rank("Data Scientist Intern", r) == 3
    assert title_rank("Prácticas Marketing", r) == 1
    assert title_rank("Data Scientist", reglas_ivan(tipo="empleo", puestos=["Data Scientist"])) == 1


def _df(rows):
    return pd.DataFrame(rows)


def test_merge_gana_descripcion_larga():
    pend = _df([{"title": "Data Intern", "company": "X", "job_url": "https://ex.com/j/1?utm=a", "description": "",
                 "busqueda_id": "b1"}])
    li = _df([{"title": "Data Intern", "company": "X", "job_url": "https://ex.com/j/1", "description": "d" * 800,
               "busqueda_id": "b1"}])
    out = merge_sources(pend, li, rank=lambda t, b: 0)
    assert len(out) == 1 and len(out.iloc[0]["description"]) == 800


def test_merge_misma_oferta_dos_busquedas():
    a = _df([{"title": "T", "company": "C", "job_url": "https://ex.com/j/1", "description": "abc", "busqueda_id": "uno"}])
    b = _df([{"title": "T", "company": "C", "job_url": "https://ex.com/j/1", "description": "abc", "busqueda_id": "dos"}])
    out = merge_sources(a, b, rank=lambda t, bid: 0)
    assert len(out) == 1 and out.iloc[0]["busqueda_id"] == "uno"


def test_merge_descripcion_larga_conserva_busqueda_del_primero():
    a = _df([{"title": "T", "company": "C", "job_url": "https://ex.com/j/1", "description": "", "busqueda_id": "es-1"}])
    b = _df([{"title": "T", "company": "C", "job_url": "https://ex.com/j/1", "description": "d" * 800,
              "busqueda_id": "us-1"}])
    out = merge_sources(a, b, rank=lambda t, bid: 0)
    assert len(out) == 1 and len(out.iloc[0]["description"]) == 800 and out.iloc[0]["busqueda_id"] == "es-1"


def test_merge_titulo_empresa_orden_y_sin_busqueda_id():
    a = _df([{"title": "Analista", "company": "A", "job_url": "", "description": "x"},
             {"title": "Data Intern", "company": "B", "job_url": "https://b.com/1", "description": "x"}])
    b = _df([{"title": "ANALISTA", "company": "a", "job_url": "", "description": "xx"}])
    seen = []
    out = merge_sources(a, b, None, rank=lambda t, bid: (seen.append(bid), int("intern" in t.lower()))[1])
    assert list(out["title"]) == ["Data Intern", "Analista"] and set(seen) == {""}
    assert merge_sources(None, rank=lambda t, b: 0).empty


def test_location_mx_us():
    mx, us, es = load_diccionario("mx"), load_diccionario("us"), load_diccionario("es")
    assert location_ok("Roma Norte, DIF, Mexico", "mx", "Ciudad de México", mx) == (True, True)
    assert metro_ok("Roma Norte, DIF, Mexico", "mx", "Ciudad de México", mx)
    assert location_ok("El Salto, JAL, Mexico", "mx", "Guadalajara", mx) == (True, False)
    assert metro_ok("El Salto, JAL, Mexico", "mx", "Guadalajara", mx)
    assert metro_ok("Weehawken, NJ, USA", "us", "New York, NY", us)
    assert location_ok("Brooklyn, NY, USA", "us", "New York, NY", us) == (True, True)
    assert location_ok("Madrid, Spain", "mx", "Ciudad de México", mx) == (False, False)
    assert not metro_ok("Madrid, Spain", "mx", "Ciudad de México", mx)
    assert location_ok("Albuquerque, New Mexico, USA", "mx", "Ciudad de México", mx) == (False, False)
    assert location_ok("Remote, Mexico", "mx", "Remoto", mx, is_remote=True) == (True, True)
    assert location_ok("Madrid, Spain", "es", "Madrid", es) == (True, True)
    assert location_ok("Barcelona, Spain", "es", "Madrid", es) == (True, False)


def test_ciudad_no_listada_usa_fallback():
    mx = load_diccionario("mx")
    assert ciudad_info(mx, "ciudad de mexico").jobspy["linkedin"] == "Mexico City, Mexico"
    info = ciudad_info(mx, "Mérida")
    assert info == CiudadInfo(alias=["Mérida"], metro=[], jobspy={"indeed": "Mérida", "linkedin": "Mérida",
                                                                 "glassdoor": "Mérida"})
    assert location_ok("Merida, Yucatan, Mexico", "mx", "Mérida", mx) == (True, True)


def test_diccionarios_cargan():
    es = load_diccionario("es")
    assert es.ciudades["Madrid"].jobspy == {"indeed": "Madrid", "glassdoor": "Madrid",
                                            "linkedin": "Madrid, Community of Madrid, Spain"}
    assert es.country_indeed == "spain" and es.nombre_pais == "Spain"
    assert load_diccionario("us").country_indeed == "usa" and load_diccionario("mx").moneda == "MXN"


_INTERN_HINT = re.compile(
    r"\bintern(ship)?s?\b|practicas|becari[oa]s?|\bbecas?\b|trainee|\bestudiantes?\b|\bstudents?\b|convenio|"
    r"fin de (grado|master)|\btf[mg]\b|graduate program|working student|werkstudent|apprentice", re.I)


def _n(t):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c)).lower()


def test_intern_re_equivale_a_intern_hint():
    r = reglas_ivan()
    palabras = ["traineeship", "apprenticeship", "registered apprenticeships", "Werkstudentin", "Werkstudenten",
                "prácticas", "convenios", "internship", "interns", "internships", "internacional", "internal",
                "becarias", "becario", "becarios", "beca", "becas", "estudiantes", "estudiante", "students", "student",
                "TFM", "TFMs", "tfg", "fin de máster", "fin de grado", "graduate programme", "Graduate Program",
                "working student", "working students", "malas practicas", "subbecas", "interno", "intern.", "trainees",
                "convenio", "becar", "becariado", "probecarios", "becarias", "studentship", "Data-Intern", "pre-practicas"]
    for w in palabras:
        t = _n(w)
        assert bool(r.intern_re.search(t)) == bool(_INTERN_HINT.search(t)), w


def test_normalizacion_identica_a_original():
    pad = " Texto de relleno sin valor alguno para alargar la descripcion." * 6
    r = reglas_ivan()
    assert prefilter_reason("Prácticas", "Prácticas de 40 horas a la\nsemana en oficina." + pad, r) is None
    assert prefilter_reason("Ingeniero", "Contrato\nindefinido, 5 meses." + pad, r) is None
    assert prefilter_reason("Prácticas", "Prácticas de 40 h/semana, media\njornada posible." + pad, r)
    assert prefilter_reason("Prácticas", "Prácticas de 40 h/semana en oficina." + pad, r)
    # el umbral de 300 se mide sin colapsar espacios
    assert prefilter_reason("Prácticas", "Prácticas 40 h/semana" + " " * 285, r)
    rr = reglas_para(busq(), load_diccionario("es"), {"rank_1": _DS_TITLE.pattern, "rank_2": _INTERN_TITLE.pattern})
    t = "Data  Science intern"
    assert title_rank(t, rr) == 2 * bool(_DS_TITLE.search(_n(t))) + bool(_INTERN_TITLE.search(_n(t))) == 1


def test_merge_conserva_fila_primera_literal():
    pend = _df([{"title": "Data Intern", "company": "X", "job_url": "https://ex.com/j/1", "description": "",
                 "busqueda_id": "es-1", "pending_tries": 2, "queued_at": "2026-11-20"}])
    li = _df([{"title": "Data Intern", "company": "X", "job_url": "https://ex.com/j/1", "description": "d" * 800,
               "busqueda_id": "us-1"}])
    out = merge_sources(pend, li, rank=lambda t, b: 0)
    assert len(out) == 1
    row = out.iloc[0]
    assert row["pending_tries"] == 2 and row["queued_at"] == "2026-11-20"
    assert len(row["description"]) == 800 and row["busqueda_id"] == "es-1"


def test_merge_busqueda_id_vacio_del_primero_no_se_rellena():
    a = _df([{"title": "T", "company": "C", "job_url": "https://ex.com/1", "description": "a", "busqueda_id": None}])
    b = _df([{"title": "T", "company": "C", "job_url": "https://ex.com/1", "description": "bb", "busqueda_id": "dos"}])
    out = merge_sources(a, b, rank=lambda t, bid: 0)
    assert len(out) == 1 and clean_str(out.iloc[0]["busqueda_id"]) == "" and out.iloc[0]["description"] == "bb"


def _merge_original(*frames, rank):
    frames = [f for f in frames if f is not None and not f.empty]
    df = pd.concat(frames, ignore_index=True)
    df["normalized_url"] = df["job_url"].map(lambda u: normalize_url(clean_str(u)))
    df["_key"] = (df["title"].map(lambda t: clean_str(t).lower()) + "|"
                  + df["company"].map(lambda c: clean_str(c).lower()))
    no_url = df["normalized_url"] == ""
    df = pd.concat([df[~no_url].drop_duplicates(subset=["normalized_url"]), df[no_url]])
    df = df.drop_duplicates(subset=["_key"])
    df["_rank"] = df["title"].map(lambda t: rank(clean_str(t)))
    df = df.sort_values("_rank", ascending=False, kind="stable").drop(columns=["_key", "_rank"])
    return df.reset_index(drop=True)


def test_merge_orden_identico_al_original():
    a = _df([
        {"title": "Sin URL A", "company": "A", "job_url": "", "description": "x"},
        {"title": "Con URL B", "company": "B", "job_url": "https://b.com/1", "description": "x"},
        {"title": "Sin URL A", "company": "A", "job_url": "https://a.com/9", "description": "x"},
        {"title": "Con URL C", "company": "C", "job_url": "https://c.com/1", "description": "x"},
    ])
    b = _df([
        {"title": "Sin URL D", "company": "D", "job_url": "", "description": "x"},
        {"title": "Con URL B", "company": "B", "job_url": "https://b.com/1/", "description": "x"},
        {"title": "Con URL E", "company": "E", "job_url": "https://e.com/1", "description": "x"},
    ])
    nuevo = merge_sources(a, b, rank=lambda t, bid: 0)
    viejo = _merge_original(a, b, rank=lambda t: 0)
    assert list(nuevo["title"]) == list(viejo["title"])
    assert list(nuevo["job_url"]) == list(viejo["job_url"])


def test_otra_ciudad():
    es = load_diccionario("es")
    assert otra_ciudad("Barcelona", "Madrid", es) is True
    assert otra_ciudad("Madrid o Barcelona", "Madrid", es) is False
    assert otra_ciudad("Remoto, España", "Madrid", es) is False
    assert otra_ciudad("Spain", "Madrid", es) is False
    assert otra_ciudad("Lisboa", "Madrid", es) is True
    assert otra_ciudad("Cataluña", "Madrid", es) is True


@pytest.mark.parametrize("location,esperado", [
    ("Remoto", False), ("NLE", False), ("Austin, TX, USA", True), ("Monterrey, NLE, Mexico", False),
    ("Remote, USA", False), ("", False), ("Ciudad de México, DIF, Mexico", False),
])
def test_fuera_de_pais_mx(location, esperado):
    """R25: solo si nombra otro país (no_pais), ningún término del país y no es remoto."""
    assert fuera_de_pais(location, load_diccionario("mx")) is esperado


def test_fuera_de_pais_us():
    us = load_diccionario("us")
    assert fuera_de_pais("Toronto, ON, Canada", us) is True
    assert fuera_de_pais("New York, NY, USA", us) is False


def test_plurales_mx_us_y_title_rank_sobre_titulo_original():
    mx = reglas_para(busq(pais="mx"), load_diccionario("mx"), {})
    us = reglas_para(busq(pais="us"), load_diccionario("us"), {})
    assert mx.intern_re.search("trainees") and mx.intern_re.search("residencias profesionales")
    assert us.intern_re.search("co-ops")
    r = reglas_para(busq(), load_diccionario("es"), {"rank_1": _DS_TITLE.pattern, "rank_2": _INTERN_TITLE.pattern})
    t = "Data scíence"
    assert title_rank(t, r) == 2 * bool(_DS_TITLE.search(t)) + bool(_INTERN_TITLE.search(t)) == 0
    assert title_rank("Prácticas Marketing", reglas_ivan()) == 1


# SENIOR_TITLE_PATTERN copiado literal de agent.py:147-150.
SENIOR_TITLE_PATTERN = re.compile(
    r"\b(senior|sr\.?|lead|manager|head|director|principal|staff|jefe|responsable)\b",
    re.IGNORECASE,
)


def test_senior_del_perfil_sobre_titulo_original_como_agent():
    r = reglas_para(busq(), load_diccionario("es"), {"senior": SENIOR_TITLE_PATTERN.pattern})
    assert looks_senior("Científico de Datos Sénior", r) is False
    assert looks_senior("Data Scientist Sénior (H/M)", r) is False
    assert looks_senior("Senior Data Scientist", r) is True
    exc = re.compile(r"intern|prácticas|practicas|becari|beca|trainee|estudiante", re.IGNORECASE)
    for t in ["Científico de Datos Sénior", "Data Scientist Sénior (H/M)", "Senior Data Scientist", "Sr. Analyst",
              "Jefe de Equipo", "Jéfe de Datos", "Responsable de Análisis", "Dirección Principal", "Staffing Analyst",
              "Head of Data", "Prácticas Manager", "Data Analyst", "Lead ML Engineer", "Mánager de Datos"]:
        esperado = False if exc.search(t) else bool(SENIOR_TITLE_PATTERN.search(t))
        assert looks_senior(t, r) == esperado, t


def test_senior_del_diccionario_sigue_sin_tildes():
    assert looks_senior("Científico de Datos Sénior", reglas_ivan()) is True


@pytest.mark.parametrize("pais", ["es", "mx", "us"])
def test_student_no_es_senior(pais):
    # agent.py (159962e): looks_senior usa _INTERN_TITLE, que incluye "student".
    r = reglas_para(busq(pais=pais), load_diccionario(pais), {})
    assert looks_senior("Student Assistant – Head of Data Office", r) is False
    assert looks_senior("Head of Data", r) is True

