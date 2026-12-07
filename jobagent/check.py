"""`run.py --check`: comprueba la instalación y el perfil, y dice en lenguaje claro qué falla."""
from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from .consultas import build_consultas, ventana_dias
from .diccionarios import load_diccionario
from .evaluador import DEFAULT_MODEL, load_cv_gemini
from .perfil import PerfilError, load_perfil

Resultado = list[tuple[bool, str]]


def _gemini(client_factory: Callable[[str], Any], clave: str) -> tuple[bool, str]:
    from google.genai.errors import APIError
    sin_red: tuple[type[BaseException], ...] = (ConnectionError, TimeoutError)
    for mod in ("httpx2", "httpx"):   # google-genai 3.6.1 usa httpx2; versiones anteriores, httpx
        try:
            sin_red += (__import__(mod).TransportError,)
        except ImportError:
            pass
    modelo = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    try:
        client = client_factory(clave)   # en una variable: si se libera, google-genai cierra la conexión
        client.models.generate_content(model=modelo, contents="Responde solo: ok")
    except APIError as err:   # el texto del error no se muestra: podría llevar la clave
        code = getattr(err, "code", 0) or 0
        if code in (401, 403) or "api key" in str(err).lower() or "api_key" in str(err).lower():
            return False, "Gemini: clave no válida. Revisa GEMINI_API_KEY en .env o vuelve a ejecutar python3 setup.py."
        if code == 429:
            return False, "Gemini: cuota agotada por ahora. Prueba más tarde."
        if code == 404:
            return False, f"Gemini: el modelo {modelo} no está disponible (revisa GEMINI_MODEL en .env)."
        return False, f"Gemini rechazó la petición (error {code})."
    except sin_red:
        return False, "Gemini: sin conexión a internet (o Google no responde). Revisa tu red."
    except Exception as exc:
        return False, f"Gemini: error inesperado ({type(exc).__name__})."
    return True, f"Gemini responde (modelo {modelo})."


def comprobar(perfil_path: Path, datos_dir: Path, con_linkedin: bool, client_factory=None,
              scrape_fn=None) -> Resultado:
    res: Resultado = []
    v = sys.version_info
    res.append((v >= (3, 11), f"Python {v.major}.{v.minor}" + ("" if v >= (3, 11) else
                                                                ": hace falta 3.11 o superior.")))
    res.append((True, "Entorno virtual (.venv) activo.") if sys.prefix != sys.base_prefix else
               (False, "No estás dentro del entorno virtual: ejecuta .venv/bin/python run.py --check."))
    clave = os.getenv("GEMINI_API_KEY", "").strip()
    res.append((True, "GEMINI_API_KEY configurada (no se muestra).") if clave else
               (False, f"Falta GEMINI_API_KEY en {Path(datos_dir) / '.env'}: ejecuta python3 setup.py."))

    try:
        perfil = load_perfil(perfil_path)
    except PerfilError as exc:
        perfil = None
        res.append((False, str(exc)))
    else:
        res.append((True, f"{Path(perfil_path).name} válido ({len(perfil.busquedas)} búsqueda(s))."))
        try:
            load_cv_gemini(Path(perfil_path).parent, perfil)
            res.append((True, f"{perfil.cv_gemini} listo."))
        except (OSError, ValueError) as exc:
            res.append((False, str(exc)))

    if clave:
        if client_factory is None:
            from .pipeline import cliente_gemini as client_factory
        ok, msg = _gemini(client_factory, clave)
        res.append((ok, msg.replace(clave, "***")))

    if perfil is None:
        return res   # lo demás depende del perfil
    hoy = dt.date.today()
    try:
        dics = {b.pais: load_diccionario(b.pais) for b in perfil.busquedas}
        consultas, avisos = build_consultas(perfil, dics, {b.id: ventana_dias(b.antiguedad_dias, None, hoy)
                                                           for b in perfil.busquedas})
    except (OSError, ValueError, KeyError) as exc:
        res.append((False, str(exc)))
        return res
    res += [(False, a) for a in avisos]
    if not avisos:
        res.append((True, "Consultas: " + ", ".join(f"{s} {len(cs)}" for s, cs in consultas.items()) + "."))

    if scrape_fn is None:
        from .fuentes.jobspy_src import scrape as scrape_fn
    with tempfile.TemporaryDirectory() as tmp:   # estado aparte: la prueba no mueve la rotación de LinkedIn
        for site, lista in consultas.items():
            if not lista or (site == "linkedin" and not con_linkedin):
                continue
            c = replace(lista[0], results_wanted=1)
            try:
                r = scrape_fn({site: [c]}, perfil.linkedin, Path(tmp) / "linkedin_state.json",
                              delay_s=0, log=lambda _m: None)
            except Exception as exc:
                res.append((False, f"{site}: error al buscar ({type(exc).__name__}: {exc})."))
                continue
            if len(r.df):
                res.append((True, f"{site} responde ('{c.query}' en {c.location})."))
            elif site in r.bloqueados:
                res.append((False, f"{site}: nos ha bloqueado por ahora (demasiadas peticiones). Prueba más tarde."))
            else:
                res.append((False, f"{site}: sin resultados para '{c.query}' en {c.location}. "
                                   "Revisa la conexión, o puede que no haya ofertas recientes."))
    res += _fuentes_web(perfil)
    if not con_linkedin and consultas.get("linkedin"):
        res.append((True, "LinkedIn no se prueba (para no gastar su margen); usa --check --con-linkedin."))
    return res


def _fuentes_web(perfil: Any) -> Resultado:
    """Una petición a la primera web de empresa y la descarga del índice de STC (volumen bajo)."""
    res: Resultado = []
    hoy = dt.date.today()
    if perfil.fuentes.empresas and perfil.empresas:
        from .fuentes import empresas
        e = perfil.empresas[0]
        busquedas = [(b, None) for b in perfil.busquedas]
        e = e.model_copy(update={"consultas": list(empresas._consultas_para(e, e.pais, busquedas)[:1])})   # volumen bajo
        try:
            n = len(empresas.descargar(e, busquedas, empresas.Http(), hoy))
            res.append((True, f"Webs de empresas: {e.company} responde ({n} ofertas)."))
        except Exception as exc:
            res.append((False, f"Webs de empresas: {e.company} no responde ({str(exc)[:80]}); revisa sus datos en el perfil (token, url, host…)."))
    if perfil.fuentes.stc:
        from .fuentes import stc
        with tempfile.TemporaryDirectory() as tmp:   # sin copia de respaldo: se prueba la descarga de verdad
            index = stc.download_index(Path(tmp) / "stc_cache.json", lambda _m: None)
        if index:
            res.append((True, f"Spanish Top Tech Companies responde ({len(index.get('jobs') or [])} ofertas en el índice)."))
        else:
            res.append((False, "Spanish Top Tech Companies no responde; prueba más tarde."))
    return res
