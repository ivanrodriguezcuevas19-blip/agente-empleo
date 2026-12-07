"""Lógica pura del asistente de configuración (setup.py): CV anonimizado, prompt de variaciones, JSON del LLM,
perfil.yaml y .env. Sin entrada/salida interactiva: eso va en setup.py."""
from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

from .diccionarios import borrar_nombre, load_diccionario, norm_text

BORRADO = "[dato eliminado]"
MIN_CARACTERES_CV = 200
NOMBRE_PAIS = {"mx": "México", "es": "España", "us": "Estados Unidos"}
TIPO_TEXTO = {"practicas": "prácticas", "empleo": "empleo", "ambos": "prácticas o empleo"}


# ---------------- CV ----------------
def extraer_texto_cv(ruta: Path) -> str:
    ruta = Path(ruta)
    suf = ruta.suffix.lower()
    if suf not in {".md", ".txt", ".pdf"}:
        raise ValueError(f"Formato de CV no soportado ({suf or 'sin extensión'}): usa un .pdf, .md o .txt.")
    if not ruta.is_file():
        raise ValueError(f"No encuentro el CV en {ruta}.")
    if suf == ".pdf":
        from pypdf import PdfReader
        try:
            texto = "\n".join(pg.extract_text() or "" for pg in PdfReader(ruta).pages)
        except Exception:   # pypdf lanza tipos variados con PDFs rotos o cifrados
            raise ValueError(f"No pude abrir {ruta.name} como PDF: exporta tu CV a .md o .txt y úsalo.") from None
    else:
        try:
            texto = ruta.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{ruta.name} no está en UTF-8: guárdalo como UTF-8 o exporta tu CV a .md.") from None
    if len(texto.strip()) < MIN_CARACTERES_CV:
        raise ValueError(f"No pude leer texto de {ruta.name} (¿es un PDF escaneado?): exporta tu CV a .md o .txt.")
    return texto.strip()


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
# dominio suelto o con ruta (luciahdz.com, behance.net/ana); solo en minúsculas y con dominios conocidos para
# respetar "ASP.NET/Core" y "Node.js/Express"
_DOMINIO = re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|dev|io|me|net|org|app|site|page|mx|es|ai|co|info)"
                      r"(?:\.[a-z]{2})?(?:/\S*|\b)")
_KW_NAC = r"\b(fecha de nacimiento|nacid[oa]|nacimiento|date of birth|born|dob)\b"
_MES = r"(?:ene|feb|mar|abr|may|jun|jul|ago|sep|oct|nov|dic|jan|apr|aug|dec)[a-z]*\b"
_NAC_ETIQUETA = re.compile(_KW_NAC + r"([ \t]*:)[^\n]*", re.I)                       # "Fecha de nacimiento: ..."
_NAC_FECHA = re.compile(_KW_NAC + rf"[ \t]+(?:(?:on|el|en|in|the)[ \t]+)?(?=\d|{_MES})[^\n]*", re.I)
_TELEFONO = re.compile(r"\+?\(?\d[\d \t().-]{6,}\d")
_MILES = re.compile(r"\d{1,3}(?:\.\d{3})+")                                          # 12.345.678


def _telefono(m: re.Match) -> str:
    t = m.group(0)
    grupos = re.findall(r"\d+", t)
    if sum(map(len, grupos)) < 8 or _MILES.fullmatch(t):
        return t
    es_fecha = not t.startswith("+") and any(len(g) == 4 for g in grupos) and all(
        len(g) <= 2 or re.fullmatch(r"(?:19|20)\d\d", g) for g in grupos)   # 01-2019 - 06-2023, 01-02-2020
    return t if es_fecha else BORRADO


def quitar_contacto(texto: str, marca: str = BORRADO) -> str:
    """Emails, URLs, dominios y teléfonos → `marca` (también lo usan las cartas, con [CONTACTO])."""
    texto = _EMAIL.sub(marca, texto)
    texto = _URL.sub(marca, texto)
    texto = _DOMINIO.sub(marca, texto)
    return _TELEFONO.sub(lambda m: marca if _telefono(m) == BORRADO else m.group(0), texto)


def anonimizar_cv(texto: str, nombre: str) -> str:
    texto = quitar_contacto(unicodedata.normalize("NFC", texto))
    texto = _NAC_ETIQUETA.sub(lambda m: f"{m.group(1)}{m.group(2)} {BORRADO}", texto)
    texto = _NAC_FECHA.sub(lambda m: f"{m.group(1)} {BORRADO}", texto)
    return borrar_nombre(texto, nombre, BORRADO)


# ---------------- variaciones de puesto ----------------
def prompt_variaciones(pais: str, tipo: str, puesto: str, ciudades: list[str], resumen_cv: str) -> str:
    """Prompt de spec/PROMPT §5.3 (modo manual y base del modo A)."""
    nombre_pais = NOMBRE_PAIS[pais]
    idiomas = "inglés" if pais == "us" else "español (incluye variantes en inglés si se usan allí)"
    return f"""Actúa como reclutador experto en el mercado laboral de {nombre_pais}.
Busco {TIPO_TEXTO[tipo]} de "{puesto}" en {", ".join(ciudades)}. Mi perfil: {resumen_cv.strip()}
Devuélveme SOLO un JSON válido, sin texto adicional, con esta forma:
{{"titulos": [...], "palabras_practicas": [...], "excluir": [...]}}
Reglas:
- "titulos": 6–10 títulos de puesto equivalentes, tal como aparecen en portales de {nombre_pais}, en {idiomas}. Nada de títulos senior.
- "palabras_practicas": solo si TIPO=prácticas; términos locales para becas/prácticas en {nombre_pais} (p. ej. en México: becario, practicante, servicio social, residencia profesional).
- "excluir": palabras que indiquen que la oferta NO encaja (senioridad, años de experiencia altos, áreas parecidas pero distintas).
- No inventes empresas ni datos; si dudas de un término, no lo incluyas.
"""


_COMILLAS = str.maketrans({"“": '"', "”": '"', "„": '"'})
_CLAVES = ("titulos", "palabras_practicas", "excluir")


def _objetos(texto: str) -> list[dict]:
    dec, out = json.JSONDecoder(), []
    for i, ch in enumerate(texto):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(texto, i)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
    return out


def _dedup(valores: list[str]) -> list[str]:
    vistos, out = set(), []
    for v in valores:
        v = v.strip()
        if v and norm_text(v) not in vistos:
            vistos.add(norm_text(v))
            out.append(v)
    return out


def parse_respuesta_llm(texto: str) -> dict:
    """Acepta ```json…```, texto alrededor y comillas tipográficas; error en español si no hay un JSON válido."""
    texto = (texto or "").strip()
    if not texto:
        raise ValueError("No has pegado nada: copia la respuesta completa del LLM y pégala.")
    objetos = _objetos(texto)
    if not any("titulos" in o for o in objetos):   # p. ej. “comillas” tipográficas o un ejemplo delante
        objetos = [o for o in _objetos(texto.translate(_COMILLAS)) if "titulos" in o] or objetos
    if not objetos:
        raise ValueError('No encontré un JSON válido en lo que pegaste. Debe empezar por { y tener "titulos", '
                         '"palabras_practicas" y "excluir". Pídele al LLM que responda solo con el JSON.')
    obj = next((o for o in objetos if "titulos" in o), objetos[0])
    out = {}
    for clave in _CLAVES:
        if clave not in obj and clave == "titulos":
            raise ValueError(f'Al JSON le falta la clave "{clave}". Vuelve a pedírselo al LLM.')
        v = obj.get(clave) or []   # en empleo el LLM suele omitir "palabras_practicas" o ponerla a null
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError(f'"{clave}" debe ser una lista de textos, por ejemplo ["a", "b"].')
        out[clave] = _dedup(v)
    if not out["titulos"]:
        raise ValueError('"titulos" está vacío: hace falta al menos un título de puesto.')
    return out


# ---------------- perfil.yaml y .env ----------------
def construir_perfil(respuestas: dict[str, Any]) -> dict[str, Any]:
    """Respuestas del asistente → dict para yaml.safe_dump que load_perfil acepta.

    respuestas = {nombre, cv?, linkedin? (True por defecto), busquedas: [{tipo, pais, ciudades, puesto, titulos?,
    palabras_practicas?, excluir?, salario_minimo?, salario_objetivo?, horas_max_semana?}]}
    """
    busquedas = []
    for i, b in enumerate(respuestas["busquedas"], start=1):
        busquedas.append({
            "id": f"{b['pais']}-{i}",
            "tipo": b["tipo"],
            "pais": b["pais"],
            "ciudades": list(b["ciudades"]),
            "puestos": _dedup([b["puesto"], *b.get("titulos", [])]),
            "palabras_practicas": list(b.get("palabras_practicas") or []) or "auto",
            "excluir": list(b.get("excluir", [])),
            "salario_minimo": b.get("salario_minimo"),
            "salario_objetivo": b.get("salario_objetivo"),
            "horas_max_semana": b.get("horas_max_semana"),
            "antiguedad_dias": "auto",
        })
    return {
        "nombre": respuestas["nombre"],
        "idioma_cartas": "oferta",
        "cv": respuestas.get("cv", "cv.md"),
        "cv_gemini": "cv_para_gemini.md",
        "busquedas": busquedas,
        "fuentes": "auto" if respuestas.get("linkedin", True) else {"linkedin": False},
    }


def _comillas_env(valor: str) -> str:
    return '"' + valor.replace("\\", "\\\\").replace('"', '\\"') + '"'


def escribir_env(ruta: Path, clave: str, contacto: str | None) -> None:
    clave = clave.strip()
    if not clave or re.search(r"\s", clave):
        raise ValueError("La clave de Gemini está vacía o tiene espacios/saltos de línea: cópiala de nuevo.")
    lineas = [f"GEMINI_API_KEY={_comillas_env(clave)}"]
    contacto = " ".join((contacto or "").split())
    if contacto:
        lineas.append(f"CONTACT_LINE={_comillas_env(contacto)}")
    ruta = Path(ruta)
    fd = os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # nunca legible por otros, ni un instante
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lineas) + "\n")
    os.chmod(ruta, 0o600)   # si ya existía con otros permisos


def sugerencia_salario(pais: str, tipo: str) -> float | None:
    """Mensual, en la moneda del país; orientativa y sin verificar (setup.py lo dice)."""
    return load_diccionario(pais).sugerencia_salario.get("practicas" if tipo == "ambos" else tipo)
