"""CSV del día y digest en Markdown."""
from __future__ import annotations

import datetime as dt
import logging
import re
from pathlib import Path
from typing import Any

import pandas as pd

logger = logging.getLogger("jobagent")

CSV_COLUMNS = [
    "priority", "match_score", "title", "company", "categoria", "ubicacion", "location",
    "salario", "salario_mensual", "tipo", "horas_semana", "idioma", "requisito_legal",
    "why_it_fits", "missing_skills", "red_flags", "site", "date_posted", "job_url",
    "search_query", "busqueda_id", "sin_descripcion", "cover_letter",
]
_LISTAS = ("missing_skills", "red_flags", "requisito_legal")


def _l(s: Any) -> str:
    """Una sola línea: los saltos de línea se sustituyen por un espacio."""
    return re.sub(r"\r\n|\r|\n", " ", str(s))


def _esc(s: Any) -> str:
    return _l(s).replace("|", "\\|")


def _unir(x: Any) -> str:
    if isinstance(x, list):
        return ", ".join(str(i) for i in x)
    return "" if x is None or (isinstance(x, float) and pd.isna(x)) else str(x)


def save_reports(matches: list[dict[str, Any]], stats: dict[str, int], run_date: str,
                 results_dir: Path, perfil: Any, etiquetas_zona: dict[str, str]) -> tuple[Path, Path]:
    results_dir = Path(results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    csv_path = results_dir / f"ofertas_{run_date}.csv"
    digest_path = results_dir / "latest_digest.md"

    new_df = pd.DataFrame(matches, columns=CSV_COLUMNS)
    for col in _LISTAS:
        new_df[col] = new_df[col].apply(_unir)
    if csv_path.exists():  # varias ejecuciones el mismo día se acumulan
        new_df = pd.concat([pd.read_csv(csv_path), new_df], ignore_index=True)
    new_df = (new_df.drop_duplicates(subset=["job_url", "title", "company"], keep="last")
                    .sort_values("priority", ascending=False).reset_index(drop=True))
    new_df.to_csv(csv_path, index=False, encoding="utf-8")

    ranked = sorted(matches, key=lambda m: (bool(m.get("principal")), m["priority"]), reverse=True)
    n_princ = sum(bool(m.get("principal")) for m in ranked)
    g = lambda k: stats.get(k, 0) or 0
    zona = lambda m: etiquetas_zona.get(m["ubicacion"], m["ubicacion"])

    extras = []
    if g("careers"):
        extras.append(f"webs de empresas {g('careers')}")
    if g("stc"):
        extras.append(f"Spanish Top Tech Companies {g('stc')} (CC BY-SA 4.0)")
    if g("pending_in"):
        extras.append(f"pendientes de otros días {g('pending_in')}")
    if g("pending_out"):
        extras.append(f"quedan en cola {g('pending_out')}")
    if g("sweep"):
        extras.append(f"**barrido de {g('sweep')} días**")

    lines = [
        f"# Ofertas para {perfil.nombre} — {dt.datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"- Ofertas encontradas: {g('scraped')} | ya vistas: {g('seen')} | "
        f"descartadas por senior: {g('senior')} | evaluadas: {g('evaluated')} | "
        f"descartadas por jornada completa: {g('full_time')} | fuera de zona: {g('outside')} | "
        f"tipo no buscado: {g('tipo_no_buscado')} | "
        f"descartadas sin gastar Gemini: {g('prefiltered')} | fallos de Gemini: {g('failed')}",
    ]
    if extras:
        lines.append("- Fuentes extra: " + " · ".join(extras))
    if g("sin_descripcion") or g("desc_429"):
        lines.append(f"- sin descripción: {g('sin_descripcion')} (LinkedIn 429: {g('desc_429')})")
    lines += [
        f"- Ofertas que pasan el filtro: {len(ranked)} (categoría principal: {n_princ})",
        "- La tabla muestra primero las de la categoría principal; después, el resto.",
        f"- CSV del día: `{csv_path.name}`",
        "",
    ]
    if not ranked:
        lines += ["Hoy no hay ofertas nuevas que pasen el filtro.", ""]
    else:
        lines += ["| Prioridad | Encaje | Puesto | Empresa | Categoría | Jornada | Zona | Sueldo | Link |",
                  "|:-:|:-:|---|---|---|:-:|---|:-:|:-:|"]
        for m in ranked:
            jornada = f"{m['horas_semana']} h" if m.get("horas_semana") else "¿?"
            lines.append(
                f"| **{m['priority']}** | {m['match_score']} | {_esc(m['title'])} | {_esc(m['company'])} | "
                f"{_esc(m['categoria'])} | {jornada} | {_esc(zona(m))} | {_esc(m['salario'])} | "
                f"[ver]({_l(m['job_url'])}) |")
        lines += ["", "## Detalle", ""]
        for i, m in enumerate(ranked, 1):
            horas = f"{m['horas_semana']} h/semana" if m.get("horas_semana") else "no indicada (pregúntala)"
            lines += [
                f"### {i}. {_l(m['title'])} — {_l(m['company'])} (prioridad {m['priority']})",
                f"- Categoría: {_l(m['categoria'])} · Tipo: {_l(m['tipo'])} · Zona: {_l(zona(m))} ({_l(m['location'])})",
                f"- Sueldo: {_l(m['salario'])} · Jornada: {horas}"
                f" · Requisito legal: {_l(', '.join(m['requisito_legal'])) or 'ninguno mencionado'}"
                f" · Idioma: {_l(m['idioma'])}",
                f"- Por qué encaja: {_l(m['why_it_fits'])}",
                f"- Te falta: {_l(', '.join(m['missing_skills'])) or 'nada destacado'}",
                f"- Alertas: {_l(', '.join(m['red_flags'])) or 'ninguna'}",
                f"- Búsqueda: {_l(m['busqueda_id'])}",
                f"- Link: {_l(m['job_url'])}",
            ]
            if m.get("sin_descripcion"):
                lines.append("- ⚠️ evaluada sin descripción")
            lines += [
                f"- Carta de motivación (borrador): `{_l(m['cover_letter'])}`" if m.get("cover_letter")
                else "- Carta: no generada",
                "",
            ]
    digest_path.write_text("\n".join(lines), encoding="utf-8")
    logger.info("Informes escritos: %s, %s", csv_path, digest_path)
    return csv_path, digest_path
