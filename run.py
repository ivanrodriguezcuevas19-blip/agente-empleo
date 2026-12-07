"""Agente de búsqueda de empleo y prácticas configurable con perfil.yaml.

Uso:
  .venv/bin/python run.py                      # ejecución normal con perfil.yaml
  .venv/bin/python run.py --dry-run            # solo busca y guarda el CSV bruto (no usa Gemini)
  .venv/bin/python run.py --max-evals 15       # limita cuántas ofertas nuevas evalúa (ahorra cuota)
  .venv/bin/python run.py --sweep              # barrido extra: ofertas de los últimos 30 días (una vez, a mano)
  .venv/bin/python run.py --sweep 14           # barrido de los últimos 14 días
  .venv/bin/python run.py --check              # comprueba la instalación y el perfil (sin LinkedIn)
  .venv/bin/python run.py --check --con-linkedin
  .venv/bin/python run.py --programar          # se ejecuta solo una vez al día (launchd de macOS)
  .venv/bin/python run.py --desprogramar       # quita esa programación
  .venv/bin/python run.py --auto               # lo que lanza la programación: como mucho una vez al día, desde las 9:00
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

try:
    from jobagent import pipeline, programar
    _FALTA = ""
except ImportError as exc:   # Python sin el .venv: hay que poder explicarlo sin un traceback
    pipeline = programar = None
    _FALTA = exc.name or str(exc)

BASE_DIR = Path(__file__).resolve().parent
SWEEP_DAYS = 30
_ahora = datetime.now   # los tests lo sustituyen


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Busca ofertas de empleo o prácticas según tu perfil.yaml.")
    p.add_argument("--perfil", type=Path, default=Path("perfil.yaml"),
                   help="Ruta del perfil (por defecto perfil.yaml; si es relativa y no existe, "
                        "se busca dentro de la carpeta --datos).")
    p.add_argument("--datos", type=Path, default=BASE_DIR,
                   help="Carpeta con .env, datos/ y results/ (por defecto, la carpeta de run.py).")
    p.add_argument("--dry-run", action="store_true", help="Solo busca y guarda el CSV bruto, sin Gemini.")
    p.add_argument("--max-evals", type=int, default=60, help="Máximo de ofertas nuevas a evaluar.")
    p.add_argument("--sweep", type=int, nargs="?", const=SWEEP_DAYS, default=None, metavar="DÍAS",
                   help=f"Barrido extra: busca ofertas de los últimos DÍAS (por defecto {SWEEP_DAYS}).")
    p.add_argument("--forget-today", action="store_true",
                   help="Vuelve a evaluar las ofertas que ya se evaluaron hoy.")
    p.add_argument("--no-linkedin", action="store_true", help="No busca en LinkedIn.")
    p.add_argument("--no-glassdoor", action="store_true", help="No busca en Glassdoor.")
    p.add_argument("--no-indeed", action="store_true", help="No busca en Indeed.")
    p.add_argument("--no-stc", action="store_true", help="No busca en Spanish Top Tech Companies.")
    p.add_argument("--no-empresas", action="store_true", help="No busca en las webs de empresas del perfil.")
    p.add_argument("--letters", type=int, default=None, metavar="N",
                   help="Cartas de motivación a generar (por defecto, cartas.max_por_ejecucion del perfil; 0 = ninguna).")
    modo = p.add_mutually_exclusive_group()
    modo.add_argument("--check", action="store_true", help="Comprueba la instalación y el perfil, y sale.")
    modo.add_argument("--auto", action="store_true",
                      help="Modo programado: ejecuta como mucho una vez al día, desde las 9:00 y con internet.")
    modo.add_argument("--programar", action="store_true", help="Programa la ejecución diaria en este equipo.")
    modo.add_argument("--desprogramar", action="store_true", help="Quita la ejecución diaria programada.")
    p.add_argument("--con-linkedin", action="store_true", help="Con --check, prueba también LinkedIn.")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):   # stderr también: ahí escribe logging
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass
    parser = _parser()
    args = parser.parse_args(argv)
    if args.sweep is not None and not 1 <= args.sweep <= 60:
        parser.error("--sweep admite entre 1 y 60 días")
    if args.auto and args.dry_run:   # gastaría los intentos del día sin marcarlo como hecho
        parser.error("--auto no admite --dry-run")

    if pipeline is None:
        print(f"❌ Falta la dependencia {_FALTA}: no estás usando el Python del entorno virtual. Ejecuta "
              r".venv/bin/python run.py o vuelve a ejecutar python3 setup.py.")
        return 1
    if args.programar:   # siempre la carpeta de run.py: ahí están .venv y run.py que lanzará el sistema
        return programar.programar(BASE_DIR)
    if args.desprogramar:
        return programar.desprogramar(BASE_DIR)
    datos = args.datos.resolve()
    try:
        from dotenv import load_dotenv
        load_dotenv(datos / ".env")   # solo carga las variables; nunca se imprime su contenido
    except ImportError:
        pass

    perfil = args.perfil
    if not perfil.is_absolute() and not perfil.exists() and (datos / perfil).exists():
        perfil = datos / perfil   # p. ej. launchd o un cron arrancan en otra carpeta
    if args.check:
        from jobagent import check
        res = check.comprobar(perfil, datos, args.con_linkedin)
        for ok, msg in res:
            print(("✅ " if ok else "❌ ") + msg)
        return 0 if all(ok for ok, _ in res) else 1

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    opts = pipeline.Opciones(
        perfil_path=perfil, datos_dir=datos, dry_run=args.dry_run, max_evals=args.max_evals, sweep=args.sweep,
        forget_today=args.forget_today, no_linkedin=args.no_linkedin, no_glassdoor=args.no_glassdoor,
        no_indeed=args.no_indeed, no_stc=args.no_stc, no_empresas=args.no_empresas, letters=args.letters)

    def ejecutar() -> int:
        codigo = pipeline.run(opts)
        # D3: solo tras una ejecución correcta, y en --auto nunca por la noche
        if codigo == 0 and not args.dry_run and not (args.auto and _ahora().hour >= programar.HORA_NOCHE):
            programar.abrir_digest(datos / "results" / "latest_digest.md")
        return codigo

    if args.auto:
        return programar.auto(datos / "datos", ejecutar, ahora=_ahora)
    return ejecutar()


if __name__ == "__main__":
    sys.exit(main())
