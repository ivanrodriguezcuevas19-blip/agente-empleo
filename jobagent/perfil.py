"""Carga y validación de perfil.yaml, con errores en español."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


_FILTROS = ("intern", "senior", "senior_excepcion", "regular_job", "rank_1", "rank_2")   # filtros.reglas_para


class PerfilError(ValueError):
    """Error de perfil.yaml con mensaje en español, listo para imprimir."""


class Busqueda(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tipo: Literal["practicas", "empleo", "ambos"]
    pais: Literal["mx", "es", "us"]
    ciudades: list[str] = Field(min_length=1)
    puestos: list[str] = Field(min_length=1)
    palabras_practicas: Literal["auto"] | list[str] = "auto"
    excluir: list[str] = []
    salario_minimo: float | None = None
    salario_objetivo: float | None = None
    horas_max_semana: int | None = None
    antiguedad_dias: Literal["auto"] | int = "auto"
    combinar_practicas: bool = True
    excluir_fuera: bool = True

    @field_validator("antiguedad_dias", mode="before")
    @classmethod
    def _rango_antiguedad(cls, v: Any) -> Any:
        if v == "auto":
            return v
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError('debe ser "auto" o un número de días entre 1 y 60')
        if not 1 <= v <= 60:
            raise ValueError(f"{v} está fuera de rango; usa un número de días entre 1 y 60, o auto")
        return v

    @field_validator("palabras_practicas", mode="before")
    @classmethod
    def _palabras(cls, v: Any) -> Any:
        if v == "auto" or (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            return v
        raise ValueError('debe ser "auto" o una lista de palabras')


class Fuentes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    indeed: bool
    linkedin: bool
    glassdoor: bool
    stc: bool
    empresas: bool


class LinkedInCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_busquedas: int = 4
    pausa_s: float = 60
    espera_bloqueo_s: float = 240


class CartasCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")

    activar: bool = True
    prioridad_minima: int = 60
    max_por_ejecucion: int = 2
    plantilla: str = "auto"


class Prioridad(BaseModel):
    """Ajustes de la puntuación (spec §9); los valores por defecto son los de la puntuación de Iván."""
    model_config = ConfigDict(extra="forbid")

    match: float = 0.6
    categoria: dict[str, float] = {}
    ubicacion: dict[str, float] = {}
    salario_max: float = 20
    categorias_principales: list[str] | None = None   # None = todas menos la categoría por defecto


def fuentes_por_defecto(paises: set[str], empresas: bool = False) -> Fuentes:
    """Tabla de la spec §8: Glassdoor solo con búsquedas en España. STC nunca por defecto: solo busca prácticas de
    datos/IA en Madrid, así que se pide con `stc: true` [Iván, 2026-12-04]."""
    return Fuentes(indeed=True, linkedin=True, glassdoor="es" in paises, stc=False, empresas=empresas)


# Claves obligatorias de cada tipo de web (formato SOURCES de probe_careers.py:54-76)
_EMPRESA_CLAVES = {"greenhouse": ("tokens",), "lever": ("token",), "recruitee": ("token",), "personio": ("token",),
                   "teamtailor": ("url",), "workday": ("host", "tenant", "sites"), "smartrecruiters": ("token",),
                   "amazon": ()}


class Empresa(BaseModel):
    """Una web de empleo de empresa, con las mismas claves que SOURCES de producción."""
    model_config = ConfigDict(extra="forbid")

    id: str
    company: str
    kind: Literal["greenhouse", "lever", "recruitee", "personio", "teamtailor", "workday", "smartrecruiters",
                  "amazon"]
    pais: Literal["mx", "es", "us"] | None = None   # None = el de la primera búsqueda (lo rellena Perfil)
    consultas: list[str] = []                        # Workday/Amazon; vacío = por defecto según el país
    token: str | None = None
    tokens: list[str] | None = None
    url: str | None = None
    host: str | None = None
    tenant: str | None = None
    sites: list[str] | None = None
    verified: bool | None = None

    @model_validator(mode="after")
    def _claves_del_tipo(self) -> "Empresa":
        falta = [c for c in _EMPRESA_CLAVES[self.kind] if not getattr(self, c)]
        if falta:
            raise ValueError(f'"{self.company}" ({self.kind}) necesita {", ".join(falta)}')
        return self

    def fuente(self) -> dict[str, Any]:
        """El dict de SOURCES que esperan las funciones de empresas.py (sin pais ni consultas)."""
        return self.model_dump(exclude_none=True, exclude={"pais", "consultas"})


class FiltrosWeb(BaseModel):
    """Regex opcionales para las webs de empresas y STC (equivalen a DS_RE, DATA_RE... de probe_careers.py)."""
    model_config = ConfigDict(extra="forbid")

    destacado: str | None = None
    relacionado: str | None = None
    practicas: str | None = None
    senior: str | None = None
    excluir: str | None = None
    ciudad: str | None = None
    pais: str | None = None
    fuera: str | None = None

    @model_validator(mode="after")
    def _regex(self) -> "FiltrosWeb":
        for clave, patron in self.model_dump(exclude_none=True).items():
            if not patron.strip():
                raise ValueError(f"{clave}: está vacío; escribe una expresión regular o borra la clave")
            try:
                re.compile(patron, re.IGNORECASE)
            except re.error as e:
                raise ValueError(f'{clave}: "{patron}" no es una expresión regular válida '
                                 f"(error en la posición {e.pos})") from None
        return self


class Perfil(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nombre: str
    idioma_cartas: Literal["oferta", "es", "en"] = "oferta"
    cv: str = "cv.md"
    cv_gemini: str = "cv_para_gemini.md"
    busquedas: list[Busqueda] = Field(min_length=1)
    fuentes: Fuentes
    linkedin: LinkedInCfg = LinkedInCfg()
    empresas: list[Empresa] = []
    filtros_web: FiltrosWeb | None = None
    cartas: CartasCfg = CartasCfg()
    prioridad: Prioridad = Prioridad()
    categorias: dict[str, str] = {}
    zonas: dict[str, str] = {}
    filtros: dict[str, str] = {}

    @model_validator(mode="before")
    @classmethod
    def _preparar(cls, datos: Any) -> Any:
        if not isinstance(datos, dict):
            return datos
        datos = dict(datos)
        if "eventos" in datos:   # quitado el 2026-12-04 (decisión de Iván)
            raise ValueError("eventos: la opción ya no existe; bórrala del perfil")
        busquedas = datos.get("busquedas")
        paises: set[str] = set()
        if isinstance(busquedas, list):
            nuevas = []
            for i, b in enumerate(busquedas, start=1):
                if isinstance(b, dict):
                    b = dict(b)
                    if isinstance(b.get("pais"), str):
                        paises.add(b["pais"])
                    if not b.get("id"):
                        b["id"] = f"{b.get('pais', 'busqueda')}-{i}"
                nuevas.append(b)
            datos["busquedas"] = nuevas
        base = fuentes_por_defecto(paises, empresas=bool(datos.get("empresas")))
        if isinstance(datos.get("empresas"), list) and isinstance(busquedas, list) and busquedas:
            pais = busquedas[0].get("pais") if isinstance(busquedas[0], dict) else None
            datos["empresas"] = [{**e, "pais": e.get("pais") or pais} if isinstance(e, dict) else e
                                 for e in datos["empresas"]]
        f = datos.get("fuentes")
        if f is None or (isinstance(f, str) and f.strip().lower() == "auto"):
            datos["fuentes"] = base
        elif isinstance(f, dict):
            datos["fuentes"] = {**base.model_dump(), **f}
        return datos

    @model_validator(mode="after")
    def _ids_unicos(self) -> "Perfil":
        vistos: set[str] = set()
        for i, b in enumerate(self.busquedas):
            if b.id in vistos:
                raise ValueError(
                    f'busquedas[{i}].id: "{b.id}" está duplicado; cada búsqueda necesita un id distinto'
                )
            vistos.add(b.id)
        return self

    @model_validator(mode="after")
    def _empresas_con_busqueda(self) -> "Perfil":
        paises = {b.pais for b in self.busquedas}
        for e in self.empresas:
            if e.pais not in paises:
                raise ValueError(f"empresas: {e.company} tiene pais: {e.pais}, pero no hay ninguna búsqueda con "
                                 f"pais: {e.pais}; cambia su pais o añade esa búsqueda")
        return self

    @model_validator(mode="after")
    def _stc_solo_madrid(self) -> "Perfil":
        if self.fuentes.stc and not any(b.pais == "es" and any(c.strip().lower() == "madrid" for c in b.ciudades)
                                        for b in self.busquedas):
            raise ValueError("fuentes.stc: Spanish Top Tech Companies solo funciona con una búsqueda en Madrid "
                             "(pais: es, ciudades con \"Madrid\"); quítalo o pon stc: false")
        return self

    @model_validator(mode="after")
    def _regex_de_filtros(self) -> "Perfil":
        for clave, patron in self.filtros.items():
            if clave not in _FILTROS:
                raise ValueError(f"filtros.{clave}: clave desconocida; las válidas son {', '.join(_FILTROS)}")
            if not patron.strip() and clave != "senior_excepcion":   # "" casaría con todo (p. ej. todo sería senior)
                raise ValueError(f"filtros.{clave}: está vacío; escribe una expresión regular o borra la clave")
            try:
                re.compile(patron, re.IGNORECASE)
            except re.error as e:
                raise ValueError(f'filtros.{clave}: "{patron}" no es una expresión regular válida '
                                 f"(error en la posición {e.pos}); corrígela o bórrala") from None
        return self


def _ruta(loc: tuple) -> str:
    out = ""
    for p in loc:
        out += f"[{p}]" if isinstance(p, int) else (f".{p}" if out else str(p))
    return out


def _mensaje(err: dict) -> str:
    campo = _ruta(err["loc"])
    tipo = err["type"]
    if tipo == "literal_error":
        validos = err["ctx"]["expected"].replace("'", "").replace(" or ", " o ")
        return f'{campo}: "{err["input"]}" no es válido; usa {validos}'
    if tipo == "missing":
        return f"{campo}: falta este campo obligatorio; añádelo al perfil"
    if tipo == "extra_forbidden":
        modelo = _SUBMODELOS.get(err["loc"][0]) if len(err["loc"]) == 2 else None
        validos = f" (válidos: {', '.join(modelo.model_fields)})" if modelo else ""
        return f"{campo}: campo desconocido{validos}; revisa la ortografía o bórralo"
    if tipo == "value_error":
        msg = str(err["msg"]).removeprefix("Value error, ")
        return f"{campo}: {msg}" if campo else msg
    if campo == "busquedas" and (tipo == "too_short" or err.get("input") is None):
        return "busquedas: hace falta al menos una búsqueda; añade una con tipo, pais, ciudades y puestos"
    ultimo = err["loc"][-1] if err["loc"] else None
    if ultimo in _VACIOS and len(err["loc"]) == 3 and (tipo == "too_short" or err.get("input") is None):
        return f"{campo}: {_VACIOS[ultimo]}"
    valor = err.get("input")
    visto = "vacío" if valor is None else f'"{valor}"'
    esperado = _TIPOS.get(tipo) or _TIPOS.get(re.sub(r"_(parsing|type)$", "_type", tipo))
    if esperado:
        return f"{campo}: valor {visto} no válido; se esperaba {esperado}"
    return f"{campo}: valor {visto} no válido"


_SUBMODELOS = {"prioridad": Prioridad, "fuentes": Fuentes, "linkedin": LinkedInCfg, "cartas": CartasCfg,
               "filtros_web": FiltrosWeb}

_VACIOS = {
    "puestos": 'hace falta al menos un puesto; p. ej. puestos: ["data analyst"]',
    "ciudades": 'hace falta al menos una ciudad (o "Remoto"); p. ej. ciudades: ["Madrid"]',
}

_TIPOS = {
    "string_type": "texto",
    "bool_type": "verdadero o falso (true/false)",
    "bool_parsing": "verdadero o falso (true/false)",
    "list_type": "una lista",
    "int_type": "un número entero",
    "int_parsing": "un número entero",
    "int_from_float": "un número entero",
    "float_type": "un número",
    "float_parsing": "un número",
    "dict_type": "un mapa de campos",
    "model_type": "un mapa de campos",
}


class _ClaveRepetida(yaml.YAMLError):
    pass


class _CargadorSinDuplicados(yaml.SafeLoader):
    """safe_load se queda en silencio con la última de dos claves iguales; aquí es un error."""

    def construct_mapping(self, node, deep=False):
        vistas: set[str] = set()
        for k, _ in node.value:
            if isinstance(k, yaml.ScalarNode) and k.tag != "tag:yaml.org,2002:merge":
                if k.value in vistas:
                    raise _ClaveRepetida(f"clave repetida «{k.value}» en la línea {k.start_mark.line + 1}; "
                                         "deja solo una (la segunda borraría la primera)")
                vistas.add(k.value)
        return super().construct_mapping(node, deep)


def load_perfil(path: Path) -> Perfil:
    path = Path(path)
    try:
        texto = path.read_text("utf-8-sig")
    except UnicodeDecodeError as e:
        raise PerfilError(
            f"{path.name} no está guardado en UTF-8. En TextEdit: Formato → Convertir a texto sin formato; "
            "al guardar, codificación Unicode (UTF-8)."
        ) from e
    except OSError as e:
        raise PerfilError(f"No se pudo leer {path}: {e.strerror or e}") from e
    try:
        datos = yaml.load(texto, Loader=_CargadorSinDuplicados)
    except _ClaveRepetida as e:
        raise PerfilError(f"{path.name}: {e}") from None
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        donde = f" (línea {mark.line + 1}, columna {mark.column + 1})" if mark else ""
        problema = getattr(e, "problem", None) or str(e)
        raise PerfilError(f"{path.name}: YAML mal formado{donde}: {problema}. Revisa la indentación.") from e
    if not isinstance(datos, dict):
        raise PerfilError(f"{path.name}: el perfil debe ser un mapa de campos (nombre, busquedas, ...)")
    try:
        return Perfil.model_validate(datos)
    except ValidationError as e:
        lineas = "\n".join(f"  - {_mensaje(err)}" for err in e.errors())
        raise PerfilError(f"{path.name} tiene errores:\n{lineas}") from e
