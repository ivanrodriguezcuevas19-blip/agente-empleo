"""Orquestación de una ejecución: buscar, filtrar, evaluar con Gemini e informar (= `main` de agent.py)."""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .almacen import SeenJobsStore, clean_str, load_pending, save_pending
from .cartas import generate_cover_letters
from .consultas import build_consultas, ventana_dias
from .diccionarios import Diccionario, load_diccionario, norm_text
from .evaluador import (DEFAULT_MODEL, FALLBACK_MODEL, MAX_DESCRIPCION, DailyQuotaExhausted, build_prompt,
                        build_schema, categorias_efectivas, generate_structured, load_cv_gemini, zonas_efectivas)
from .filtros import (ReglasFiltro, fuera_de_pais, looks_senior, merge_sources, otra_ciudad, prefilter_reason,
                      reglas_para, title_rank)
from .fuentes.jobspy_src import scrape
from .informe import save_reports
from .perfil import Busqueda, Perfil, PerfilError, load_perfil
from .prioridad import (Pesos, categoria_principal, pesos_para, prioridad, red_flags_salario, salario_mensual,
                        salario_texto)

logger = logging.getLogger("jobagent")

MIN_MATCH_SCORE = 60              # encaje mínimo con el CV para entrar en el informe
PAUSA_GEMINI_S = 6.0              # mínimo entre el inicio de dos peticiones a Gemini (nivel gratuito: 15 RPM)
PAUSA_JOBSPY_S = 8.0              # entre búsquedas de Indeed/Glassdoor
MAX_CONSECUTIVE_FAILURES = 3      # si Gemini falla 3 ofertas seguidas, paro (caído o sin cuota)
MIN_DESCRIPCION = 300             # menos que esto = "sin descripción"
ESPERAS_SIN_DESCRIPCION = 2       # ejecuciones que se espera a que llegue la descripción
BACKGROUND_TIMEOUT_S = 15 * 60    # plazo común para todas las fuentes en segundo plano
GEMINI_TIMEOUT_MS = 120_000       # una petición colgada no bloquea la ejecución
_REMOTO = {"remoto", "remote"}
# R24: prácticas solo acepta prácticas (= `ev.is_internship` del original); empleo acepta también no_claro
_TIPOS_ACEPTADOS = {"practicas": {"practicas"}, "empleo": {"empleo", "no_claro"},
                    "ambos": {"practicas", "empleo", "no_claro"}}
_ETIQUETAS = {"ciudad": "Ciudad", "zona_metropolitana": "Zona metropolitana", "remoto_pais": "Remoto", "fuera": "Fuera"}


@dataclass
class Opciones:
    perfil_path: Path
    datos_dir: Path
    dry_run: bool = False
    max_evals: int = 60
    sweep: int | None = None
    forget_today: bool = False
    no_linkedin: bool = False
    no_glassdoor: bool = False
    no_indeed: bool = False
    no_stc: bool = False
    no_empresas: bool = False
    letters: int | None = None   # cartas a generar; None = cartas.max_por_ejecucion del perfil


@dataclass
class _Contexto:
    """Todo lo que depende de la búsqueda que encontró la oferta."""
    busqueda: Busqueda
    dic: Diccionario
    reglas: ReglasFiltro
    schema: Any
    pesos: Pesos
    zona_fuera: str | None


def cliente_gemini(api_key: str) -> Any:
    from google import genai
    from google.genai import types
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS))


def _zona_fuera(zonas: dict[str, str]) -> str | None:
    if "fuera" in zonas:
        return "fuera"
    return next((z for z in zonas if z.startswith("outside")), None)


def _contextos(perfil: Perfil) -> dict[str, _Contexto]:
    dics: dict[str, Diccionario] = {}
    out: dict[str, _Contexto] = {}
    for b in perfil.busquedas:
        dic = dics.setdefault(b.pais, load_diccionario(b.pais))
        zonas = zonas_efectivas(perfil, b)
        out[b.id] = _Contexto(b, dic, reglas_para(b, dic, perfil.filtros),
                              build_schema(categorias_efectivas(perfil, b), zonas), pesos_para(perfil, b),
                              _zona_fuera(zonas))
    return out


def _fuera_por_ubicacion(location: str, ctx: _Contexto) -> bool:
    """Corrige a Gemini solo si la ubicación nombra otra ciudad (es) u otro país (mx/us)."""
    b = ctx.busqueda
    if not location or ctx.zona_fuera is None:
        return False
    if b.pais != "es":
        return fuera_de_pais(location, ctx.dic)
    ciudades = [c for c in b.ciudades if norm_text(c) not in _REMOTO]
    return bool(ciudades) and all(otra_ciudad(location, c, ctx.dic) for c in ciudades)


def _etiquetas_zona(perfil: Perfil) -> dict[str, str]:
    return {z: z.replace("_", " ").capitalize() for z in perfil.zonas} if perfil.zonas else dict(_ETIQUETAS)


def _leer_last_run(path: Path) -> dt.date | None:
    try:
        return dt.date.fromisoformat(path.read_text(encoding="utf-8").strip()[:10])
    except (OSError, ValueError):
        return None


def _en_fondo(tareas: list[tuple[str, Callable[[], Any]]]) -> Callable[[], list[Any]]:
    """Lanza cada tarea en un hilo daemon y devuelve `recoger()`: espera a todas con un único plazo común.

    Daemon: una fuente colgada no impide que el proceso termine (con ThreadPoolExecutor, Python la esperaba al salir).
    Una tarea que falla o no termina a tiempo da None, con un aviso.
    """
    resultados: list[Any] = [None] * len(tareas)

    def correr(i: int, f: Callable[[], Any]) -> None:
        try:
            resultados[i] = f()
        except Exception as exc:
            logger.warning("%s: falló en segundo plano (%s); la salto hoy.", tareas[i][0], exc)

    hilos = [threading.Thread(target=correr, args=(i, f), name=f"fuente-{nombre}", daemon=True)
             for i, (nombre, f) in enumerate(tareas)]
    for h in hilos:
        h.start()
    limite = time.monotonic() + BACKGROUND_TIMEOUT_S

    def recoger() -> list[Any]:
        out = []
        for i, h in enumerate(hilos):
            h.join(max(0.0, limite - time.monotonic()))
            if h.is_alive():
                logger.warning("%s: tardó más de %d min; la salto hoy.", tareas[i][0], BACKGROUND_TIMEOUT_S // 60)
                out.append(None)
            else:
                out.append(resultados[i])
        return out
    return recoger


def fuentes_del_perfil(perfil: Perfil, ctxs: dict[str, "_Contexto"], datos_dir: Path,
                       opts: Opciones) -> list[Callable[[], pd.DataFrame]]:
    """Fuentes en segundo plano que activa el perfil (webs de empresas, STC)."""
    fuentes: list[Callable[[], pd.DataFrame]] = []
    if perfil.fuentes.empresas and perfil.empresas and not opts.no_empresas:
        from .fuentes import empresas
        busquedas = [(c.busqueda, empresas.relevancia_para(c.busqueda, c.reglas, c.dic, perfil.filtros_web))
                     for c in ctxs.values()]

        def webs_de_empresas() -> pd.DataFrame:
            return empresas.collect(perfil.empresas, busquedas, log=logger.info, today=dt.date.today())
        fuentes.append(webs_de_empresas)
    madrid = next((c for c in ctxs.values() if c.busqueda.pais == "es"
                   and any(norm_text(x) == "madrid" for x in c.busqueda.ciudades)), None)
    if perfil.fuentes.stc and madrid is not None and not opts.no_stc:   # perfil.py ya exige la búsqueda de Madrid
        from .fuentes import empresas, stc
        rel = empresas.relevancia_para(madrid.busqueda, madrid.reglas, madrid.dic, perfil.filtros_web)
        datos = Path(datos_dir) / "datos"

        def spanish_top_tech_companies() -> pd.DataFrame:
            store = SeenJobsStore(datos / "seen_jobs.db")

            def is_new(url: str, title: str, company: str) -> bool:   # = agent.py scrape_stc
                job_id = store.build_job_id(None, url, "web:stc", title, company)
                return not store.is_seen(job_id, url, title, company)
            return stc.collect(rel, datos / "stc_cache.json", is_new, madrid.busqueda.id, log=logger.info,
                               today=dt.date.today())
        fuentes.append(spanish_top_tech_companies)
    return fuentes


def _save_prefilter_audit(rows: list[dict[str, str]], run_date: str, results_dir: Path) -> None:
    """Lo descartado sin Gemini queda en un CSV para poder revisarlo (y recuperarlo si hiciera falta)."""
    if not rows:
        return
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"descartadas_sin_gemini_{run_date}.csv"
    df = pd.DataFrame(rows)
    if path.exists():
        try:
            df = pd.concat([pd.read_csv(path, dtype=str, keep_default_na=False), df]).drop_duplicates(subset=["url"])
        except Exception:
            pass
    df.to_csv(path, index=False, encoding="utf-8")


def _tries(row: dict[str, Any]) -> int:
    try:
        return int(float(clean_str(row.get("pending_tries"), "0")))
    except ValueError:
        return 0


def run(opts: Opciones, client_factory: Callable[[str], Any] | None = None,
        fuentes_extra: list[Callable[[], pd.DataFrame]] | None = None) -> int:
    try:
        perfil = load_perfil(opts.perfil_path)
    except PerfilError as exc:
        logger.error("%s", exc)
        return 1
    ctxs = _contextos(perfil)
    primera = ctxs[perfil.busquedas[0].id]
    datos = Path(opts.datos_dir) / "datos"
    results_dir = Path(opts.datos_dir) / "results"
    datos.mkdir(parents=True, exist_ok=True)
    pending_path = results_dir / "pendientes.csv"
    last_run_path = datos / ".last_run_date"

    api_key = cv_text = ""
    if not opts.dry_run:   # se comprueba antes de buscar: sin clave o sin CV no sirve de nada buscar
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            logger.error("Falta GEMINI_API_KEY en el archivo .env (carpeta %s).", opts.datos_dir)
            return 1
        try:
            cv_text = load_cv_gemini(Path(opts.perfil_path).parent, perfil)
        except (OSError, ValueError) as exc:
            logger.error("%s", exc)
            return 1

    today = dt.date.today()
    run_date = today.isoformat()
    last_run = _leer_last_run(last_run_path)
    dias = {b.id: opts.sweep or ventana_dias(b.antiguedad_dias, last_run, today) for b in perfil.busquedas}
    consultas, avisos = build_consultas(perfil, {c.busqueda.pais: c.dic for c in ctxs.values()}, dias,
                                        sweep=bool(opts.sweep))
    for site, off in (("linkedin", opts.no_linkedin), ("glassdoor", opts.no_glassdoor), ("indeed", opts.no_indeed)):
        if off:
            consultas.pop(site, None)
    for aviso in avisos:
        logger.warning(aviso)
    if opts.sweep:
        logger.info("BARRIDO EXTRA: ofertas de los últimos %d días.", opts.sweep)

    if opts.forget_today and not opts.dry_run:   # antes de STC, que solo devuelve las ofertas no vistas
        # Medianoche local en UTC con zona: comparable con evaluated_at (UTC); "hoy" es el día del usuario.
        n = SeenJobsStore(datos / "seen_jobs.db").forget_since(
            dt.datetime.combine(dt.date.today(), dt.time()).astimezone(dt.timezone.utc).isoformat())
        logger.info("Olvidadas %d ofertas evaluadas hoy; se volverán a evaluar.", n)

    # Las fuentes extra no dependen de JobSpy: se descargan en segundo plano mientras JobSpy espera.
    if fuentes_extra is None:
        fuentes_extra = fuentes_del_perfil(perfil, ctxs, Path(opts.datos_dir), opts)
    recoger = _en_fondo([(getattr(f, "__name__", "fuente extra"), f) for f in fuentes_extra])
    res = scrape(consultas, perfil.linkedin, datos / "linkedin_state.json", delay_s=PAUSA_JOBSPY_S)
    extras = [df if isinstance(df, pd.DataFrame) else pd.DataFrame() for df in recoger()]
    pending = pd.DataFrame() if opts.dry_run else load_pending(pending_path)
    n_pending_in = len(pending)
    rank = lambda title, bid: title_rank(title, ctxs.get(bid, primera).reglas)
    scraped = merge_sources(pending, res.df, *extras, rank=rank)   # pendientes primero: ganan al quitar duplicados

    if opts.dry_run:
        results_dir.mkdir(parents=True, exist_ok=True)
        raw_path = results_dir / f"bruto_{run_date}.csv"
        scraped.to_csv(raw_path, index=False, encoding="utf-8")
        logger.info("Dry run: %d ofertas guardadas en %s", len(scraped), raw_path)
        return 0

    client = (client_factory or cliente_gemini)(api_key)
    model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    store = SeenJobsStore(datos / "seen_jobs.db")
    stats = {"scraped": len(scraped), "seen": 0, "senior": 0, "evaluated": 0, "full_time": 0, "outside": 0,
             "tipo_no_buscado": 0, "prefiltered": 0, "failed": 0, "pending_in": n_pending_in, "pending_out": 0,
             "sweep": opts.sweep or 0, "sin_descripcion": 0, "desc_429": res.desc_429}
    rows = [r.to_dict() for _, r in scraped.iterrows()]
    failed_ids: set[str] = set()
    no_desc_ids: set[str] = set()
    prefiltered: list[dict[str, str]] = []
    consecutive_failures = 0
    quota_exhausted = False
    interrumpido = False
    matches: list[dict[str, Any]] = []

    try:
        for row in rows:
            site = clean_str(row.get("site"), "unknown")
            title = clean_str(row.get("title"), "Sin título")
            company = clean_str(row.get("company"), "Empresa desconocida")
            url = clean_str(row.get("job_url"))
            job_id = store.build_job_id(row.get("id"), url, site, title, company)
            ctx = ctxs.get(clean_str(row.get("busqueda_id")), primera)
            b = ctx.busqueda

            if store.is_seen(job_id, url, title, company):
                stats["seen"] += 1
                continue
            if looks_senior(title, ctx.reglas):
                stats["senior"] += 1
                store.mark_seen(job_id, url, site, title, company, False, 0, 0.0)
                continue
            reason = prefilter_reason(title, clean_str(row.get("description")), ctx.reglas)
            if reason:
                stats["prefiltered"] += 1
                store.mark_seen(job_id, url, site, title, company, False, 0, 0.0)
                prefiltered.append({"title": title, "company": company, "site": site, "url": url, "motivo": reason})
                logger.info("Sin Gemini: %s @ %s -> %s", title, company, reason)
                continue
            if stats["evaluated"] >= opts.max_evals:
                logger.info("Alcanzado --max-evals=%d; el resto se evaluará en la próxima ejecución.", opts.max_evals)
                break

            description = re.sub(r"\s+", " ", clean_str(row.get("description")))
            sin_desc = len(description) < MIN_DESCRIPCION
            if sin_desc and _tries(row) < ESPERAS_SIN_DESCRIPCION:
                stats["sin_descripcion"] += 1
                no_desc_ids.add(job_id)   # no se marca vista: se reintenta en la próxima ejecución
                logger.info("Sin descripción (espero a la próxima ejecución): [%s] %s @ %s", site, title, company)
                continue
            if sin_desc:
                description = f"(Sin descripción en {site}. Puesto: {title} en {company}.)"
            job = {
                "title": title, "company": company, "site": site,
                "location": clean_str(row.get("location")),
                "industry": clean_str(row.get("company_industry"), "unknown"),
                "job_type": clean_str(row.get("job_type")),
                "description": description[:MAX_DESCRIPCION],
            }

            logger.info("Evaluando: [%s] %s @ %s", site, title, company)
            t0 = time.monotonic()
            try:
                prompt = build_prompt(perfil, b, cv_text, job, ctx.dic)
                ev = generate_structured(client, prompt, ctx.schema, model, FALLBACK_MODEL)
            except DailyQuotaExhausted:
                logger.warning("Cuota diaria de Gemini agotada. Paro; el resto se evaluará mañana.")
                quota_exhausted = True
                break
            except Exception as exc:
                stats["failed"] += 1
                failed_ids.add(job_id)
                consecutive_failures += 1
                logger.error("No se pudo evaluar '%s': %s", title, exc)
                if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    logger.error("Gemini ha fallado %d ofertas seguidas. Paro esta ejecución.", consecutive_failures)
                    break
                continue
            consecutive_failures = 0
            stats["evaluated"] += 1

            loc_text = job["location"]
            if _fuera_por_ubicacion(loc_text, ctx):
                ev.ubicacion = ctx.zona_fuera
            mensual = salario_mensual(ev, row, ctx.dic.moneda)
            priority = prioridad(ev, mensual, b, ctx.pesos)
            store.mark_seen(job_id, url, site, title, company, ev.tipo == "practicas", ev.match_score, priority)
            logger.info("  -> tipo=%s | encaje=%d | prioridad=%.1f | %s | %s",
                        ev.tipo, ev.match_score, priority, ev.categoria, ev.ubicacion)

            descartes = []
            if b.horas_max_semana is not None and ev.horas_semana is not None and ev.horas_semana > b.horas_max_semana:
                descartes.append(("full_time", f"jornada de {ev.horas_semana} h/semana (máx. {b.horas_max_semana})"))
            if b.excluir_fuera and ctx.zona_fuera is not None and ev.ubicacion == ctx.zona_fuera:
                descartes.append(("outside", f"fuera de zona ({loc_text or 'sin ubicación'})"))
            if ev.tipo not in _TIPOS_ACEPTADOS[b.tipo]:
                descartes.append(("tipo_no_buscado", f"es {ev.tipo} y buscas {b.tipo}"))
            for clave, motivo in descartes:
                stats[clave] += 1
                logger.info("  -> descartada: %s.", motivo)
            if ev.match_score >= MIN_MATCH_SCORE and not descartes:
                matches.append({
                    "priority": priority, "match_score": ev.match_score, "title": title, "company": company,
                    "categoria": ev.categoria, "ubicacion": ev.ubicacion, "location": loc_text,
                    "salario": salario_texto(ev, row), "salario_mensual": mensual, "tipo": ev.tipo,
                    "horas_semana": ev.horas_semana, "idioma": ev.idioma, "requisito_legal": ev.requisito_legal,
                    "why_it_fits": ev.why_it_fits, "missing_skills": ev.missing_skills,
                    "red_flags": list(ev.red_flags) + red_flags_salario(mensual, b), "site": site,
                    "date_posted": clean_str(row.get("date_posted")), "job_url": url,
                    "search_query": clean_str(row.get("search_query")), "busqueda_id": b.id,
                    "sin_descripcion": sin_desc, "principal": categoria_principal(ev, ctx.pesos),
                    "description": job["description"], "idioma_oferta": ev.idioma_oferta,
                })
            time.sleep(max(0.0, PAUSA_GEMINI_S - (time.monotonic() - t0)))

    except KeyboardInterrupt:
        logger.warning("Interrumpido (Ctrl+C). Guardo lo evaluado hasta ahora (sin cartas)...")
        interrumpido = True

    n_cartas = perfil.cartas.max_por_ejecucion if opts.letters is None else opts.letters
    if (perfil.cartas.activar and n_cartas > 0 and matches and not interrumpido and not quota_exhausted
            and consecutive_failures < MAX_CONSECUTIVE_FAILURES):   # Gemini caído: no insistir con cartas
        try:
            generate_cover_letters(client, cv_text, matches, perfil=perfil, perfil_dir=Path(opts.perfil_path).parent,
                                   results_dir=results_dir, model=model, fallback_model=FALLBACK_MODEL,
                                   top_n=n_cartas, pausa_s=PAUSA_GEMINI_S)
        except KeyboardInterrupt:
            logger.warning("Interrumpido mientras generaba cartas. Guardo el informe...")
        except Exception as exc:   # las cartas son un extra: nunca impiden guardar el informe ni la cola
            logger.error("Fallo al generar las cartas (%s); sigo sin ellas.", exc)

    try:
        _save_prefilter_audit(prefiltered, run_date, results_dir)
    except Exception as exc:
        logger.warning("No pude guardar la auditoría del filtro previo: %s", exc)
    cola_guardada = False
    try:
        stats["pending_out"] = save_pending(rows, store, failed_ids, pending_path, no_desc_ids)
        if stats["pending_out"]:
            logger.info("Quedan %d ofertas en cola (%s); se evaluarán en la próxima ejecución.",
                        stats["pending_out"], pending_path.name)
        cola_guardada = True
    except Exception as exc:
        logger.error("No pude guardar la cola de pendientes: %s", exc)

    csv_path, digest_path = save_reports(matches, stats, run_date, results_dir, perfil, _etiquetas_zona(perfil))
    logger.info("Listo: %s | %s", csv_path, digest_path)
    if stats["failed"] and not stats["evaluated"] and not quota_exhausted:
        logger.error("No se pudo evaluar ninguna oferta (Gemini caído o modelo no disponible).")
        return 2   # el modo automático lo reintentará más tarde
    if not cola_guardada:   # sin cola, el día no cuenta: la próxima ejecución vuelve a buscar con ventana amplia
        logger.error("No doy el día por hecho: falta guardar la cola de pendientes.")
        return 2
    last_run_path.write_text(run_date, encoding="utf-8")
    return 0
