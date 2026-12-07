"""Evaluación de ofertas con Gemini: esquema genérico, prompt desde el perfil y llamada con reintentos."""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, create_model, field_validator

from .diccionarios import Diccionario, norm_text
from .perfil import Busqueda, Perfil

logger = logging.getLogger("jobagent")

DEFAULT_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODEL = "gemini-3.8-flash"
MAX_RETRIES = 4
INITIAL_BACKOFF_SECONDS = 4.0
MAX_DESCRIPCION = 8000

ZONAS_GENERICAS = ("ciudad", "zona_metropolitana", "remoto_pais", "fuera")


# ---------------------------------------------------------------------------
# Esquema de salida estructurada
# ---------------------------------------------------------------------------
def _norm_id(value: str) -> str:
    return (value or "").strip().lower().replace(" ", "_").replace("-", "_")


def _pick(value: str, allowed: dict[str, str], default: str) -> str:
    """Devuelve el id permitido que corresponde a `value` (ignorando mayúsculas, espacios y guiones) o `default`."""
    return allowed.get(_norm_id(value), default)


def _lista(opciones: dict[str, str]) -> str:
    return "; ".join(f"{k}: {v}" for k, v in opciones.items())


def _cat_default(categorias: dict[str, str]) -> str:
    """Id de la categoría "no encaja": otro/other/otros si existe; si no, la primera."""
    return next((c for c in ("otro", "other", "otros") if c in categorias), next(iter(categorias), "otro"))


def _zona_default(zonas: dict[str, str]) -> str:
    return next((z for z in ("madrid_sin_detalle", "ciudad") if z in zonas), next(iter(zonas), "ciudad"))


def build_schema(categorias: dict[str, str], zonas: dict[str, str]) -> type[BaseModel]:
    """Modelo pydantic `Evaluacion` para usar como `response_schema` de Gemini (spec §9.1)."""
    cat_ids = {_norm_id(k): k for k in categorias}
    zona_ids = {_norm_id(k): k for k in zonas}
    cat_default = _cat_default(categorias)
    zona_default = _zona_default(zonas)

    def _clamp(cls, v: int) -> int:
        return max(0, min(100, int(v)))

    def _categoria(cls, v: str) -> str:
        return _pick(v, cat_ids, cat_default)

    def _ubicacion(cls, v: str) -> str:
        return _pick(v, zona_ids, zona_default)

    def _horas(cls, v: Optional[int]) -> Optional[int]:
        if v is None:
            return None
        v = int(v)
        return v if 1 <= v <= 60 else None

    def _idioma(cls, v: str) -> str:
        c = (v or "").lower()
        has_en = "eng" in c or "ingl" in c
        has_es = "span" in c or "espa" in c or "castell" in c
        if "both" in c or (has_en and has_es):
            return "Both"
        if has_en:
            return "English"
        if has_es:
            return "Spanish"
        return "Both"

    validadores = {
        "_clamp": field_validator("match_score")(classmethod(_clamp)),
        "_categoria": field_validator("categoria")(classmethod(_categoria)),
        "_ubicacion": field_validator("ubicacion")(classmethod(_ubicacion)),
        "_horas": field_validator("horas_semana")(classmethod(_horas)),
        "_idioma": field_validator("idioma")(classmethod(_idioma)),
    }
    return create_model(
        "Evaluacion",
        __validators__=validadores,
        match_score=(int, Field(description="0-100 fit between the job requirements and the candidate CV.")),
        tipo=(Literal["practicas", "empleo", "no_claro"], Field(description=(
            "practicas = internships, prácticas, becas, trainee or student programs; empleo = regular "
            "employment contract (junior/mid/senior); no_claro = the posting does not make it clear."))),
        categoria=(str, Field(description=(
            "Judge by the actual tasks, not the title. One of -> " + _lista(categorias)))),
        ubicacion=(str, Field(description="One of -> " + _lista(zonas))),
        salario_min=(Optional[float], Field(default=None, description=(
            "Minimum salary/stipend exactly as stated in the posting, in its own currency and period. "
            "null if not mentioned. Never guess or convert."))),
        salario_max=(Optional[float], Field(default=None, description=(
            "Maximum salary/stipend exactly as stated in the posting (same as salario_min if a single figure). "
            "null if not mentioned."))),
        salario_moneda=(Optional[str], Field(default=None, description=(
            "ISO currency code of the stated salary (MXN, EUR, USD...). null if not mentioned."))),
        salario_periodo=(Optional[Literal["hour", "day", "week", "month", "year"]], Field(default=None, description=(
            "Period the stated salary refers to: hour, day, week, month or year. null if not mentioned."))),
        horas_semana=(Optional[int], Field(default=None, description=(
            "Weekly working hours as stated in the posting. 'Jornada completa', 'full-time', '8 h/día', "
            "'de lunes a viernes de 9 a 18' -> 40. 'Media jornada', 'part-time', '4-5 h/día' -> 20-25 "
            "(use the stated number if any). null if the posting does not say. Never guess."))),
        idioma=(str, Field(description="Working language of the role: Spanish, English or Both.")),
        idioma_oferta=(Literal["es", "en", "otro"], Field(description=(
            "Language the posting itself is written in: es, en or otro."))),
        why_it_fits=(str, Field(description=(
            "In Spanish, max 2 sentences: why this candidate fits, citing concrete CV evidence."))),
        missing_skills=(list[str], Field(default_factory=list, description=(
            "Skills explicitly requested in the posting that are not in the CV."))),
        red_flags=(list[str], Field(default_factory=list, description=(
            "In Spanish, short: unpaid, requires graduate not student, too much experience required, "
            "work permit/nationality restrictions, unclear company, etc."))),
        requisito_legal=(list[str], Field(default_factory=list, description=(
            "Short list of legal requirements stated: university internship agreement (convenio), work permit, "
            "visa sponsorship, nationality/citizenship. Empty if none."))),
    )


def categorias_efectivas(perfil: Perfil, busqueda: Busqueda) -> dict[str, str]:
    if perfil.categorias:
        return dict(perfil.categorias)
    return {p: p for p in busqueda.puestos} | {"otro": "ninguno de los anteriores"}


_REMOTO = {"remoto", "remote"}


def _ciudades_y_remoto(busqueda: Busqueda) -> tuple[list[str], bool]:
    """Ciudades reales de la búsqueda (sin "Remoto"/"Remote") y si también se acepta remoto."""
    ciudades = [c for c in busqueda.ciudades if norm_text(c) not in _REMOTO]
    return ciudades, len(ciudades) < len(busqueda.ciudades)


def zonas_efectivas(perfil: Perfil, busqueda: Busqueda) -> dict[str, str]:
    if perfil.zonas:
        return dict(perfil.zonas)
    ciudades, remoto = _ciudades_y_remoto(busqueda)
    if not ciudades:   # búsqueda solo en remoto
        return {
            "ciudad": "not applicable (the candidate only wants fully remote jobs); do not use",
            "zona_metropolitana": "not applicable (the candidate only wants fully remote jobs); do not use",
            "remoto_pais": "fully remote within the country, no fixed location (what the candidate wants)",
            "fuera": "on-site or hybrid (anywhere), or remote only from abroad/another country",
        }
    lista = ciudades[0] if len(ciudades) == 1 else "any of: " + ", ".join(ciudades)
    fuera = (f"not in {ciudades[0]} nor its metropolitan area" if len(ciudades) == 1
             else "in none of: " + ", ".join(ciudades) + ", nor their metropolitan areas")
    return {
        "ciudad": f"inside {lista} (the city proper)",
        "zona_metropolitana": f"the metropolitan area / surroundings of {lista}, outside the city proper",
        "remoto_pais": "fully remote within the country, no fixed location"
                       + (" (acceptable: the candidate also wants remote jobs)" if remoto else ""),
        "fuera": f"any other place, or only 'abroad'/another country: {fuera}, "
                 "and not fully remote within the country",
    }


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------
_TIPO_TXT = {"practicas": "prácticas/internships", "empleo": "empleo", "ambos": "prácticas/internships y empleo"}


def build_prompt(perfil: Perfil, busqueda: Busqueda, cv_text: str, job: dict[str, str], dic: Diccionario) -> str:
    cats = categorias_efectivas(perfil, busqueda)
    zonas = zonas_efectivas(perfil, busqueda)
    puestos = ", ".join(busqueda.puestos)
    reales, remoto = _ciudades_y_remoto(busqueda)
    ciudades = ", ".join(reales)
    if remoto:
        ciudades = f"{ciudades} or fully remote within the country" if reales else "fully remote within the country"
    restricciones = []
    if busqueda.horas_max_semana:
        restricciones.append(f"max {busqueda.horas_max_semana} working hours per week")
    if busqueda.salario_minimo:
        restricciones.append(f"minimum salary {busqueda.salario_minimo:g} {dic.moneda}")
    if busqueda.salario_objetivo:
        restricciones.append(f"target salary {busqueda.salario_objetivo:g} {dic.moneda}")
    restr = "; ".join(restricciones) if restricciones else "none"
    descripcion = (job.get("description") or "")[:MAX_DESCRIPCION]
    return f"""You are an expert recruiter. The candidate is looking for: {_TIPO_TXT[busqueda.tipo]} in {dic.nombre_pais}, {'in ' if reales else ''}{ciudades}.
Wanted roles, in order of priority: {puestos}.
Candidate constraints: {restr}.
Evaluate the job posting against the candidate CV and fill every field of the schema.

Rules:
- tipo: practicas only for internships/prácticas/becas/trainee/student roles; empleo for regular contracts; no_claro if the posting does not say.
- match_score (0-100), judged only on the CV:
  85-100: clearly matches the wanted roles and the CV clearly covers the requirements.
  70-84: closely related to the wanted roles with good coverage.
  40-69: partially related or needs knowledge the CV lacks.
  0-39: unrelated, or not the type of job the candidate is looking for.
- categoria, one of:
{_bullets(cats)}
- ubicacion, one of:
{_bullets(zonas)}
- Use only information in the posting. If something is not stated, say so (null / '{_cat_default(cats)}'). Never invent.
- Salary: report the figures exactly as written (amount, currency, period); do not convert.
- why_it_fits and red_flags must be in Spanish.

### CANDIDATE CV
{cv_text}

### JOB POSTING
- Title: {job.get("title", "")}
- Company: {job.get("company", "")}
- Company industry (if known): {job.get("industry", "")}
- Location: {job.get("location", "")}
- Site: {job.get("site", "")}
- Job type metadata: {job.get("job_type", "")}
- Description:
{descripcion}
"""


def _bullets(opciones: dict[str, str]) -> str:
    return "\n".join(f"  {k}: {v}" for k, v in opciones.items())


# ---------------------------------------------------------------------------
# Llamada a Gemini
# ---------------------------------------------------------------------------
class DailyQuotaExhausted(RuntimeError):
    """La cuota diaria de Gemini se ha agotado: reintentar hoy no sirve."""


def _is_daily_quota(msg: str) -> bool:
    m = msg.replace(" ", "").replace("_", "").lower()
    return "perday" in m or "requestsperday" in m or "dailylimit" in m


def generate_structured(client: Any, prompt: str, schema: Any, model: str, fallback_model: str,
                        temperature: float = 0.1) -> Any:
    from google.genai import types
    from google.genai.errors import APIError

    models = [model] + ([fallback_model] if fallback_model and fallback_model != model else [])
    last_error: Exception | None = None

    for current in models:
        backoff = INITIAL_BACKOFF_SECONDS
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = client.models.generate_content(
                    model=current,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=temperature,
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                    ),
                )
                if isinstance(resp.parsed, schema):
                    return resp.parsed
                if resp.text:
                    return schema.model_validate_json(resp.text)
                raise ValueError("Respuesta vacía de Gemini.")
            except APIError as err:
                last_error = err
                code = getattr(err, "code", 0) or 0
                msg = str(err).lower()
                if code == 404 or "not found" in msg:
                    logger.warning("Modelo '%s' no disponible; pruebo el de respaldo.", current)
                    break
                if code == 429 and _is_daily_quota(msg):
                    if current != models[-1]:
                        logger.warning("Cuota diaria de '%s' agotada; pruebo el modelo de respaldo.", current)
                        break
                    raise DailyQuotaExhausted(str(err)) from err
                if code in {429, 500, 502, 503, 504} or "quota" in msg:
                    if attempt < MAX_RETRIES:
                        logger.warning("Límite/errores de API (%s). Espero %.0fs...", code, backoff)
                        time.sleep(backoff)
                        backoff *= 2
                        continue
                    if current != models[-1]:
                        logger.warning("'%s' sigue sin responder (%s); pruebo el modelo de respaldo.", current, code)
                    break
                raise
            except Exception as exc:
                last_error = exc
                if attempt < MAX_RETRIES:
                    time.sleep(backoff)
                    backoff *= 2
                else:
                    break
    raise RuntimeError(f"No se pudo generar la respuesta: {last_error}")


# ---------------------------------------------------------------------------
# CV que se envía a Gemini
# ---------------------------------------------------------------------------
def load_cv_gemini(perfil_dir: Path, perfil: Perfil) -> str:
    """Lee SOLO `perfil.cv_gemini` (CV sin datos personales); nunca `perfil.cv`."""
    ruta = Path(perfil_dir) / perfil.cv_gemini
    if not ruta.is_file():
        raise FileNotFoundError(
            f"Falta {perfil.cv_gemini} ({ruta}): ejecuta python3 setup.py para generarlo. "
            "Solo ese archivo (sin datos personales) se envía a Gemini."
        )
    try:
        texto = ruta.read_text("utf-8-sig").strip()
    except UnicodeDecodeError:
        raise ValueError(f"{perfil.cv_gemini} no está guardado en UTF-8. Ábrelo y guárdalo como UTF-8 "
                         "(TextEdit: Formato → Convertir a texto sin formato; al guardar, codificación Unicode (UTF-8)).") from None
    if not texto:
        raise ValueError(f"{perfil.cv_gemini} está vacío: revísalo o vuelve a ejecutar python3 setup.py.")
    return texto
