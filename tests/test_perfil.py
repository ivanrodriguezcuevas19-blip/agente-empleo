from pathlib import Path

import pytest

from jobagent.diccionarios import load_diccionario
from jobagent.perfil import PerfilError, fuentes_por_defecto, load_perfil

RAIZ = Path(__file__).resolve().parent.parent


def escribir(tmp_path, texto, encoding="utf-8"):
    p = tmp_path / "perfil.yaml"
    p.write_text(texto, encoding=encoding)
    return p


BASE = """\
nombre: "Ana"
busquedas:
  - tipo: empleo
    pais: {pais}
    ciudades: ["X"]
    puestos: ["dev"]
{extra}"""


def perfil_txt(pais="mx", extra=""):
    return BASE.format(pais=pais, extra=extra)


def test_ejemplo_carga():
    p = load_perfil(RAIZ / "perfil.ejemplo.yaml")
    assert p.busquedas[0].pais == "mx"
    assert p.fuentes.linkedin is True
    assert p.fuentes.glassdoor is False
    assert p.linkedin.max_busquedas == 4


def test_fuentes_auto_es_incluye_glassdoor_y_stc_solo_si_se_pide(tmp_path):
    p = load_perfil(escribir(tmp_path, perfil_txt("es", "fuentes: auto\n")))   # ciudades: ["X"]
    assert p.fuentes.glassdoor and not p.fuentes.stc
    madrid = perfil_txt("es").replace('["X"]', '["Madrid", "Remoto"]')
    assert not load_perfil(escribir(tmp_path, madrid)).fuentes.stc   # STC = prácticas de datos/IA: no para todos
    assert load_perfil(escribir(tmp_path, madrid + "fuentes: {stc: true}\n")).fuentes.stc


def test_stc_solo_madrid(tmp_path):
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, perfil_txt("es", "fuentes: {stc: true}\n")))
    assert "stc" in str(e.value) and "Madrid" in str(e.value)


def test_eventos_ya_no_existe(tmp_path):
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, perfil_txt("mx", "eventos: false\n")))
    assert "eventos" in str(e.value) and "ya no existe" in str(e.value)


EMPRESAS = """\
empresas:
  - {id: cabify, company: Cabify, kind: greenhouse, tokens: [cabify], verified: true}
  - {id: bbva, company: BBVA, kind: workday, host: bbva.wd3.myworkdayjobs.com, tenant: bbva, sites: [BBVA]}
  - {id: amazon, company: Amazon, kind: amazon, pais: mx, consultas: [backend]}
"""


def test_empresas_formato_de_produccion_y_auto(tmp_path):
    p = load_perfil(escribir(tmp_path, perfil_txt("mx", EMPRESAS)))
    assert p.fuentes.empresas is True                       # con empresas en la lista, auto las activa
    assert [e.pais for e in p.empresas] == ["mx", "mx", "mx"]   # por defecto, el país de la primera búsqueda
    assert p.empresas[0].fuente() == {"id": "cabify", "company": "Cabify", "kind": "greenhouse",
                                      "tokens": ["cabify"], "verified": True}
    assert load_perfil(escribir(tmp_path, perfil_txt("mx"))).fuentes.empresas is False


@pytest.mark.parametrize("entrada, esperado", [
    ("{id: x, company: X, kind: workable}", "kind"),
    ("{id: x, company: Glovo, kind: greenhouse}", "Glovo"),
    ("{id: x, company: BBVA, kind: workday, host: h}", "tenant"),
    ("{id: x, company: X, kind: lever, token: t, clave_rara: 1}", "clave_rara"),
    ("{id: x, company: X, kind: lever, token: t, pais: us}", "ninguna búsqueda con pais: us"),
])
def test_empresas_invalidas(tmp_path, entrada, esperado):
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, perfil_txt("mx", f"empresas:\n  - {entrada}\n")))
    assert esperado in str(e.value)


def test_filtros_web(tmp_path):
    p = load_perfil(escribir(tmp_path, perfil_txt("es", "filtros_web: {destacado: 'data scien', ciudad: madrid}\n")))
    assert p.filtros_web.destacado == "data scien" and p.filtros_web.relacionado is None
    for extra, esperado in (("filtros_web: {destacado: '(roto'}\n", "destacado"),
                            ("filtros_web: {otra: 'x'}\n", "otra")):
        with pytest.raises(PerfilError) as e:
            load_perfil(escribir(tmp_path, perfil_txt("es", extra)))
        assert esperado in str(e.value)


def test_fuentes_por_defecto_tabla():
    f = fuentes_por_defecto({"mx"})
    assert (f.indeed, f.linkedin, f.glassdoor, f.stc, f.empresas) == (True, True, False, False, False)
    assert fuentes_por_defecto({"mx", "es"}).stc is False


def test_pais_invalido_mensaje_claro(tmp_path):
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, perfil_txt("mexico")))
    msg = str(e.value)
    assert "busquedas[0].pais" in msg
    assert "mexico" in msg
    assert "mx, es o us" in msg


def test_yaml_mal_formado_da_linea(tmp_path):
    texto = 'nombre: "Ana"\nbusquedas:\n  - tipo: empleo\n   pais: mx\n'
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, texto))
    assert "línea 4" in str(e.value)


def test_bom_y_tildes(tmp_path):
    texto = perfil_txt().replace('"Ana"', '"Iván Muñoz"')
    p = load_perfil(escribir(tmp_path, texto, encoding="utf-8-sig"))
    assert p.nombre == "Iván Muñoz"


def test_id_generado(tmp_path):
    p = load_perfil(escribir(tmp_path, perfil_txt()))
    assert p.busquedas[0].id == "mx-1"


def test_ids_duplicados(tmp_path):
    texto = (
        'nombre: "A"\nbusquedas:\n'
        '  - {id: a, tipo: empleo, pais: mx, ciudades: [X], puestos: [d]}\n'
        '  - {id: a, tipo: empleo, pais: es, ciudades: [X], puestos: [d]}\n'
    )
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, texto))
    assert "duplicad" in str(e.value)


@pytest.mark.parametrize("valor", [0, 90])
def test_antiguedad_numero_fuera_de_rango(tmp_path, valor):
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, perfil_txt(extra=f"    antiguedad_dias: {valor}\n")))
    assert "busquedas[0].antiguedad_dias" in str(e.value)


def test_antiguedad_valida(tmp_path):
    p = load_perfil(escribir(tmp_path, perfil_txt(extra="    antiguedad_dias: 30\n")))
    assert p.busquedas[0].antiguedad_dias == 30


def test_fuentes_explicitas_sobrescriben(tmp_path):
    p = load_perfil(escribir(tmp_path, perfil_txt("es", "fuentes: {linkedin: false}\n")))
    assert p.fuentes.linkedin is False
    assert p.fuentes.glassdoor is True and p.fuentes.indeed is True


def test_campo_obligatorio_falta(tmp_path):
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, 'busquedas: []\n'))
    assert "nombre" in str(e.value)


def test_rutas_no_se_comprueban(tmp_path):
    p = load_perfil(escribir(tmp_path, perfil_txt(extra="cv: no_existe.md\n").replace("busquedas", "busquedas", 1)))
    assert p.cv == "no_existe.md"


def test_no_utf8_da_error_claro(tmp_path):
    p = escribir(tmp_path, perfil_txt().replace('"Ana"', "Iván"), encoding="cp1252")
    with pytest.raises(PerfilError) as e:
        load_perfil(p)
    assert "UTF-8" in str(e.value)


def test_errores_de_tipo_en_espanol(tmp_path):
    texto = 'nombre: "A"\nfuentes: true\nbusquedas:\n'
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, texto))
    msg = str(e.value)
    assert "Input should" not in msg and "valid" not in msg
    assert "fuentes" in msg and "busquedas" in msg
    assert "None" not in msg


@pytest.mark.parametrize("txt", ['nombre: "A"\nbusquedas: []\n', 'nombre: "A"\nbusquedas:\n'])
def test_busquedas_vacias(tmp_path, txt):
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, txt))
    assert "busquedas" in str(e.value)
    assert "Input" not in str(e.value) and "List should" not in str(e.value)
    assert "al menos una" in str(e.value)


@pytest.mark.parametrize("valor", ["[]", ""])
def test_puestos_vacios(tmp_path, valor):
    txt = perfil_txt().replace('puestos: ["dev"]', f"puestos: {valor}")
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, txt))
    msg = str(e.value)
    assert "busquedas[0].puestos: hace falta al menos un puesto" in msg
    assert "List should" not in msg and "Input" not in msg


@pytest.mark.parametrize("valor", ["[]", ""])
def test_ciudades_vacias(tmp_path, valor):
    txt = perfil_txt().replace('ciudades: ["X"]', f"ciudades: {valor}")
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, txt))
    msg = str(e.value)
    assert "busquedas[0].ciudades: hace falta al menos una ciudad" in msg
    assert "List should" not in msg and "Input" not in msg


# ---------------- Hito 2, Task 1: validación más estricta ----------------
def _error(tmp_path, extra="", texto=None):
    with pytest.raises(PerfilError) as e:
        load_perfil(escribir(tmp_path, texto if texto is not None else perfil_txt(extra=extra)))
    return str(e.value)


def test_filtros_regex_invalido(tmp_path):
    msg = _error(tmp_path, 'filtros: {senior: "(unclosed"}\n')
    assert "filtros.senior" in msg and "expresión regular" in msg


@pytest.mark.parametrize("prio,campo", [
    ('{match: "alto"}', "prioridad.match"),
    ("{categoria: [1, 2]}", "prioridad.categoria"),
    ("{categoria: {dev: alto}}", "prioridad.categoria"),
    ("{ubicacion: 3}", "prioridad.ubicacion"),
    ("{salario_max: [1]}", "prioridad.salario_max"),
    ("{categorias_principales: 5}", "prioridad.categorias_principales"),
])
def test_prioridad_tipos(tmp_path, prio, campo):
    assert campo in _error(tmp_path, f"prioridad: {prio}\n")


def test_prioridad_clave_desconocida_lista_las_validas(tmp_path):
    msg = _error(tmp_path, "prioridad: {macth: 1}\n")
    assert "prioridad.macth" in msg
    assert all(c in msg for c in ["match", "categoria", "ubicacion", "salario_max", "categorias_principales"])


def test_prioridad_valida(tmp_path):
    p = load_perfil(escribir(tmp_path, perfil_txt(extra=(
        "prioridad: {match: 0.5, categoria: {dev: 10}, ubicacion: {remoto: 5}, salario_max: 15,"
        " categorias_principales: [dev]}\n"))))
    assert p.prioridad.match == 0.5 and p.prioridad.categoria == {"dev": 10}
    assert p.prioridad.categorias_principales == ["dev"]


@pytest.mark.parametrize("valor", ["Auto", "AUTO", " auto "])
def test_fuentes_auto_mayusculas(tmp_path, valor):
    p = load_perfil(escribir(tmp_path, perfil_txt(extra=f'fuentes: "{valor}"\n')))
    assert p.fuentes == fuentes_por_defecto({"mx"})


def test_claves_duplicadas(tmp_path):
    txt = perfil_txt() + "busquedas:\n  - {tipo: empleo, pais: es, ciudades: [X], puestos: [dev]}\n"
    msg = _error(tmp_path, texto=txt)
    assert "clave repetida" in msg and "busquedas" in msg and "línea 7" in msg


def test_claves_duplicadas_anidadas(tmp_path):
    msg = _error(tmp_path, texto=perfil_txt().replace("    pais: mx\n", "    pais: mx\n    pais: es\n"))
    assert "clave repetida" in msg and "pais" in msg


def test_diccionario_errores_en_espanol(tmp_path):
    texto = (RAIZ / "diccionarios" / "es.yaml").read_text(encoding="utf-8")
    (tmp_path / "es.yaml").write_text(
        "\n".join(l for l in texto.splitlines() if not l.startswith("termino_principal")), encoding="utf-8")
    with pytest.raises(ValueError) as e:
        load_diccionario("es", tmp_path)
    assert "es.yaml" in str(e.value) and "termino_principal" in str(e.value) and "falta" in str(e.value)


@pytest.mark.parametrize("filtros, ruta", [('{senior: ""}', "filtros.senior"), ('{senoir: "x"}', "filtros.senoir")])
def test_filtros_vacios_o_desconocidos(tmp_path, filtros, ruta):
    msg = _error(tmp_path, f"filtros: {filtros}\n")
    assert ruta in msg


def test_filtros_senior_excepcion_vacio_vale(tmp_path):
    assert load_perfil(escribir(tmp_path, perfil_txt(extra='filtros: {senior_excepcion: ""}\n'))).filtros
