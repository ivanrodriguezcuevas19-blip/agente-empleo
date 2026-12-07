"""Búsqueda con JobSpy: Indeed y Glassdoor en un hilo, LinkedIn (rotación y espera por 429) en otro.

Traslado de `scrape_jobs_madrid` (agent.py) con la misma lógica por sitio; lo nuevo es que LinkedIn,
con sus pausas largas, corre en paralelo con Indeed/Glassdoor en lugar de esperar a que acaben.
"""
from __future__ import annotations

import datetime as dt
import inspect
import json
import logging
import re
import threading
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pandas as pd

from jobagent.consultas import Consulta
from jobagent.perfil import LinkedInCfg

logger = logging.getLogger("jobagent")

SITES = ("indeed", "linkedin", "glassdoor", "google", "zip_recruiter")
_LOGGER_SITE = {"ziprecruiter": "zip_recruiter"}   # el logger es jobspy.ziprecruiter, el sitio zip_recruiter
_DESC_429 = re.compile(r"^job \S+: response status code 429")


class BlockDetector(logging.Handler):
    """Detecta los avisos 429 que JobSpy registra y apunta qué web nos ha bloqueado."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.blocked: set[str] = set()
        self.errors: set[str] = set()          # cualquier ERROR de JobSpy (sin red, timeout...), por web
        self.desc_429: dict[str, int] = {}     # 429 al pedir descripciones: no es bloqueo de la búsqueda

    def emit(self, record: logging.LogRecord) -> None:
        parts = record.name.lower().split(".")
        if parts[0] != "jobspy":
            return   # webs de empresas, índice o eventos (en otros hilos): no son bloqueos de JobSpy
        text = record.getMessage()
        msg = f"{record.name} {text}".lower()
        sites = {_LOGGER_SITE.get(parts[1], parts[1])} if len(parts) > 1 else {s for s in SITES if s in msg}
        if _DESC_429.match(text):
            # Con verbose=0 (producción) este aviso nunca llegaba: contarlo como bloqueo añadiría esperas.
            for site in sites:
                self.desc_429[site] = self.desc_429.get(site, 0) + 1
            return
        if record.levelno >= logging.ERROR:
            self.errors |= sites
            # Glassdoor no lanza excepción: registra un error y devuelve 0 (403, captcha, ubicación...)
            if "glassdoor" in sites:
                self.blocked.add("glassdoor")
        if "429" in msg or "blocked" in msg:
            self.blocked |= sites


@dataclass
class ScrapeResult:
    df: pd.DataFrame
    bloqueados: set[str] = field(default_factory=set)
    desc_429: int = 0


class _Cancelado(Exception):
    """El hilo principal pidió parar (Ctrl+C u otro error): se abandona la búsqueda sin más."""


def _load_linkedin_index(path: Path, n: int) -> int:
    try:
        return int(json.loads(path.read_text(encoding="utf-8"))["next_index"]) % n
    except Exception:
        return 0


def _save_linkedin_index(path: Path, idx: int, lista: list[Consulta]) -> None:
    path.write_text(json.dumps({
        "next_index": idx % len(lista),
        "next_query": lista[idx % len(lista)].query,
        "updated": dt.datetime.now().isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def scrape(consultas: dict[str, list[Consulta]], li_cfg: LinkedInCfg, state_path: Path, delay_s: float = 8.0,
           log: Callable[[str], object] = logger.info, *,
           dormir: Callable[[float], object] | None = None) -> ScrapeResult:
    """Lanza las consultas de JobSpy. `dormir` sustituye a la espera interrumpible (solo para pruebas)."""
    try:
        from jobspy import scrape_jobs
    except ImportError:
        logger.error("Falta JobSpy. Instala con: pip install -U python-jobspy")
        raise

    params = inspect.signature(scrape_jobs).parameters
    desc_flag = "fetch_description" if "fetch_description" in params else "linkedin_fetch_description"
    detector = BlockDetector()
    stop = threading.Event()
    espera = dormir or stop.wait

    def pausa(segundos: float) -> None:
        espera(segundos)
        if stop.is_set():
            raise _Cancelado

    def run(c: Consulta, frames: list[pd.DataFrame]) -> int:
        """Lanza una búsqueda. Devuelve nº de resultados (-1 si hubo error)."""
        if stop.is_set():
            raise _Cancelado
        log(f"Buscando '{c.query}' en {c.site} ({c.location})...")
        try:
            df = scrape_jobs(
                site_name=[c.site], search_term=c.query, location=c.location, country_indeed=c.country_indeed,
                hours_old=c.hours_old, results_wanted=c.results_wanted, is_remote=c.is_remote,
                verbose=1, **{desc_flag: True},
            )
        except Exception as exc:
            if "429" in str(exc) or "blocked" in str(exc).lower():
                detector.blocked.add(c.site)
            logger.warning("Fallo en '%s' (%s): %s", c.query, c.site, exc)
            return -1
        count = 0 if df is None else len(df)
        if count:
            df = df.copy()
            df["search_query"] = c.query
            df["busqueda_id"] = c.busqueda_id
            frames.append(df)
        log(f"  -> {count} resultados de {c.site}.")
        return count

    def indeed_glassdoor(frames: list[pd.DataFrame]) -> list[pd.DataFrame]:
        try:
            # 1) Indeed: todas las búsquedas (no suele bloquear)
            indeed = consultas.get("indeed", [])
            for i, c in enumerate(indeed):
                run(c, frames)
                if i < len(indeed) - 1:
                    pausa(delay_s)
            # 2) Glassdoor: las búsquedas más prioritarias; al primer fallo, se deja para otro día
            glassdoor = consultas.get("glassdoor", [])
            for i, c in enumerate(glassdoor):
                detector.blocked.discard("glassdoor")
                got = run(c, frames)
                if got < 0 or "glassdoor" in detector.blocked:
                    logger.warning("Glassdoor no responde bien hoy; salto el resto de sus búsquedas.")
                    break
                if i < len(glassdoor) - 1:
                    pausa(delay_s)
        except _Cancelado:
            pass
        return frames

    def linkedin(frames: list[pd.DataFrame]) -> list[pd.DataFrame]:
        lista = consultas.get("linkedin", [])
        if not lista:
            return frames
        n = len(lista)
        objetivo = min(li_cfg.max_busquedas, n)   # no repetir una consulta en la misma ejecución
        idx = _load_linkedin_index(state_path, n)
        done = 0
        retried = False
        log(f"LinkedIn: empiezo por la búsqueda {idx + 1}/{n} ('{lista[idx].query}').")
        try:
            while done < objetivo:
                c = lista[idx]
                detector.blocked.discard("linkedin")
                detector.errors.discard("linkedin")
                got = run(c, frames)
                blocked = "linkedin" in detector.blocked
                broken = not blocked and got <= 0 and (got < 0 or "linkedin" in detector.errors)
                if broken:   # sin red / error de LinkedIn (no 429): no avanzar, se repite en la próxima ejecución
                    logger.warning("LinkedIn falló ('%s') sin ser un bloqueo; la próxima ejecución la repite.",
                                   c.query)
                    break
                if got > 0 or not blocked:   # búsqueda hecha (aunque fuera parcial)
                    idx = (idx + 1) % n
                    done += 1
                if done >= objetivo:   # ya están todas: no esperar para nada (ni los 4 min de un 429 parcial)
                    break
                if blocked:
                    if retried:
                        logger.warning("LinkedIn sigue bloqueando. Paro; la próxima ejecución sigue con '%s'.",
                                       lista[idx].query)
                        break
                    retried = True
                    logger.warning("LinkedIn nos ha limitado (429). Espero %.0f min y lo reintento una vez...",
                                   li_cfg.espera_bloqueo_s / 60)
                    pausa(li_cfg.espera_bloqueo_s)
                    continue
                pausa(li_cfg.pausa_s)
        except _Cancelado:
            return frames   # interrumpida: no se guarda la rotación (como en producción)
        _save_linkedin_index(state_path, idx, lista)
        log(f"LinkedIn: {done} búsquedas hechas. La próxima ejecución empieza por '{lista[idx].query}'.")
        return frames

    def contenido(nombre: str, hilo: Callable[[list[pd.DataFrame]], list[pd.DataFrame]]
                  ) -> Callable[[], list[pd.DataFrame]]:
        """Un fallo inesperado en un hilo no tumba al otro; Ctrl+C (BaseException) sí se propaga."""
        def envuelto() -> list[pd.DataFrame]:
            frames: list[pd.DataFrame] = []   # fuera del hilo: lo ya descargado no se pierde si falla
            try:
                return hilo(frames)
            except Exception as exc:
                logger.error("%s falló (%s); sigo con lo que ya tenía y con el resto de fuentes.", nombre, exc)
                return frames
        return envuelto

    root = logging.getLogger()
    root.addHandler(detector)
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="jobspy")
    try:
        fut_a = pool.submit(contenido("Indeed/Glassdoor", indeed_glassdoor))
        fut_b = pool.submit(contenido("LinkedIn", linkedin))
        wait([fut_a, fut_b], return_when=FIRST_EXCEPTION)
        frames = fut_a.result() + fut_b.result()   # Indeed/Glassdoor primero: ganan al quitar duplicados
    except BaseException:
        stop.set()   # despierta al otro hilo si está en una pausa (p. ej. los 4 min de LinkedIn)
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    finally:
        root.removeHandler(detector)
    pool.shutdown(wait=True)

    res = ScrapeResult(pd.DataFrame(), set(detector.blocked), sum(detector.desc_429.values()))
    if res.desc_429:
        log(f"Avisos 429 al pedir descripciones (no son bloqueo): {res.desc_429}.")
    if not frames:
        return res
    combined = pd.concat(frames, ignore_index=True)   # los duplicados los quita merge_sources (respeta URL vacías)
    if "site" in combined.columns:
        log(f"Ofertas encontradas: {len(combined)} ("
            + ", ".join(f"{k}: {v}" for k, v in combined["site"].value_counts().items()) + ")")
    res.df = combined.reset_index(drop=True)
    return res
