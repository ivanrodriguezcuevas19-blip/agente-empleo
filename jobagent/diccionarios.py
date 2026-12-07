"""Diccionarios por país (diccionarios/{mx,es,us}.yaml) y utilidades de texto/ubicación."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DIR_DICCIONARIOS = Path(__file__).resolve().parent.parent / "diccionarios"
SITIOS_JOBSPY = ("indeed", "linkedin", "glassdoor")


def norm_text(text: object) -> str:
    """Minúsculas, sin tildes y con espacios colapsados."""
    text = unicodedata.normalize("NFKD", "" if text is None else str(text))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", text).strip()


_VARIANTES = {"a": "aáàäâ", "e": "eéèëê", "i": "iíìïî", "o": "oóòöô", "u": "uúùüû", "n": "nñ", "c": "cç"}


def patron_sin_tildes(texto: str) -> str:
    """Regex que encuentra `texto` sin importar tildes (Iván = Ivan); usar con re.I para mayúsculas."""
    out = ""
    for ch in texto:
        base = ch.lower().translate(str.maketrans("áàäâéèëêíìïîóòöôúùüûñç", "aaaaeeeeiiiioooouuuunc"))
        out += f"[{_VARIANTES[base]}]" if base in _VARIANTES else re.escape(ch)
    return out


# Partículas de nombres compuestos: "María del Mar" no debe borrar cada "del" del texto (sí el nombre completo).
_PARTICULAS = {"del", "los", "las", "san", "santa", "van", "von", "der", "den", "das", "dos"}


def borrar_nombre(texto: str, nombre: str, marca: str) -> str:
    """Cambia el nombre completo y cada parte suelta (≥ 3 letras, sin tildes ni mayúsculas) por `marca`."""
    texto = unicodedata.normalize("NFC", texto)   # PDFs de macOS: "i" + tilde combinante no casaría con "í"
    partes = [p for p in re.split(r"[\s-]+", unicodedata.normalize("NFC", nombre).strip()) if p]
    if not partes:
        return texto
    completo = r"[\s-]+".join(patron_sin_tildes(p) for p in partes)
    texto = re.sub(rf"(?<!\w){completo}(?!\w)", marca, texto, flags=re.I)
    for p in partes:
        if len(p) >= 3 and p.lower() not in _PARTICULAS:   # "Li" o "Wu" borrarían demasiado; solo palabras enteras
            texto = re.sub(rf"(?<!\w){patron_sin_tildes(p)}(?!\w)", marca, texto, flags=re.I)
    return texto


def terms_regex(terms: list[str]) -> re.Pattern | None:
    """Regex sobre texto normalizado: términos escapados, con límite de palabra a ambos lados.

    Un `*` al inicio quita el límite izquierdo y un `*` al final el derecho (p. ej. `*trainee*`, `new grad*`).
    Los plurales se escriben como términos propios. Sin términos -> None.
    """
    parts = []
    for raw in dict.fromkeys(terms):
        open_left, open_right = raw.startswith("*"), raw.endswith("*") and len(raw) > 1
        term = norm_text(raw.strip("*"))
        if not term:
            continue
        left = r"(?<![a-z0-9])" if term[0].isalnum() and not open_left else ""
        right = r"(?![a-z0-9])" if term[-1].isalnum() and not open_right else ""
        parts.append(f"{left}{re.escape(term)}{right}")
    return re.compile("|".join(parts)) if parts else None


@dataclass
class CiudadInfo:
    alias: list[str]
    metro: list[str] = field(default_factory=list)
    jobspy: dict[str, str] = field(default_factory=dict)
    excluir: list[str] = field(default_factory=list)   # indica claramente otra ciudad


@dataclass
class Diccionario:
    practicas: list[str]
    seniority: list[str]
    ciudades: dict[str, CiudadInfo]
    country_indeed: str
    moneda: str
    sugerencia_salario: dict[str, float]
    nombre_pais: str
    formato_fecha: str = "%d/%m/%Y"                      # {{FECHA}} de las cartas
    termino_principal: str = ""                            # palabra que se antepone al puesto (combinar_practicas)
    regular_job: list[str] = field(default_factory=list)   # regex sobre texto sin tildes
    excepcion_senior: str = ""                             # regex por subcadena sobre el título original
    pais: list[str] = field(default_factory=list)          # términos que indican el país
    no_pais: list[str] = field(default_factory=list)       # términos que lo descartan


def load_diccionario(pais: str, carpeta: Path = DIR_DICCIONARIOS) -> Diccionario:
    path = Path(carpeta) / f"{pais}.yaml"
    if not path.exists():
        raise ValueError(f"No hay diccionario para el país '{pais}' ({path})")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise ValueError(f"{path.name}: no se pudo leer (YAML mal formado o no está en UTF-8): {e}") from None
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name}: el diccionario debe ser un mapa de campos")
    try:
        return _construir(raw)
    except KeyError as e:
        raise ValueError(f"{path.name}: falta la clave obligatoria '{e.args[0]}'") from None
    except (AttributeError, TypeError, ValueError) as e:
        raise ValueError(f"{path.name}: algún campo tiene un tipo incorrecto ({e})") from None


def _construir(raw: dict) -> Diccionario:
    ciudades = {name: CiudadInfo(alias=list(c.get("alias", [name])), metro=list(c.get("metro", [])),
                                 jobspy=dict(c.get("jobspy", {})), excluir=list(c.get("excluir", [])))
                for name, c in (raw.get("ciudades") or {}).items()}
    return Diccionario(
        practicas=list(raw["practicas"]), seniority=list(raw["seniority"]), ciudades=ciudades,
        country_indeed=raw["country_indeed"], moneda=raw["moneda"],
        sugerencia_salario={k: float(v) for k, v in raw["sugerencia_salario"].items()},
        nombre_pais=raw["nombre_pais"], formato_fecha=str(raw.get("formato_fecha", "%d/%m/%Y")),
        termino_principal=str(raw["termino_principal"]).strip(),
        regular_job=list(raw.get("regular_job", [])),
        excepcion_senior=raw.get("excepcion_senior", ""),
        pais=list(raw.get("pais", [])), no_pais=list(raw.get("no_pais", [])))


def ciudad_info(dic: Diccionario, ciudad: str) -> CiudadInfo:
    """Info de la ciudad (por nombre o alias, sin tildes/mayúsculas) o un valor por defecto si no está listada."""
    wanted = norm_text(ciudad)
    for name, info in dic.ciudades.items():
        if wanted == norm_text(name) or wanted in {norm_text(a) for a in info.alias}:
            return info
    return CiudadInfo(alias=[ciudad], metro=[], jobspy={s: ciudad for s in SITIOS_JOBSPY})
