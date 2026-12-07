import os

import pytest
import yaml
from dotenv import dotenv_values
from pypdf import PdfWriter

from jobagent import asistente as a
from jobagent.perfil import load_perfil

CV = """LUCIA HERNANDEZ
lucia.hdz@correo.com · +52 (55) 1234-5678 · linkedin.com/in/lucia-hernandez · https://github.com/luhdz
Fecha de nacimiento: 03/04/1999
Experiencia 2019 - 2023 en Madrid con Python y SQL. Hernández lideró el proyecto. Analista de datos.
"""


# ---------------- extraer_texto_cv ----------------
def test_extraer_md_y_txt(tmp_path):
    p = tmp_path / "cv.md"
    p.write_text("﻿" + "Python " * 40, encoding="utf-8")
    assert a.extraer_texto_cv(p).startswith("Python")


def test_cv_corto_o_pdf_sin_texto_da_error_claro(tmp_path):
    corto = tmp_path / "cv.txt"
    corto.write_text("hola", encoding="utf-8")
    with pytest.raises(ValueError, match="exporta tu CV"):
        a.extraer_texto_cv(corto)
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    pdf = tmp_path / "escaneado.pdf"
    with pdf.open("wb") as f:
        w.write(f)
    with pytest.raises(ValueError, match="exporta tu CV"):
        a.extraer_texto_cv(pdf)


@pytest.mark.parametrize("nombre,contenido", [("cv.docx", b"x"), ("roto.pdf", b"no es un pdf"), ("no_existe.md", None)])
def test_cv_formato_roto_o_ausente(tmp_path, nombre, contenido):
    p = tmp_path / nombre
    if contenido is not None:
        p.write_bytes(contenido)
    with pytest.raises(ValueError):
        a.extraer_texto_cv(p)


# ---------------- anonimizar_cv ----------------
def test_anonimizar_quita_datos_y_respeta_el_resto():
    out = a.anonimizar_cv(CV, "Lucía Hernández")
    for dato in ("LUCIA", "HERNANDEZ", "Hernández", "lucia.hdz", "1234-5678", "linkedin.com", "github.com", "1999"):
        assert dato not in out, dato
    for queda in ("Python", "Madrid", "SQL", "2019 - 2023", "Analista de datos", "Fecha de nacimiento"):
        assert queda in out, queda
    assert "[dato eliminado]" in out


def test_anonimizar_nombre_corto_y_vacio():
    assert a.anonimizar_cv("Li trabajó en Lima", "Li Wu") == "Li trabajó en Lima"   # partes < 3 letras se respetan
    assert a.anonimizar_cv("texto", "") == "texto"


# ---------------- prompt_variaciones ----------------
def test_prompt_variaciones_rellena_huecos():
    p = a.prompt_variaciones("mx", "practicas", "data analyst", ["CDMX", "Remoto"], "Estudiante de actuaría.")
    assert "mercado laboral de México" in p and '"data analyst"' in p and "CDMX, Remoto" in p
    assert "prácticas" in p and "Estudiante de actuaría." in p and "{" + "PAIS}" not in p
    assert '{"titulos": [...], "palabras_practicas": [...], "excluir": [...]}' in p
    assert "en español (incluye variantes en inglés si se usan allí)" in p and p.count("variantes en inglés") == 1
    us = a.prompt_variaciones("us", "empleo", "dev", ["Austin"], "x")
    assert "en inglés." in us and "variantes en inglés" not in us and "Estados Unidos" in us


# ---------------- parse_respuesta_llm ----------------
def test_parse_tolera_bloque_texto_y_comillas():
    texto = 'Claro, aquí tienes:\n```json\n{“titulos”: [“Analista de datos”, " BI analyst ", ""], ' \
            '“palabras_practicas”: [], “excluir”: [“senior”]}\n```\n¡Suerte!'
    assert a.parse_respuesta_llm(texto) == {"titulos": ["Analista de datos", "BI analyst"],
                                            "palabras_practicas": [], "excluir": ["senior"]}


def test_parse_respeta_comillas_tipograficas_dentro_de_un_json_valido():
    r = a.parse_respuesta_llm('{"titulos": ["Analista “junior”"], "palabras_practicas": [], "excluir": []}')
    assert r["titulos"] == ["Analista “junior”"]


@pytest.mark.parametrize("texto", ["", "   ", "no hay json aquí", '{"titulos": []}', '{"titulos": "x"}',
                                   '{"titulos": ["a"], "palabras_practicas": [1], "excluir": []}', "[1, 2]"])
def test_parse_invalido_da_error_en_espanol(texto):
    with pytest.raises(ValueError) as e:
        a.parse_respuesta_llm(texto)
    assert "Traceback" not in str(e.value) and str(e.value)


# ---------------- construir_perfil ----------------
def test_construir_perfil_round_trip(tmp_path):
    d = a.construir_perfil({
        "nombre": "Lucía",
        "linkedin": False,
        "busquedas": [{"tipo": "practicas", "pais": "mx", "ciudades": ["CDMX"], "puesto": "data analyst",
                       "titulos": ["Data Analyst", "analista de datos"], "palabras_practicas": [],
                       "excluir": ["senior"], "salario_minimo": 8000, "salario_objetivo": None,
                       "horas_max_semana": 30},
                      {"tipo": "empleo", "pais": "es", "ciudades": ["Madrid"], "puesto": "data scientist",
                       "titulos": [], "palabras_practicas": [], "excluir": []}],
    })
    ruta = tmp_path / "perfil.yaml"
    ruta.write_text(yaml.safe_dump(d, allow_unicode=True, sort_keys=False), encoding="utf-8")
    p = load_perfil(ruta)
    b0, b1 = p.busquedas
    assert b0.puestos == ["data analyst", "analista de datos"]       # sin repetir "Data Analyst"
    assert b0.palabras_practicas == "auto" and b0.salario_minimo == 8000 and b0.horas_max_semana == 30
    assert [b0.id, b1.id] == ["mx-1", "es-2"] and b1.puestos == ["data scientist"]
    assert p.fuentes.linkedin is False and p.fuentes.indeed is True
    con = a.construir_perfil({"nombre": "L", "busquedas": [{"tipo": "empleo", "pais": "us", "ciudades": ["NY"],
                                                            "puesto": "dev"}]})
    assert con["fuentes"] == "auto"                                   # LinkedIn sí por defecto


# ---------------- escribir_env ----------------
def test_escribir_env(tmp_path):
    ruta = tmp_path / ".env"
    a.escribir_env(ruta, " AIza-clave-de-prueba \n", 'lucia@x.com · "55" #1')
    assert dotenv_values(ruta) == {"GEMINI_API_KEY": "AIza-clave-de-prueba", "CONTACT_LINE": 'lucia@x.com · "55" #1'}
    assert os.stat(ruta).st_mode & 0o777 == 0o600
    a.escribir_env(ruta, "otra", None)
    assert dotenv_values(ruta) == {"GEMINI_API_KEY": "otra"}


def test_escribir_env_rechaza_clave_vacia_o_con_saltos(tmp_path):
    for mala in ("", "a\nb"):
        with pytest.raises(ValueError):
            a.escribir_env(tmp_path / ".env", mala, None)
    assert not (tmp_path / ".env").exists()


# ---------------- sugerencia_salario ----------------
def test_sugerencia_salario():
    assert a.sugerencia_salario("mx", "practicas") == 8000
    assert a.sugerencia_salario("us", "empleo") == 6000
    assert a.sugerencia_salario("es", "ambos") == 800                 # ambos → el mínimo, el de prácticas


# ---------------- revisión propia (casos límite; Gemini no respondió) ----------------
@pytest.mark.parametrize("texto", ["Periodo 01-2019 - 06-2023 en Acme", "Fecha 01-02-2020", "Logré 12.345.678 visitas",
                                   "Co-founded a startup born from a hackathon",
                                   "Contribuí al nacimiento del área de datos", "Uso ASP.NET y Node.js", "Born in Madrid"])
def test_anonimizar_no_destroza_texto_legitimo(texto):
    assert a.anonimizar_cv(texto, "Zzz Yyy") == texto


@pytest.mark.parametrize("texto,fuera", [
    ("Born on April 3, 1999 in Lima", "1999"), ("Nacida el 3 de abril de 1999", "1999"), ("DOB 1999-04-03", "1999"),
    ("Portfolio: luciahdz.com · behance.net/luhdz", "luciahdz"), ("Portfolio: luciahdz.com", "luciahdz"),
    ("Tel (555) 123-4567", "555"), ("+52 55 2012 3456", "3456"), ("+34 612 34 56 78", "612"),
    ("Tel 55.1234.5678", "1234")])
def test_anonimizar_quita_mas_formatos(texto, fuera):
    out = a.anonimizar_cv(texto, "Zzz Yyy")
    assert fuera not in out and "[dato eliminado]" in out and "(" not in out.replace("([dato", "")


def test_parse_ignora_un_objeto_de_ejemplo_antes_del_bueno():
    r = a.parse_respuesta_llm('Ejemplo: {"a": 1}. Respuesta: {“titulos”: [“x”], “palabras_practicas”: [], '
                              '“excluir”: []}')
    assert r["titulos"] == ["x"]


# ---------------- revisión final del Hito 2 ----------------
def test_anonimizar_no_borra_particulas_del_nombre():
    r = a.anonimizar_cv("Análisis del negocio y de los datos en San Luis. María del Mar de los Santos.",
                        "María del Mar de los Santos")
    assert "Análisis del negocio y de los datos en San Luis." in r
    assert "María" not in r and "Santos" not in r


def test_anonimizar_nombre_con_tildes_descompuestas():
    r = a.anonimizar_cv("Iva\u0301n Rodri\u0301guez, analista. RODRI\u0301GUEZ", "Iván Rodríguez")
    assert "Rodr" not in r and "RODR" not in r and "Iva" not in r


def test_anonimizar_respeta_stacks_con_barra():
    r = a.anonimizar_cv("Node.js/Express, Next.js/React y ASP.NET/Core. Portafolio: behance.net/ana", "Ana")
    assert "Node.js/Express" in r and "Next.js/React" in r and "ASP.NET/Core" in r
    assert "behance" not in r


def test_parse_acepta_listas_opcionales_ausentes_o_null():
    r = a.parse_respuesta_llm('{"titulos": ["Data Analyst"], "excluir": null}')
    assert r == {"titulos": ["Data Analyst"], "palabras_practicas": [], "excluir": []}
