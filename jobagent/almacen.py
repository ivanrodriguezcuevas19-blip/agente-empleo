"""Almacén: ofertas ya vistas (SQLite), normalización de URLs y cola de pendientes (CSV).

Traslado del agente original; las funciones reciben las rutas como parámetros.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd

logger = logging.getLogger("jobagent")

PENDING_MAX_TRIES = 3             # si Gemini falla 3 veces con la misma oferta, se descarta
PENDING_MAX_AGE_DAYS = 30
PENDING_MAX_ROWS = 400

# Parámetros que identifican la oferta: Indeed ?jk=, LinkedIn currentJobId, Glassdoor ?jl=, Greenhouse ?gh_jid=
_KEEP_URL_PARAMS = ("jk", "vjk", "currentJobId", "jl", "gh_jid")


def clean_str(val: Any, default: str = "") -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return default
    text = str(val).strip()
    return default if text.lower() in {"nan", "none", "null", "nat"} else text


def normalize_url(url: str) -> str:
    """Quita parámetros de seguimiento pero conserva los que identifican la oferta."""
    from urllib.parse import parse_qs, urlsplit
    url = (url or "").strip()
    if not url or url.lower() == "nan":
        return ""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    keep = [f"{k}={query[k][0]}" for k in _KEEP_URL_PARAMS if k in query]
    base = f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/")
    return base + ("?" + "&".join(keep) if keep else "")


class SeenJobsStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS seen_jobs (
                    job_id TEXT PRIMARY KEY, job_url TEXT, site TEXT, title TEXT, company TEXT,
                    is_internship INTEGER, match_score INTEGER, priority REAL, evaluated_at TEXT)"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_url ON seen_jobs(job_url)")

    @staticmethod
    def build_job_id(raw_id: Any, url: str, site: str, title: str, company: str) -> str:
        raw = str(raw_id or "").strip()
        if raw and raw.lower() != "nan":
            return f"{site}:{raw}"
        key = normalize_url(url) or f"{site}|{company.lower()}|{title.lower()}"
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]

    def is_seen(self, job_id: str, url: str, title: str = "", company: str = "") -> bool:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_jobs WHERE job_id = ? OR (job_url != '' AND job_url = ?) "
                "OR (? != '' AND lower(trim(title)) = ? AND lower(trim(company)) = ?) LIMIT 1",
                (job_id, normalize_url(url), title, title.strip().lower(), company.strip().lower()),
            ).fetchone()
        return row is not None

    def forget_since(self, iso_date: str) -> int:
        """Borra de la lista de vistas las ofertas evaluadas desde esa fecha (para reevaluarlas)."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute("DELETE FROM seen_jobs WHERE evaluated_at >= ?", (iso_date,))
            return cur.rowcount

    def mark_seen(self, job_id: str, url: str, site: str, title: str, company: str,
                  is_internship: bool, match_score: int, priority: float) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO seen_jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, normalize_url(url), site, title, company, int(is_internship),
                 int(match_score), float(priority), dt.datetime.now(dt.timezone.utc).isoformat()),
            )


PENDING_COLUMNS = ["id", "site", "title", "company", "job_url", "location", "description", "date_posted",
                   "job_type", "company_industry", "search_query", "min_amount", "max_amount", "currency",
                   "interval", "pending_tries", "queued_at", "pending_reason", "busqueda_id"]


def load_pending(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
    except Exception as exc:  # archivo corrupto: se ignora (las ofertas recientes se vuelven a buscar)
        logger.warning("No pude leer %s (%s); lo ignoro.", path.name, exc)
        return pd.DataFrame()
    if df.empty or "job_url" not in df.columns:
        return pd.DataFrame()
    for col in PENDING_COLUMNS:   # CSV de versiones anteriores: columnas nuevas vacías
        if col not in df.columns:
            df[col] = ""
    for col in ("min_amount", "max_amount"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    logger.info("Pendientes de otros días: %d ofertas por evaluar.", len(df))
    return df


def save_pending(rows: list[dict[str, Any]], store: SeenJobsStore, failed_ids: set[str], path: Path,
                 no_desc_ids: set[str] | frozenset[str] = frozenset()) -> int:
    """Guarda las ofertas que no se llegaron a evaluar. Devuelve cuántas quedan en cola."""
    today = dt.date.today()
    keep: list[dict[str, Any]] = []
    for row in rows:
        site = clean_str(row.get("site"), "unknown")
        title = clean_str(row.get("title"), "Sin título")
        company = clean_str(row.get("company"), "Empresa desconocida")
        url = clean_str(row.get("job_url"))
        job_id = store.build_job_id(row.get("id"), url, site, title, company)
        if store.is_seen(job_id, url, title, company):
            continue
        try:
            tries = int(float(clean_str(row.get("pending_tries"), "0")))
        except ValueError:
            tries = 0
        reason = clean_str(row.get("pending_reason"))
        if job_id in no_desc_ids:
            tries += 1
            reason = "sin_descripcion"
        elif job_id in failed_ids:
            tries += 1
            reason = "fallo_gemini"
        if tries >= PENDING_MAX_TRIES:
            logger.warning("Descarto de la cola tras %d fallos: %s @ %s", tries, title, company)
            continue
        queued = clean_str(row.get("queued_at"), today.isoformat())
        try:
            if (today - dt.date.fromisoformat(queued[:10])).days > PENDING_MAX_AGE_DAYS:
                continue
        except ValueError:
            queued = today.isoformat()
        keep.append({**{c: row.get(c) for c in PENDING_COLUMNS}, "pending_tries": tries, "queued_at": queued,
                     "pending_reason": reason})
    keep = keep[:PENDING_MAX_ROWS]   # ya vienen ordenadas por relevancia
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    pd.DataFrame(keep, columns=PENDING_COLUMNS).to_csv(tmp, index=False, encoding="utf-8")
    tmp.replace(path)   # escritura atómica
    return len(keep)
