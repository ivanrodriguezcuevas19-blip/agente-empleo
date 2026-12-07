from types import SimpleNamespace

from jobagent.evaluador import build_schema, categorias_efectivas, zonas_efectivas
from jobagent.perfil import Busqueda, Perfil, Prioridad
from jobagent.prioridad import (categoria_principal, pesos_para, prioridad, red_flags_salario, salario_mensual,
                                salario_texto)

CAT_IVAN = {"data_science": "ds", "ml_engineering": "ml", "quant": "q", "data_engineering": "de",
            "data_analytics": "da", "other": "o"}
ZONAS_IVAN = {"madrid_centro": "a", "madrid_sin_detalle": "b", "remote_spain": "c", "madrid_periferia": "d",
              "outside_madrid": "e"}
PRIO_IVAN = {"categoria": {"data_science": 25, "ml_engineering": 8, "quant": 10, "data_engineering": 0,
                           "data_analytics": -10, "other": -10},
             "ubicacion": {"madrid_centro": 8, "madrid_sin_detalle": 4, "remote_spain": 3, "madrid_periferia": 2,
                           "outside_madrid": -25},
             "categorias_principales": ["data_science", "quant", "ml_engineering"]}


def perfil(pais="mx", **bkw):
    b = dict(id="b1", tipo="empleo", pais=pais, ciudades=["X"], puestos=["backend", "python"])
    b.update(bkw)
    return Perfil.model_validate(dict(nombre="A", fuentes="auto", busquedas=[b]))


def ev(**kw):
    base = dict(match_score=80, categoria="backend", ubicacion="ciudad", salario_min=None, salario_max=None,
                salario_moneda=None, salario_periodo=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_ivan_misma_prioridad():
    p = perfil("es", salario_objetivo=1000)
    p = p.model_copy(update=dict(categorias=CAT_IVAN, zonas=ZONAS_IVAN, prioridad=Prioridad(**PRIO_IVAN)))
    b = p.busquedas[0]
    pesos = pesos_para(p, b)
    e = ev(categoria="data_science", ubicacion="madrid_centro", match_score=80)
    mensual = salario_mensual(ev(salario_min=800, salario_moneda="EUR", salario_periodo="month"), {}, "EUR")
    assert mensual == 800
    assert prioridad(e, mensual, b, pesos) == 97.0
    assert categoria_principal(e, pesos) and not categoria_principal(ev(categoria="other"), pesos)


def test_defaults_puestos_y_zonas():
    p = perfil()
    pesos = pesos_para(p, p.busquedas[0])
    assert pesos.categoria == {"backend": 10, "python": 5, "otro": -10}
    assert pesos.ubicacion["fuera"] == -25 and pesos.match == 0.6 and pesos.salario_max == 20
    assert categoria_principal(ev(categoria="python"), pesos)
    assert not categoria_principal(ev(categoria="otro"), pesos)


def test_zonas_propias_sin_override_cero():
    p = perfil().model_copy(update=dict(zonas={"z1": "x"}))
    pesos = pesos_para(p, p.busquedas[0])
    assert prioridad(ev(ubicacion="z1"), None, p.busquedas[0], pesos) == 0.6 * 80 + 10


def test_moneda_distinta_no_puntua():
    row = dict(min_amount=2500, max_amount=2500, interval="monthly", currency="USD")
    assert salario_mensual(ev(), row, "MXN") is None
    assert "USD" in salario_texto(ev(), row)
    assert salario_texto(ev(), row) == "2,500 USD/mes"


def test_jobspy_primero_y_factores():
    row = dict(min_amount=12000, max_amount=12000, interval="yearly", currency="MXN")
    e = ev(salario_min=50000, salario_moneda="MXN", salario_periodo="month")
    assert salario_mensual(e, {**row, "min_amount": 240000, "max_amount": 240000}, "MXN") == 20000
    assert salario_mensual(e, {}, "MXN") == 50000
    assert salario_mensual(ev(salario_min=100, salario_moneda="MXN", salario_periodo="hour"), {}, "MXN") == 16000


def test_rango_de_cordura():
    assert salario_mensual(ev(salario_min=5, salario_moneda="MXN", salario_periodo="month"), {}, "MXN") is None
    assert salario_mensual(ev(salario_min=60000, salario_moneda="USD", salario_periodo="month"), {}, "USD") is None


def test_texto_rango_y_vacio():
    e = ev(salario_min=30000, salario_max=40000, salario_moneda="MXN", salario_periodo="month")
    assert salario_texto(e, {}) == "30,000–40,000 MXN/mes"
    assert salario_texto(ev(), {}) == "no indicado"


def test_objetivo_por_minimo():
    p = perfil(salario_minimo=10000)
    b = p.busquedas[0]
    pesos = pesos_para(p, b)
    base = prioridad(ev(categoria="otro"), None, b, pesos)
    assert prioridad(ev(categoria="otro"), 15000, b, pesos) == round(base + 20, 1)


def test_sin_salarios_definidos_cero():
    p = perfil()
    b = p.busquedas[0]
    pesos = pesos_para(p, b)
    assert prioridad(ev(categoria="otro"), 99999, b, pesos) == prioridad(ev(categoria="otro"), None, b, pesos)


def test_override_match_y_salario_max():
    p = perfil(salario_objetivo=1000).model_copy(update=dict(prioridad=Prioridad(match=1.0, salario_max=10)))
    b = p.busquedas[0]
    assert prioridad(ev(categoria="otro", ubicacion="fuera"), 1000, b, pesos_para(p, b)) == 80 - 10 - 25 + 10


def test_por_debajo_del_minimo_es_red_flag():
    b = perfil(salario_minimo=10000).busquedas[0]
    assert red_flags_salario(8000, b) == ["Sueldo por debajo de tu mínimo (8.000 MXN/mes < 10.000)"]
    assert red_flags_salario(12000, b) == []
    assert red_flags_salario(None, b) == []
