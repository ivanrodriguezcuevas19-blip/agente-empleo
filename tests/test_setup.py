"""setup.py sin red: respuestas guionizadas, Gemini simulado y todo en tmp_path. La clave nunca debe salir."""
import datetime as dt
import subprocess
import sys
from types import SimpleNamespace

import pytest
from dotenv import dotenv_values

import setup
from jobagent.perfil import load_perfil

CLAVE = "AIzaSy-clave-secreta-de-prueba"
HOY = f"{dt.date.today():%Y%m%d}"
CV = ("Lucía Pérez · lucia.perez@correo.com · +52 55 1234 5678\n"
      "Analista de datos con experiencia en Python, SQL y Power BI en CDMX. "
      "Proyectos de limpieza de datos, dashboards y modelos de regresión para retail y banca. " * 3)
JSON_OK = '{"titulos": ["Data Analyst", "Analista de datos jr"], "palabras_practicas": ["becario"], "excluir": ["senior"]}'


def guion(*respuestas):
    pendientes = list(respuestas)

    def preguntar(prompt=""):
        assert pendientes, f"pregunta no prevista: {prompt!r}"
        r = pendientes.pop(0)
        return r() if callable(r) else r   # una función simula lo que hace el usuario fuera (p. ej. editar el CV)
    preguntar.pendientes = pendientes
    return preguntar


def secreto(*claves):
    pendientes = list(claves)
    return lambda prompt="": pendientes.pop(0)


def no_debe_llamarse(prompt=""):
    raise AssertionError(f"no debía pedir la clave: {prompt!r}")


def busqueda(modo, *variaciones):
    """Respuestas de una búsqueda de prácticas en México, hasta confirmar los términos."""
    return ("1", "1", "CDMX, remoto", "analista de datos", "8,000", "", "30", modo, *variaciones, "")


@pytest.fixture
def carpeta(tmp_path):
    (tmp_path / "cv.md").write_text(CV, encoding="utf-8")
    return tmp_path


def _fin(linkedin="", check="n"):
    return ("", linkedin, check)   # otra búsqueda: no · LinkedIn · ¿--check?


def test_flujo_completo_modo_b(carpeta, capsys):
    p = guion("Lucía Pérez", str(carpeta / "cv.md"), "", "lucia@correo.com",
              *busqueda("B", "```json", JSON_OK, "```", ""), *_fin())
    assert setup.main(p, secreto(CLAVE), carpeta=carpeta) == 0
    assert p.pendientes == []
    perfil = load_perfil(carpeta / "perfil.yaml")
    b = perfil.busquedas[0]
    assert (b.tipo, b.pais, b.ciudades) == ("practicas", "mx", ["CDMX", "remoto"])
    assert b.puestos == ["analista de datos", "Data Analyst", "Analista de datos jr"]
    assert (b.salario_minimo, b.salario_objetivo, b.horas_max_semana) == (8000, None, 30)
    assert perfil.fuentes.linkedin
    assert dotenv_values(carpeta / ".env") == {"GEMINI_API_KEY": CLAVE, "CONTACT_LINE": "lucia@correo.com"}
    cv = (carpeta / "cv_para_gemini.md").read_text(encoding="utf-8")
    assert "Lucía" not in cv and "Pérez" not in cv and "lucia.perez" not in cv and "Python" in cv
    salida = capsys.readouterr()
    assert CLAVE not in salida.out + salida.err
    assert "orientativa, sin verificar" in salida.out


def test_modo_b_json_invalido_y_luego_valido(carpeta, capsys):
    p = guion("Lucía Pérez", str(carpeta / "cv.md"), "", "",
              *busqueda("B", "esto no es json", "", "", JSON_OK, ""), *_fin(linkedin="n"))   # 2 Enter: fin
    assert setup.main(p, secreto(CLAVE), carpeta=carpeta) == 0
    assert "No encontré un JSON válido" in capsys.readouterr().out
    assert not load_perfil(carpeta / "perfil.yaml").fuentes.linkedin
    assert dotenv_values(carpeta / ".env") == {"GEMINI_API_KEY": CLAVE}


def test_modo_a_con_gemini_simulado(carpeta):
    enviado = []

    def generate_content(**kw):
        enviado.append(kw["contents"])
        return SimpleNamespace(parsed=None, text=JSON_OK)
    cliente = lambda clave: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    p = guion("Lucía Pérez", str(carpeta / "cv.md"), "", "", *busqueda("A"), *_fin())
    assert setup.main(p, secreto(CLAVE), carpeta=carpeta, client_factory=cliente) == 0
    assert "Data Analyst" in load_perfil(carpeta / "perfil.yaml").busquedas[0].puestos
    assert enviado and "Lucía" not in enviado[0] and "lucia.perez" not in enviado[0]


def _instalacion_previa(carpeta):
    (carpeta / ".env").write_text("GEMINI_API_KEY=vieja\n", encoding="utf-8")
    (carpeta / "perfil.yaml").write_text("nombre: viejo\n", encoding="utf-8")
    (carpeta / "cv_para_gemini.md").write_text(CV.replace("Lucía Pérez", "[dato eliminado]"), encoding="utf-8")


def test_reejecucion_sin_tocar_nada(carpeta):
    _instalacion_previa(carpeta)
    antes = {f: (carpeta / f).read_text(encoding="utf-8") for f in (".env", "perfil.yaml", "cv_para_gemini.md")}
    p = guion("", "", "n")   # ¿cambiar clave? (Enter = no) · ¿perfil nuevo? · ¿--check?
    assert setup.main(p, no_debe_llamarse, carpeta=carpeta) == 0
    assert p.pendientes == []
    assert {f: (carpeta / f).read_text(encoding="utf-8") for f in antes} == antes
    assert not list(carpeta.glob("*.bak_*"))


def test_reejecucion_reemplazando_hace_copias(carpeta, capsys):
    _instalacion_previa(carpeta)
    p = guion("s", "s", "Lucía Pérez", "", "", *busqueda("B", JSON_OK, ""), *_fin())   # cv_para_gemini: no regenerar
    assert setup.main(p, secreto(CLAVE), carpeta=carpeta) == 0
    assert (carpeta / f".env.bak_{HOY}").read_text(encoding="utf-8") == "GEMINI_API_KEY=vieja\n"
    assert (carpeta / f"perfil.yaml.bak_{HOY}").read_text(encoding="utf-8") == "nombre: viejo\n"
    assert dotenv_values(carpeta / ".env") == {"GEMINI_API_KEY": CLAVE}
    assert load_perfil(carpeta / "perfil.yaml").nombre == "Lucía Pérez"
    assert CLAVE not in capsys.readouterr().out


def test_copia_del_mismo_dia_no_pisa_la_anterior(tmp_path):
    f = tmp_path / "perfil.yaml"
    for contenido in ("uno", "dos"):
        f.write_text(contenido, encoding="utf-8")
        setup._copia(f)
    assert (tmp_path / f"perfil.yaml.bak_{HOY}").read_text(encoding="utf-8") == "uno"
    assert (tmp_path / f"perfil.yaml.bak_{HOY}_2").read_text(encoding="utf-8") == "dos"


def test_cv_ilegible_vuelve_a_preguntar(carpeta, capsys):
    (carpeta / "corto.txt").write_text("muy corto", encoding="utf-8")
    p = guion("Lucía Pérez", str(carpeta / "no-existe.pdf"), str(carpeta / "corto.txt"), f"'{carpeta / 'cv.md'}'",
              "", "", *busqueda("B", JSON_OK, ""), *_fin())
    assert setup.main(p, secreto(CLAVE), carpeta=carpeta) == 0
    assert "Traceback" not in capsys.readouterr().out


def test_python_antiguo_sale_con_mensaje(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "version_info", (3, 10, 12))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("no debía crear el venv"))
    assert setup.fase1(tmp_path) == 1
    out = capsys.readouterr().out
    assert "3.11" in out and "python.org" in out


# ---------------- revisión final del Hito 2 ----------------
@pytest.mark.parametrize("lineas, esperado", [
    (["Aquí tienes:", "", "```json", JSON_OK, "```", ""], JSON_OK),          # línea en blanco antes del bloque
    (['{"titulos": ["a"],', "", '"palabras_practicas": [], "excluir": []}', ""], '"excluir": []}'),  # en blanco dentro
    ([""], ""),                                                               # Enter sin pegar nada
    (["no es json", "", ""], "no es json"),                                   # inválido: dos Enter para terminar
])
def test_pegado_lee_hasta_tener_el_json(lineas, esperado):
    p = guion(*lineas)
    assert esperado in setup._pegado(p)
    assert p.pendientes == []


def test_ruta_arrastrada_a_la_terminal(monkeypatch):
    assert str(setup._ruta(r"/Users/ana/CV\ \(2026\).pdf ")) == "/Users/ana/CV (2026).pdf"


def test_ciudades_vacias_se_vuelven_a_pedir_y_mensaje_final_con_venv(carpeta, capsys):
    p = guion("Lucía Pérez", str(carpeta / "cv.md"), "", "",
              "1", "1", ",", "CDMX", "analista de datos", "", "", "", "B", JSON_OK, "", "", *_fin())
    assert setup.main(p, secreto(CLAVE), carpeta=carpeta) == 0
    assert load_perfil(carpeta / "perfil.yaml").busquedas[0].ciudades == ["CDMX"]
    assert ".venv" in capsys.readouterr().out.split("Listo.")[-1]


def test_cv_guardado_en_otra_codificacion_se_pide_corregir(carpeta, capsys):
    cvg = carpeta / "cv_para_gemini.md"
    def guardar_en_cp1252():
        cvg.write_bytes("Análisis de datos en León con Python.".encode("cp1252"))
        return ""
    def guardar_en_utf8():
        cvg.write_text("Análisis de datos en León con Python.", encoding="utf-8")
        return ""
    p = guion("Lucía Pérez", str(carpeta / "cv.md"), guardar_en_cp1252, guardar_en_utf8, "",
              *busqueda("B", JSON_OK, ""), *_fin())
    assert setup.main(p, secreto(CLAVE), carpeta=carpeta) == 0
    assert "UTF-8" in capsys.readouterr().out


@pytest.mark.parametrize("deps_ok, instala", [(False, True), (True, False)])
def test_venv_a_medias_instala_con_enter(monkeypatch, tmp_path, deps_ok, instala):
    # .venv existe (p. ej. falló pip la primera vez): si faltan dependencias, Enter debe instalarlas
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").touch()
    llamadas = []

    def run(cmd, *a, **k):
        llamadas.append(cmd)
        es_prueba = cmd[1:2] == ["-c"]
        return SimpleNamespace(returncode=(0 if deps_ok else 1) if es_prueba else 0)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    assert setup.fase1(tmp_path) == 0
    assert any("pip" in c for c in llamadas) == instala
