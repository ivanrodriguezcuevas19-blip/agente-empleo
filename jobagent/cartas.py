"""Borradores de carta de motivación para las mejores ofertas (traslado de agent.py:818-894)."""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from .asistente import quitar_contacto
from .diccionarios import borrar_nombre, load_diccionario
from .evaluador import DailyQuotaExhausted, generate_structured
from .perfil import Perfil

logger = logging.getLogger("jobagent")

PLANTILLA_AUTO = Path(__file__).resolve().parent.parent / "plantillas" / "carta.md"


class CoverLetter(BaseModel):
    letter: str = Field(description="The full letter: the template with every {{...}} filled in.")
    review_notes: list[str] = Field(default_factory=list, description=(
        "In Spanish: what the candidate should check or personalise before sending."))


def _seccion(plantilla: str, idioma: str) -> str:
    """Texto de la sección `=== ES ===` o `=== EN ===`; si la plantilla no tiene secciones, entera."""
    partes = re.split(r"^===\s*([A-Za-z]+)\s*===\s*$", plantilla, flags=re.M)
    secciones = {partes[i].upper(): partes[i + 1].strip() for i in range(1, len(partes) - 1, 2)}
    if not secciones.get(idioma) and any(secciones.values()):
        logger.warning("La plantilla no tiene sección %s; uso la otra.", idioma)
        return next(t for t in secciones.values() if t)
    return secciones.get(idioma) or plantilla.strip()


def _quitar_datos(plantilla: str, nombre: str, contacto: str) -> str:
    """Cambia nombre (completo o cada parte, sin tildes/mayúsculas) y contacto por [NOMBRE]/[CONTACTO]."""
    if contacto:
        plantilla = plantilla.replace(contacto, "[CONTACTO]")
    plantilla = quitar_contacto(plantilla, "[CONTACTO]")   # email o teléfono escritos a mano en la plantilla
    return borrar_nombre(plantilla, nombre, "[NOMBRE]")


def build_letter_prompt(cv_text: str, plantilla: str, m: dict[str, Any], fecha: str) -> str:
    return f"""Write a cover letter for this candidate by filling in the template.

Rules:
- Replace every {{{{...}}}} placeholder following its instruction; keep all other text exactly as written (including [NOMBRE] and [CONTACTO]).
- Use ONLY facts from the CV. Never invent achievements, tools, figures or experiences.
- If the posting gives nothing concrete about the company, write [REVISAR: añade algo concreto de la empresa] in that spot.
- Natural, confident, non-generic tone. Whole letter under 300 words.
- {{{{FECHA}}}} = {fecha}.

### TEMPLATE
{plantilla}

### CANDIDATE CV
{cv_text}

### JOB
- Title: {m['title']}
- Company: {m['company']}
- Location: {m['location']}
- Why it fits (from a previous evaluation): {m['why_it_fits']}
- Description:
{m.get('description', '')}
"""


def _slug(text: str) -> str:
    text = re.sub(r"[^\w\s-]", "", str(text).lower(), flags=re.UNICODE)
    return re.sub(r"[\s_-]+", "-", text).strip("-")[:40] or "oferta"


def _idioma(perfil: Perfil, m: dict[str, Any]) -> str:
    if perfil.idioma_cartas == "oferta":
        return "ES" if m.get("idioma_oferta") == "es" else "EN"
    return perfil.idioma_cartas.upper()


def generate_cover_letters(client: Any, cv_text: str, matches: list[dict[str, Any]], perfil: Perfil,
                           perfil_dir: Path, results_dir: Path, model: str, fallback_model: str, top_n: int,
                           pausa_s: float = 6.0) -> None:
    best = [m for m in sorted(matches, key=lambda m: m["priority"], reverse=True)
            if m.get("principal") and m["priority"] >= perfil.cartas.prioridad_minima][:max(top_n, 0)]
    if not best:
        return
    ruta = PLANTILLA_AUTO if perfil.cartas.plantilla == "auto" else Path(perfil_dir) / perfil.cartas.plantilla
    try:
        plantilla = ruta.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("No pude leer la plantilla de cartas %s (%s); hoy no genero cartas.", ruta, exc)
        return
    plantilla = re.sub(r"<!--.*?-->", "", plantilla, flags=re.DOTALL)
    nombre = perfil.nombre.strip()
    contacto = os.getenv("CONTACT_LINE", "").strip()
    plantilla = _quitar_datos(plantilla, nombre, contacto)   # a Gemini nunca le llegan: se ponen en local al final
    paises = {b.id: b.pais for b in perfil.busquedas}
    out_dir = Path(results_dir) / "cartas"
    out_dir.mkdir(parents=True, exist_ok=True)

    for i, m in enumerate(best):
        logger.info("Generando carta para: %s @ %s", m["title"], m["company"])
        fecha = dt.date.today().strftime(load_diccionario(paises.get(m.get("busqueda_id"), "es")).formato_fecha)
        prompt = build_letter_prompt(cv_text, _seccion(plantilla, _idioma(perfil, m)), m, fecha)
        t0 = time.monotonic()
        try:
            cl = generate_structured(client, prompt, CoverLetter, model, fallback_model, temperature=0.5)
        except DailyQuotaExhausted:
            logger.warning("Cuota diaria agotada; no genero más cartas hoy.")
            break
        except Exception as exc:
            logger.error("No se pudo generar la carta de '%s': %s", m["title"], exc)
            continue
        letter = cl.letter.replace("[NOMBRE]", nombre) if nombre else cl.letter
        letter = letter.replace("[CONTACTO]", contacto) if contacto else letter
        base = f"{dt.date.today().isoformat()}_{_slug(m['company'])}_{_slug(m['title'])}"
        path, n = out_dir / f"{base}.md", 2
        while path.exists():   # misma empresa y puesto el mismo día: no se pisa la anterior
            path, n = out_dir / f"{base}_{n}.md", n + 1
        notes = "\n".join(f"- {n}" for n in cl.review_notes) or "- Léela entera antes de enviarla."
        path.write_text(
            f"<!-- Borrador generado automáticamente. REVÍSALO antes de enviarlo. -->\n"
            f"<!-- Oferta: {m['job_url']} -->\n\n{letter.strip()}\n\n---\nAntes de enviar, revisa:\n{notes}\n",
            encoding="utf-8")
        m["cover_letter"] = f"cartas/{path.name}"
        if i < len(best) - 1:   # tras la última no hace falta esperar
            time.sleep(max(0.0, pausa_s - (time.monotonic() - t0)))
