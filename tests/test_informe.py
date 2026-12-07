from pathlib import Path

import pandas as pd

from jobagent.informe import save_reports
from jobagent.perfil import load_perfil

EJEMPLO = Path(__file__).resolve().parent.parent / "perfil.ejemplo.yaml"
ZONAS = {"centro": "Centro ciudad"}


def perfil():
    return load_perfil(EJEMPLO)


def oferta(**kw):
    base = dict(
        priority=5.0, match_score=80, title="Analista", company="Acme", categoria="datos",
        ubicacion="centro", location="Madrid", salario="2,500 USD/mes", salario_mensual=2500.0,
        tipo="prácticas", horas_semana=30, idioma="es", requisito_legal=[], why_it_fits="Encaja",
        missing_skills=[], red_flags=[], site="linkedin", date_posted="2026-12-01",
        job_url="http://x/1", search_query="q", busqueda_id="es-1", sin_descripcion=False,
        principal=True, description="d",
    )
    base.update(kw)
    return base


def test_digest_secciones_y_orden(tmp_path):
    ms = [
        oferta(title="Secundaria", priority=9.0, principal=False, job_url="http://x/2"),
        oferta(title="PrincipalBaja", priority=3.0, job_url="http://x/3"),
        oferta(title="PrincipalAlta", priority=6.0, job_url="http://x/4"),
    ]
    _, dg = save_reports(ms, {"scraped": 10}, "2026-12-01", tmp_path / "res", perfil(), ZONAS)
    t = dg.read_text(encoding="utf-8")
    assert t.startswith(f"# Ofertas para {perfil().nombre} — ")
    assert "| Prioridad | Encaje | Puesto | Empresa | Categoría | Jornada | Zona | Sueldo | Link |" in t
    assert "## Detalle" in t
    assert t.index("PrincipalAlta") < t.index("PrincipalBaja") < t.index("Secundaria")
    assert "Centro ciudad" in t
    assert "ninguno mencionado" in t and "nada destacado" in t and "ninguna" in t
    assert "ofertas_2026-12-01.csv" in t


def test_csv_acumula_el_mismo_dia(tmp_path):
    d = tmp_path / "res"
    save_reports([oferta(missing_skills=["a", "b"])], {}, "2026-12-01", d, perfil(), ZONAS)
    csv, _ = save_reports(
        [oferta(priority=7.0), oferta(title="Otra", job_url="http://x/9", priority=1.0)],
        {}, "2026-12-01", d, perfil(), ZONAS)
    df = pd.read_csv(csv)
    assert len(df) == 2
    assert df.iloc[0]["priority"] == 7.0
    assert csv.name == "ofertas_2026-12-01.csv"


def test_digest_sin_ofertas(tmp_path):
    _, dg = save_reports([], {}, "2026-12-01", tmp_path, perfil(), ZONAS)
    assert "Hoy no hay ofertas nuevas que pasen el filtro." in dg.read_text(encoding="utf-8")


def test_marca_sin_descripcion(tmp_path):
    _, dg = save_reports([oferta(sin_descripcion=True)], {"sin_descripcion": 3, "desc_429": 2},
                         "2026-12-01", tmp_path, perfil(), ZONAS)
    t = dg.read_text(encoding="utf-8")
    assert "⚠️ evaluada sin descripción" in t
    assert "sin descripción: 3 (LinkedIn 429: 2)" in t
    _, dg2 = save_reports([oferta()], {}, "2026-12-01", tmp_path, perfil(), ZONAS)
    assert "sin descripción:" not in dg2.read_text(encoding="utf-8")


def test_escapa_barras(tmp_path):
    _, dg = save_reports([oferta(title="A | B")], {}, "2026-12-01", tmp_path, perfil(), ZONAS)
    assert "A \\| B" in dg.read_text(encoding="utf-8")


def test_saltos_de_linea_no_rompen_markdown(tmp_path):
    m = oferta(title="C|\nz", company="A\nB", why_it_fits="uno\ndos", categoria="x\r\ny",
               missing_skills=["a\nb"])
    _, dg = save_reports([m], {}, "2026-12-01", tmp_path, perfil(), ZONAS)
    t = dg.read_text(encoding="utf-8")
    lineas = t.split("\n")
    sep = lambda l: l.replace("\\|", "").count("|")
    cab = next(l for l in lineas if l.startswith("| Prioridad"))
    filas = [l for l in lineas if l.startswith("| **")]
    assert len(filas) == 1 and sep(filas[0]) == sep(cab)
    assert "### 1. C| z — A B (prioridad 5.0)" in lineas
    assert "- Por qué encaja: uno dos" in lineas
    assert "- Te falta: a b" in lineas


def test_digest_enlace_con_salto(tmp_path):
    m = oferta(cover_letter="cartas/a\nb.md", job_url="http://x/1\nzz")
    _, dg = save_reports([m], {}, "2026-12-01", tmp_path, perfil(), ZONAS)
    lineas = dg.read_text(encoding="utf-8").split("\n")
    assert not any(l.startswith(("b.md", "zz")) for l in lineas)     # el salto no parte la viñeta ni la tabla
