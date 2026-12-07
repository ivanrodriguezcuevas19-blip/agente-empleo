"""Ejecución automática una vez al día (lo que hacía auto_run.sh) y programación en Mac (launchd)."""
from __future__ import annotations

import fcntl
import getpass
import json
import logging
import platform
import plistlib
import re
import socket
import subprocess
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from .pipeline import _leer_last_run

logger = logging.getLogger(__name__)

HORA_INICIO = 9      # la cuota de Gemini se reinicia a las 0:00 del Pacífico: antes de las 9:00 en ES, MX y USA
HORA_NOCHE = 22     # D3: en --auto, desde esta hora no se abre el digest
MAX_INTENTOS = 3
LAST_RUN, INTENTOS, LOCK = ".last_run_date", ".intentos_hoy", ".ejecutando"


def _intentos(datos: Path, hoy: date) -> int:
    try:
        fecha, n = (datos / INTENTOS).read_text(encoding="utf-8").split()
        return int(n) if fecha == hoy.isoformat() else 0
    except (OSError, ValueError):
        return 0


def motivo_para_no_ejecutar(ahora: datetime, datos: Path) -> str | None:
    """None si toca ejecutar; si no, el motivo. `datos` es la carpeta <datos>/datos."""
    if _leer_last_run(datos / LAST_RUN) == ahora.date():
        return "ya se ejecutó hoy"
    if ahora.hour < HORA_INICIO:
        return f"antes de las {HORA_INICIO}:00"
    if _intentos(datos, ahora.date()) >= MAX_INTENTOS:
        return f"{MAX_INTENTOS} intentos fallidos hoy"
    return None


def hay_internet(timeout: float = 10) -> bool:
    # Solo TCP: sin TLS, así no depende de los certificados del Python instalado (python.org en Mac).
    try:
        socket.create_connection(("www.google.com", 443), timeout=timeout).close()
        return True
    except OSError:
        return False


def notificar(texto: str) -> None:
    """Notificación nativa en Mac; en otros sistemas no hace nada. Nunca lanza."""
    if platform.system() != "Darwin":
        return
    script = f"display notification {json.dumps(texto, ensure_ascii=False)} with title \"Job agent\""
    try:
        subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def auto(datos: Path, ejecutar: Callable[[], int], ahora: Callable[[], datetime] = datetime.now,
         internet: Callable[[], bool] = hay_internet, avisar: Callable[[str], None] = notificar) -> int:
    """Ejecuta como mucho una vez al día. Devuelve 0 si no tocaba; si no, el código de `ejecutar()`."""
    datos.mkdir(parents=True, exist_ok=True)
    # flock: el kernel lo suelta si el proceso muere (SIGTERM al apagar), sin locks caducados que esperar
    with open(datos / LOCK, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info("Modo automático: no ejecuto (ya hay una ejecución en marcha).")
            return 0
        momento = ahora()
        motivo = motivo_para_no_ejecutar(momento, datos)   # con el lock: otra ejecución pudo terminar justo antes
        if motivo is None and not internet():
            motivo = "sin conexión a internet"
        if motivo:
            logger.info("Modo automático: no ejecuto (%s).", motivo)
            return 0
        hoy = momento.date()
        n = _intentos(datos, hoy) + 1
        (datos / INTENTOS).write_text(f"{hoy.isoformat()} {n}", encoding="utf-8")
        codigo = 1
        try:
            avisar("Buscando ofertas…")
            codigo = ejecutar()
        finally:
            avisar("Listo: resumen en results/latest_digest.md" if codigo == 0
                   else f"Falló (intento {n} de {MAX_INTENTOS}). Mira results/launchd.log")
    return codigo


def abrir_digest(path: Path) -> None:
    """Abre el resumen con la aplicación por defecto de macOS. Nunca lanza."""
    if not path.exists():
        return
    try:
        subprocess.run(["open", str(path)], capture_output=True, timeout=10, check=True)
    except Exception as exc:   # abrir el resumen es un extra: nunca cambia el resultado
        logger.warning("No pude abrir el resumen (%s): ábrelo a mano en %s", exc, path)


# ---------------- programación en el sistema (solo Mac) ----------------
SOLO_MAC = "La programación automática solo está disponible en Mac."


def etiqueta_mac(usuario: str) -> str:
    limpio = re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", usuario).lower())
    return f"com.{limpio or 'usuario'}.jobagentshare"


def plist_mac(base: Path, usuario: str) -> bytes:
    log = str(base / "results" / "launchd.log")
    return plistlib.dumps({
        "Label": etiqueta_mac(usuario),
        "ProgramArguments": [str(base / ".venv" / "bin" / "python"), str(base / "run.py"), "--auto"],
        "WorkingDirectory": str(base),
        "RunAtLoad": True,   # al iniciar sesión
        "StartCalendarInterval": [{"Minute": m} for m in (0, 15, 30, 45)],   # si estaba dormido, al despertar
        "EnvironmentVariables": {"LANG": "es_ES.UTF-8", "PYTHONIOENCODING": "utf-8"},
        "StandardOutPath": log,
        "StandardErrorPath": log,
    })


def _ejecutar(run: Callable, cmd: list[str], ok: str = "") -> int:
    try:
        r = run(cmd, capture_output=True, text=True)
    except OSError as exc:
        print(f"❌ No pude ejecutar {cmd[0]}: {exc}")
        return 1
    if r.returncode:
        print(f"❌ {cmd[0]} falló: {(r.stderr or r.stdout or '').strip()}")
        return 1
    if ok:
        print(f"✅ {ok}")
    return 0


def _plist_path(home: Path | None, usuario: str | None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{etiqueta_mac(usuario or getpass.getuser())}.plist"


def _cargado(run: Callable, usuario: str | None) -> bool:
    # launchctl load/unload devuelven 0 aunque fallen (macOS 26): se pregunta a launchd directamente
    r = run(["launchctl", "list", etiqueta_mac(usuario or getpass.getuser())], capture_output=True, text=True)
    return r.returncode == 0


def programar(base: Path, sistema: str | None = None, confirmar: Callable[[str], str] = input,
              run: Callable = subprocess.run, home: Path | None = None, usuario: str | None = None) -> int:
    if (sistema or platform.system()) != "Darwin":
        print(SOLO_MAC)
        return 1
    if not (base / ".venv" / "bin" / "python").exists():
        print(f"❌ Falta el entorno virtual en {base / '.venv'}: ejecuta antes python3 setup.py.")
        return 1
    try:
        resp = confirmar("Voy a crear un LaunchAgent de macOS: cada 15 min comprueba si toca y busca ofertas una vez "
                         f"al día (desde las {HORA_INICIO}:00). ¿Sigo? [s/N] ")
    except EOFError:   # sin terminal (stdin cerrado): no se programa nada
        resp = ""
    if resp.strip().lower() not in ("s", "si", "sí", "y", "yes"):
        print("No he programado nada.")
        return 0
    (base / "results").mkdir(parents=True, exist_ok=True)   # launchd no crea la carpeta del log
    plist = _plist_path(home, usuario)
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(plist_mac(base, usuario or getpass.getuser()))
    run(["launchctl", "unload", str(plist)], capture_output=True)   # por si ya estaba cargado
    if _ejecutar(run, ["launchctl", "load", "-w", str(plist)]) != 0:
        return 1
    if not _cargado(run, usuario):
        print(f"❌ launchctl no lo cargó. Prueba a mano: launchctl load -w {plist}")
        return 1
    print(f"✅ Programado. Para quitarlo: .venv/bin/python run.py --desprogramar. Log: {base / 'results' / 'launchd.log'}")
    return 0


def desprogramar(base: Path, sistema: str | None = None, run: Callable = subprocess.run,
                 home: Path | None = None, usuario: str | None = None) -> int:
    if (sistema or platform.system()) != "Darwin":
        print(SOLO_MAC)
        return 1
    plist = _plist_path(home, usuario)
    if not plist.exists():
        print("No había nada programado.")
        return 0
    run(["launchctl", "unload", str(plist)], capture_output=True)
    if _cargado(run, usuario):   # no se borra el plist: sin él no habría forma de descargarlo
        print(f"❌ Sigue cargado en launchd. Prueba a mano: launchctl unload {plist}")
        return 1
    plist.unlink()
    print("✅ Programación quitada.")
    return 0
