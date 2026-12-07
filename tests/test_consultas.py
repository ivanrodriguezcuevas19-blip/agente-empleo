from datetime import date, timedelta

from jobagent.consultas import MAX_CONSULTAS_INDEED, build_consultas, results_wanted, ventana_dias
from jobagent.diccionarios import load_diccionario
from jobagent.perfil import Perfil

HOY = date(2026, 12, 1)

IVAN = [
    "Data Scientist Intern", "Data Science Intern", "Prácticas Data Science", "Prácticas Científico de Datos",
    "Becario Data Scientist", "Prácticas Data Science media jornada", "Data Science Internship part-time",
    "Prácticas Machine Learning", "Beca Data Science", "Prácticas Modelos Predictivos",
    "Becario Machine Learning", "Prácticas Ciencia de Datos",
]


def dics():
    return {p: load_diccionario(p) for p in ("mx", "es", "us")}


def perfil(busquedas, **fuentes):
    f = {"indeed": True, "linkedin": True, "glassdoor": True, "stc": False, "empresas": False}
    f.update(fuentes)
    return Perfil.model_validate({"nombre": "T", "busquedas": busquedas, "fuentes": f})


def busq(**kw):
    base = {"id": "b1", "tipo": "practicas", "pais": "es", "ciudades": ["Madrid"],
            "puestos": ["dev"], "combinar_practicas": False}
    base.update(kw)
    return base


def test_ventana_auto():
    assert ventana_dias("auto", HOY - timedelta(days=1), HOY) == 3
    assert ventana_dias("auto", HOY - timedelta(days=5), HOY) == 7
    assert ventana_dias("auto", HOY - timedelta(days=30), HOY) == 14
    assert ventana_dias("auto", None, HOY) == 14
    assert ventana_dias(3, HOY - timedelta(days=30), HOY) == 3


def test_results_wanted():
    assert results_wanted("indeed", 3) == 15
    assert results_wanted("indeed", 7) == 40
    assert results_wanted("linkedin", 14) == 10


def test_ivan_reproduce_sus_consultas():
    p = perfil([busq(puestos=IVAN)])
    por_site, avisos = build_consultas(p, dics(), {"b1": 3})
    assert avisos == []
    ind = por_site["indeed"]
    assert [c.query for c in ind] == IVAN
    assert all(c.location == "Madrid" and c.country_indeed.lower() == "spain" and not c.is_remote for c in ind)
    assert all(c.hours_old == 72 and c.results_wanted == 15 and c.busqueda_id == "b1" for c in ind)
    li = por_site["linkedin"]
    assert [c.query for c in li] == IVAN
    assert {c.location for c in li} == {"Madrid, Community of Madrid, Spain"}
    assert li[0].results_wanted == 10
    gd = por_site["glassdoor"]
    assert [c.query for c in gd] == IVAN[:6]
    assert {c.location for c in gd} == {"Madrid"}


def test_sweep_glassdoor_usa_todas():
    p = perfil([busq(puestos=IVAN)])
    por_site, _ = build_consultas(p, dics(), {"b1": 14}, sweep=True)
    assert len(por_site["glassdoor"]) == 12


def test_fuentes_desactivadas():
    p = perfil([busq()], linkedin=False, glassdoor=False)
    por_site, _ = build_consultas(p, dics(), {"b1": 3})
    assert not por_site.get("linkedin") and not por_site.get("glassdoor")
    assert len(por_site["indeed"]) == 1


def test_solo_remoto():
    p = perfil([busq(pais="mx", ciudades=["Remoto"])])
    por_site, _ = build_consultas(p, dics(), {"b1": 7})
    todas = [c for cs in por_site.values() for c in cs]
    assert todas
    assert all(c.is_remote and c.location == "Mexico" for c in todas)
    assert not any(c.location == "Remoto" for c in todas)


def test_remote_ingles_us():
    p = perfil([busq(pais="us", ciudades=["remote"])])
    por_site, _ = build_consultas(p, dics(), {"b1": 7})
    assert all(c.is_remote and c.location == "United States" for c in por_site["indeed"])


def test_combinar_practicas():
    p = perfil([busq(pais="mx", ciudades=["CDMX"], puestos=["backend developer"], combinar_practicas=True)])
    q = [c.query for c in build_consultas(p, dics(), {"b1": 7})[0]["indeed"]]
    assert "becario backend developer" in q and "backend developer" in q
    p = perfil([busq(pais="mx", tipo="empleo", ciudades=["CDMX"], puestos=["backend developer"],
                     combinar_practicas=True)])
    q = [c.query for c in build_consultas(p, dics(), {"b1": 7})[0]["indeed"]]
    assert q == ["backend developer"]


def test_combinar_quita_asteriscos():
    p = perfil([busq(pais="es", puestos=["x"], combinar_practicas=True)])
    q = [c.query for c in build_consultas(p, dics(), {"b1": 7})[0]["indeed"]]
    assert "prácticas x" in q and not any("*" in s for s in q)


def test_recorte_y_aviso():
    b1 = busq(pais="mx", ciudades=["CDMX", "Guadalajara", "Monterrey"],
              puestos=["a", "b", "c", "d", "f"], combinar_practicas=True)
    b2 = busq(id="b2", pais="mx", ciudades=["CDMX", "Monterrey"], puestos=["e"], combinar_practicas=False)
    por_site, avisos = build_consultas(perfil([b1, b2]), dics(), {"b1": 7, "b2": 7})
    assert len(por_site["indeed"]) == MAX_CONSULTAS_INDEED
    assert len(avisos) == 1 and "Indeed" in avisos[0]
    assert "«b1» pierde 2 de 30" in avisos[0] and "«b2»" not in avisos[0]   # b2 (2 consultas) cabe entera


def test_termino_principal_por_pais():
    assert load_diccionario("es").termino_principal == "prácticas"
    assert load_diccionario("mx").termino_principal == "becario"
    assert load_diccionario("us").termino_principal == "intern"


def test_combinar_practicas_usa_termino_principal():
    esperado = {"es": ("Madrid", "prácticas data analyst"), "mx": ("Ciudad de México", "becario data analyst"),
                "us": ("New York, NY", "intern data analyst")}
    for pais, (ciudad, combinada) in esperado.items():
        p = perfil([busq(pais=pais, ciudades=[ciudad], puestos=["data analyst"], combinar_practicas=True)])
        por_site, _ = build_consultas(p, dics(), {"b1": 3})
        assert [c.query for c in por_site["indeed"]] == ["data analyst", combinada], pais


def test_ivan_sin_combinar_no_cambia():
    p = perfil([busq(puestos=IVAN)])
    por_site, _ = build_consultas(p, dics(), {"b1": 3})
    assert [c.query for c in por_site["indeed"]] == IVAN


# ---------------- Hito 2, Task 2: recorte repartido y avisos con el id ----------------
def _puestos(prefijo, n):
    return [f"{prefijo}{i:02d}" for i in range(n)]


def test_recorte_reparte_entre_busquedas():
    a = busq(id="a", puestos=_puestos("a", 20))
    b = busq(id="b", puestos=_puestos("b", 20))
    por_site, _ = build_consultas(perfil([a, b], linkedin=False, glassdoor=False), dics(), {"a": 7, "b": 7})
    qs = [c.query for c in por_site["indeed"]]
    assert len(qs) == 30
    assert qs == _puestos("a", 15) + _puestos("b", 15)       # 15 y 15, orden original dentro de cada una


def test_aviso_nombra_busqueda():
    a = busq(id="a", puestos=_puestos("a", 5))
    b = busq(id="b", puestos=_puestos("b", 40))
    por_site, avisos = build_consultas(perfil([a, b], linkedin=False, glassdoor=False), dics(), {"a": 7, "b": 7})
    assert [c.query for c in por_site["indeed"]] == _puestos("a", 5) + _puestos("b", 25)
    assert len(avisos) == 1 and "«b» pierde 15 de 40" in avisos[0] and "«a»" not in avisos[0]


def test_aviso_duplicado_ventanas_distintas():
    a = busq(id="a", puestos=["x", "y"])
    b = busq(id="b", puestos=["x", "y", "z"])
    por_site, avisos = build_consultas(perfil([a, b]), dics(), {"a": 3, "b": 14})
    assert [(c.busqueda_id, c.query) for c in por_site["indeed"]] == [("a", "x"), ("a", "y"), ("b", "z")]
    assert len(avisos) == 1                                    # uno por pareja, no por consulta ni por sitio
    assert "«a»" in avisos[0] and "«b»" in avisos[0] and "3" in avisos[0] and "14" in avisos[0]
    assert "se usa la de «a»" in avisos[0]


def test_duplicado_misma_ventana_sin_aviso():
    a, b = busq(id="a", puestos=["x"]), busq(id="b", puestos=["x"])
    _, avisos = build_consultas(perfil([a, b]), dics(), {"a": 7, "b": 7})
    assert avisos == []


def test_duplicado_recortado_en_la_primera_lo_conserva_la_segunda():
    # Gemini: "k" es la última de "a"; si se descartara de "b" antes de recortar, se perdería del todo.
    a = busq(id="a", puestos=_puestos("a", 24) + ["k"])
    b = busq(id="b", puestos=["k"] + _puestos("b", 10))   # 25 + 10 únicas > 30
    por_site, _ = build_consultas(perfil([a, b], linkedin=False, glassdoor=False), dics(), {"a": 7, "b": 7})
    qs = [c.query for c in por_site["indeed"]]
    assert len(qs) == 30 and qs.count("k") == 1


def test_misma_ciudad_en_distinto_pais_no_es_duplicado():
    a = busq(id="a", pais="es", ciudades=["Springfield"], puestos=["dev"])
    b = busq(id="b", pais="mx", ciudades=["Springfield"], puestos=["dev"])
    por_site, avisos = build_consultas(perfil([a, b]), dics(), {"a": 3, "b": 14})
    assert [c.busqueda_id for c in por_site["indeed"]] == ["a", "b"] and avisos == []


def test_glassdoor_tambien_reparte():
    a = busq(id="a", puestos=_puestos("a", 6))
    b = busq(id="b", puestos=_puestos("b", 3))
    por_site, avisos = build_consultas(perfil([a, b]), dics(), {"a": 7, "b": 7})
    assert [c.query for c in por_site["glassdoor"]] == _puestos("a", 3) + _puestos("b", 3)
    assert avisos == []                                        # el tope de Glassdoor es fijo y no avisa (como hoy)
