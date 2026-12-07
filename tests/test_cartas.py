from datetime import date
from types import SimpleNamespace

import pytest

from jobagent import cartas
from jobagent.evaluador import DailyQuotaExhausted
from jobagent.perfil import Perfil

PLANTILLA = """<!-- comentario que no va a Gemini -->
=== ES ===
[CONTACTO]
{{FECHA}}
Estimado equipo de {{EMPRESA}}: me interesa el puesto de {{PUESTO}}.
Ana Pérez

=== EN ===
[CONTACTO]
{{FECHA}}
Dear {{EMPRESA}} team, I am applying for {{PUESTO}}.
[NOMBRE]
"""


def perfil(**kw):
    base = dict(nombre="Ana Pérez", fuentes="auto", idioma_cartas="oferta",
                cartas={"prioridad_minima": 60, "plantilla": "carta.md"},
                busquedas=[dict(id=i, tipo="empleo", pais=i[:2], ciudades=["X"], puestos=["dev"])
                           for i in ("mx1", "us1", "es1")])
    base.update(kw)
    return Perfil.model_validate(base)


def match(priority, principal=True, busqueda_id="mx1", idioma="es", n=None):
    n = n if n is not None else priority
    return dict(priority=priority, principal=principal, title=f"Dev {n}", company=f"Acme {n}", location="CDMX",
                why_it_fits="encaja", description="Python", job_url=f"https://x/{n}", busqueda_id=busqueda_id,
                idioma_oferta=idioma)


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "carta.md").write_text(PLANTILLA, encoding="utf-8")
    prompts, sleeps = [], []
    plan = {"error": None, "reloj": [0.0]}

    def fake(client, prompt, schema, model, fallback_model, temperature=0.1):
        plan["reloj"][0] += 2
        prompts.append(prompt)
        err = plan["error"]
        if err is not None and (not callable(err) or err(len(prompts))):
            raise err if not callable(err) else RuntimeError("boom")
        return SimpleNamespace(letter="Hola [CONTACTO]\nFirmado: [NOMBRE]", review_notes=["revisa la fecha"])
    monkeypatch.setattr(cartas, "generate_structured", fake)
    monkeypatch.setattr(cartas, "time", SimpleNamespace(monotonic=lambda: plan["reloj"][0], sleep=sleeps.append))
    monkeypatch.delenv("CONTACT_LINE", raising=False)

    def correr(matches, p=None, top_n=2):
        cartas.generate_cover_letters(None, "CV: Python", matches, p or perfil(), tmp_path, tmp_path / "results",
                                      "m", "f", top_n)
        return sorted((tmp_path / "results" / "cartas").glob("*.md")) if (tmp_path / "results" / "cartas").exists() \
            else []
    return SimpleNamespace(prompts=prompts, sleeps=sleeps, plan=plan, run=correr, dir=tmp_path)


def test_solo_principales_y_umbral(env):
    ms = [match(80), match(70), match(90, principal=False), match(50)]
    env.run(ms)
    assert [p.split("- Title: ")[1].split("\n")[0] for p in env.prompts] == ["Dev 80", "Dev 70"]
    assert [bool(m.get("cover_letter")) for m in ms] == [True, True, False, False]
    assert ms[0]["cover_letter"].startswith("cartas/") and (env.dir / "results" / ms[0]["cover_letter"]).exists()


def test_idioma_oferta(env):
    env.run([match(80, idioma="en")])
    assert "Dear {{EMPRESA}}" in env.prompts[0] and "Estimado" not in env.prompts[0]
    env.run([match(80, idioma="en")], p=perfil(idioma_cartas="es"))
    assert "Estimado" in env.prompts[1] and "Dear" not in env.prompts[1]
    env.run([match(80, idioma="es")], p=perfil(idioma_cartas="en"))
    assert "Dear" in env.prompts[2]


def test_nombre_y_contacto_nunca_a_gemini(env, monkeypatch):
    monkeypatch.setenv("CONTACT_LINE", "ana@x.com · 555")
    archivos = env.run([match(80, idioma="es")])
    for texto in ("Ana", "Pérez", "ana@x.com"):
        assert texto not in env.prompts[0]
    assert "[NOMBRE]" in env.prompts[0]                       # el nombre de la firma se cambió antes de enviarla
    assert "comentario" not in env.prompts[0]
    carta = archivos[0].read_text(encoding="utf-8")
    assert "Ana Pérez" in carta and "ana@x.com" in carta and "[NOMBRE]" not in carta and "[CONTACTO]" not in carta
    assert "https://x/80" in carta and "revisa la fecha" in carta


def test_cuota_diaria_para(env):
    env.plan["error"] = DailyQuotaExhausted("sin cuota")
    assert env.run([match(80), match(70)]) == [] and len(env.prompts) == 1


def test_error_en_una_sigue_con_la_siguiente(env):
    env.plan["error"] = lambda n: n == 1
    ms = [match(80), match(70)]
    assert len(env.run(ms)) == 1 and "cover_letter" not in ms[0] and ms[1]["cover_letter"]


def test_sin_plantilla(env):
    ms = [match(80)]
    assert env.run(ms, p=perfil(cartas={"plantilla": "no_existe.md"})) == [] and env.prompts == []
    assert "cover_letter" not in ms[0]


def test_plantilla_auto_usa_la_del_repo(env):
    env.run([match(80)], p=perfil(cartas={"plantilla": "auto"}))
    assert len(env.prompts) == 1 and "{{EMPRESA}}" in env.prompts[0]


def test_fecha_segun_pais(env):
    env.run([match(80, busqueda_id="us1", idioma="en", n=1), match(70, busqueda_id="mx1", n=2)])
    assert date.today().strftime("%m/%d/%Y") in env.prompts[0]
    assert date.today().strftime("%d/%m/%Y") in env.prompts[1]


def test_pausa_desde_el_inicio(env):
    env.run([match(80), match(70)])
    assert env.sleeps == [4.0]                                 # 6 s desde el inicio (tardó 2); tras la última, nada


def test_top_cero_no_llama(env):
    assert env.run([match(80)], top_n=0) == [] and env.prompts == []


# ---------------- revisión de Gemini (adversarial_review) ----------------
def test_nombre_en_variantes_y_contacto_literal_no_salen(env, monkeypatch):
    monkeypatch.setenv("CONTACT_LINE", "ana@x.com · 555")
    (env.dir / "carta.md").write_text("=== es ===\nANA PEREZ\nana@x.com · 555\nSaludos, Ana.\nAnalista de {{EMPRESA}}\n"
                                      "=== en ===\nDear\n", encoding="utf-8")
    archivos = env.run([match(80, idioma="es")])
    pr = env.prompts[0]
    assert "ANA" not in pr and "PEREZ" not in pr and "ana@x.com" not in pr and "Ana." not in pr
    assert "Analista de" in pr and "Dear" not in pr          # palabras que contienen el nombre se respetan
    assert len(archivos) == 1


def test_mismo_titulo_y_empresa_no_se_sobrescriben(env):
    a, b = match(80, n=1), match(70, n=1)                     # misma empresa y puesto, otra oferta
    b["job_url"] = "https://x/otra"
    archivos = env.run([a, b])
    assert len(archivos) == 2 and a["cover_letter"] != b["cover_letter"]


def test_falta_la_seccion_pedida_usa_la_otra(env):
    (env.dir / "carta.md").write_text("=== ES ===\nEstimado equipo de {{EMPRESA}}\n", encoding="utf-8")
    env.run([match(80, idioma="en")])
    assert "Estimado" in env.prompts[0] and "===" not in env.prompts[0].split("### TEMPLATE")[1].split("###")[0]


def test_quitar_datos_respeta_particulas_y_borra_contacto_escrito_a_mano():
    t = cartas._quitar_datos("Equipo del proyecto y de los datos.\nMaría del Mar Pérez · maria.mar@correo.com · "
                             "+52 55 1234 5678 · linkedin.com/in/mariamar", "María del Mar Pérez", "")
    assert "Equipo del proyecto y de los datos." in t
    assert "María" not in t and "correo.com" not in t and "1234" not in t and "linkedin" not in t
