"""Modo automático y programación: sin red, sin launchctl; reloj e internet simulados."""
import fcntl
from datetime import datetime, timedelta

import pytest

from jobagent import programar as pg

HOY = datetime(2026, 12, 4, 10, 0)


@pytest.fixture
def datos(tmp_path):
    d = tmp_path / "datos"
    d.mkdir()
    return d


class Ejecutor:
    def __init__(self, codigo=0, error=None):
        self.codigo, self.error, self.llamadas = codigo, error, 0

    def __call__(self):
        self.llamadas += 1
        if self.error:
            raise self.error
        return self.codigo


def correr(datos, ejecutar, ahora=HOY, internet=True, avisos=None):
    return pg.auto(datos, ejecutar, ahora=lambda: ahora, internet=lambda: internet,
                   avisar=(avisos.append if avisos is not None else lambda t: None))


# ---------------- guard ----------------
def test_antes_de_las_9_no_ejecuta(datos):
    assert pg.motivo_para_no_ejecutar(HOY.replace(hour=8, minute=59), datos) == "antes de las 9:00"
    assert pg.motivo_para_no_ejecutar(HOY.replace(hour=9, minute=0), datos) is None


def test_ya_ejecutado_hoy(datos):
    (datos / ".last_run_date").write_text("2026-12-04", encoding="utf-8")
    assert pg.motivo_para_no_ejecutar(HOY, datos) == "ya se ejecutó hoy"
    (datos / ".last_run_date").write_text("2026-12-03", encoding="utf-8")
    assert pg.motivo_para_no_ejecutar(HOY, datos) is None


def _ocupar_lock(datos):
    fd = open(datos / ".ejecutando", "w")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def _lock_libre(datos):
    with open(datos / ".ejecutando", "w") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False


def test_lock_ocupado_no_ejecuta_ni_cuenta_intento(datos):
    fd = _ocupar_lock(datos)   # otra ejecución en marcha
    try:
        ej = Ejecutor()
        assert correr(datos, ej) == 0
        assert ej.llamadas == 0
        assert not (datos / ".intentos_hoy").exists()
    finally:
        fd.close()
    assert correr(datos, ej) == 0 and ej.llamadas == 1   # liberado (también si el proceso muere): se ejecuta


def test_estado_corrupto(datos):
    (datos / ".intentos_hoy").write_text("basura", encoding="utf-8")
    (datos / ".last_run_date").write_text("", encoding="utf-8")
    assert pg.motivo_para_no_ejecutar(HOY, datos) is None


# ---------------- auto ----------------
def test_tres_fallos_paran_hasta_manana(datos):
    ej = Ejecutor(codigo=2)
    for _ in range(4):
        correr(datos, ej)
    assert ej.llamadas == 3
    assert pg.motivo_para_no_ejecutar(HOY, datos) == "3 intentos fallidos hoy"
    assert correr(datos, ej, ahora=HOY + timedelta(days=1)) == 2
    assert ej.llamadas == 4
    assert (datos / ".intentos_hoy").read_text(encoding="utf-8").split() == ["2026-12-05", "1"]


def test_sin_internet_no_cuenta_intento(datos):
    ej = Ejecutor()
    assert correr(datos, ej, internet=False) == 0
    assert ej.llamadas == 0
    assert not (datos / ".intentos_hoy").exists()


def test_no_toca_ejecutar_devuelve_0_sin_llamar(datos):
    ej = Ejecutor()
    assert correr(datos, ej, ahora=HOY.replace(hour=7)) == 0
    assert ej.llamadas == 0


def test_lock_se_libera_aunque_falle(datos):
    avisos = []
    with pytest.raises(RuntimeError):
        correr(datos, Ejecutor(error=RuntimeError("boom")), avisos=avisos)
    assert _lock_libre(datos)
    assert avisos[-1].startswith("Falló (intento 1 de 3)")


def test_lock_ocupado_mientras_ejecuta(datos):
    visto = []
    correr(datos, lambda: visto.append(_lock_libre(datos)) or 0)
    assert visto == [False]
    assert _lock_libre(datos)


def test_avisos(datos):
    avisos = []
    assert correr(datos, Ejecutor(codigo=0), avisos=avisos) == 0
    assert avisos == ["Buscando ofertas…", "Listo: resumen en results/latest_digest.md"]
    avisos.clear()
    assert correr(datos, Ejecutor(codigo=2), ahora=HOY + timedelta(days=1), avisos=avisos) == 2
    assert avisos == ["Buscando ofertas…", "Falló (intento 1 de 3). Mira results/launchd.log"]


def test_notificar_mac_escapa_comillas_y_tildes(monkeypatch):
    llamadas = []
    monkeypatch.setattr(pg.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(pg.subprocess, "run", lambda cmd, **kw: llamadas.append(cmd))
    pg.notificar('Buscando "prácticas"…')
    assert llamadas == [["/usr/bin/osascript", "-e",
                         'display notification "Buscando \\"prácticas\\"…" with title "Job agent"']]


def test_notificar_nunca_lanza(monkeypatch):
    def roto(*a, **k):
        raise OSError("sin osascript")
    monkeypatch.setattr(pg.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(pg.subprocess, "run", roto)
    pg.notificar("hola")   # no lanza
    monkeypatch.setattr(pg.platform, "system", lambda: "Linux")
    pg.notificar("hola")   # fuera de Mac no hace nada


# ---------------- programación (Task 4) ----------------
import plistlib
import subprocess
from pathlib import Path

BASE = Path("/Users/ana/Mis cosas/job agent")


def test_plist_mac():
    p = plistlib.loads(pg.plist_mac(BASE, "ana"))
    assert p["Label"] == "com.ana.jobagentshare"
    assert p["ProgramArguments"] == [f"{BASE}/.venv/bin/python", f"{BASE}/run.py", "--auto"]
    assert p["WorkingDirectory"] == str(BASE)
    assert p["RunAtLoad"] is True
    assert p["StartCalendarInterval"] == [{"Minute": m} for m in (0, 15, 30, 45)]
    assert p["EnvironmentVariables"] == {"LANG": "es_ES.UTF-8", "PYTHONIOENCODING": "utf-8"}
    assert p["StandardOutPath"] == p["StandardErrorPath"] == f"{BASE}/results/launchd.log"


def test_plist_ruta_con_espacios_y_tildes():
    base = Path("/Users/josé/Mis cosas & más/job agent")
    p = plistlib.loads(pg.plist_mac(base, "jose"))
    assert p["ProgramArguments"][1] == f"{base}/run.py"


def test_etiqueta_no_es_la_de_ivan():
    assert pg.etiqueta_mac("irdz19") == "com.irdz19.jobagentshare" != "com.irdz19.jobagent"
    assert pg.etiqueta_mac("José.M") == "com.josem.jobagentshare"
    assert pg.etiqueta_mac("ñ@!") == "com.n.jobagentshare"
    assert pg.etiqueta_mac("@@") == "com.usuario.jobagentshare"


class Runner:
    """launchctl simulado: load/unload cambian el estado y list dice si está cargado (0) o no (113)."""
    def __init__(self, codigo=0, unload_falla=False):
        self.codigo, self.unload_falla, self.cargado, self.cmds = codigo, unload_falla, False, []

    def __call__(self, cmd, **kw):
        self.cmds.append(cmd)
        if cmd[1] == "list":
            return subprocess.CompletedProcess(cmd, 0 if self.cargado else 113, stdout="", stderr="")
        if cmd[1] == "load" and not self.codigo:
            self.cargado = True
        if cmd[1] == "unload" and not self.unload_falla:   # el unload real devuelve 0 aunque falle
            self.cargado = False
        return subprocess.CompletedProcess(cmd, self.codigo, stdout="", stderr="ERROR: no existe")


def proyecto(tmp_path):
    base = tmp_path / "proj"
    (base / ".venv" / "bin").mkdir(parents=True)
    (base / ".venv" / "bin" / "python").touch()
    return base


def test_programar_pide_confirmacion(tmp_path):
    run = Runner()
    base = proyecto(tmp_path)
    assert pg.programar(base, sistema="Darwin", confirmar=lambda m: "", run=run, home=tmp_path, usuario="ana") == 0
    assert run.cmds == []
    assert not (tmp_path / "Library").exists() and not (base / "results").exists()


def test_programar_mac_reemplaza(tmp_path):
    run = Runner()
    base = proyecto(tmp_path)
    for _ in range(2):
        assert pg.programar(base, sistema="Darwin", confirmar=lambda m: "s", run=run, home=tmp_path,
                            usuario="ana") == 0
    plists = list((tmp_path / "Library" / "LaunchAgents").iterdir())
    assert [p.name for p in plists] == ["com.ana.jobagentshare.plist"]
    assert [c[1] for c in run.cmds] == ["unload", "load", "list"] * 2
    assert run.cmds[1] == ["launchctl", "load", "-w", str(plists[0])]
    assert (base / "results").is_dir()   # launchd no crea la carpeta del log


def test_programar_otro_sistema_y_fallo(tmp_path, capsys):
    assert pg.programar(tmp_path, sistema="Linux", confirmar=lambda m: "s", run=Runner()) == 1
    assert "solo está disponible en Mac" in capsys.readouterr().out
    assert pg.desprogramar(tmp_path, sistema="Linux", run=Runner()) == 1
    base = proyecto(tmp_path)
    assert pg.programar(base, sistema="Darwin", confirmar=lambda m: "s", run=Runner(1), home=tmp_path,
                        usuario="ana") == 1
    assert "no existe" in capsys.readouterr().out


def test_programar_sin_venv(tmp_path, capsys):
    run = Runner()
    assert pg.programar(tmp_path, sistema="Darwin", confirmar=lambda m: "s", run=run, home=tmp_path) == 1
    assert run.cmds == [] and "setup.py" in capsys.readouterr().out


def test_programar_comprueba_que_quedo_cargado(tmp_path, capsys):
    class NoCarga(Runner):
        def __call__(self, cmd, **kw):
            r = super().__call__(cmd, **kw)
            self.cargado = False   # load dijo 0 pero launchd no lo tiene
            return r
    assert pg.programar(proyecto(tmp_path), sistema="Darwin", confirmar=lambda m: "s", run=NoCarga(),
                        home=tmp_path, usuario="ana") == 1
    assert "launchctl" in capsys.readouterr().out


def test_desprogramar_si_unload_falla_no_borra(tmp_path, capsys):
    base = proyecto(tmp_path)
    run = Runner(unload_falla=True)
    pg.programar(base, sistema="Darwin", confirmar=lambda m: "s", run=run, home=tmp_path, usuario="ana")
    assert pg.desprogramar(base, sistema="Darwin", run=run, home=tmp_path, usuario="ana") == 1
    assert (tmp_path / "Library" / "LaunchAgents" / "com.ana.jobagentshare.plist").exists()
    assert "sigue cargado" in capsys.readouterr().out.lower()


def test_desprogramar_mac(tmp_path):
    run = Runner()
    base = proyecto(tmp_path)
    pg.programar(base, sistema="Darwin", confirmar=lambda m: "s", run=run, home=tmp_path, usuario="ana")
    run.cmds.clear()
    assert pg.desprogramar(base, sistema="Darwin", run=run, home=tmp_path, usuario="ana") == 0
    assert not any((tmp_path / "Library" / "LaunchAgents").iterdir())
    assert run.cmds[0][:2] == ["launchctl", "unload"]
    assert pg.desprogramar(base, sistema="Darwin", run=run, home=tmp_path, usuario="ana") == 0   # no había nada


def test_programar_sin_stdin_no_programa(tmp_path):
    def sin_stdin(msg):
        raise EOFError
    run = Runner()
    assert pg.programar(proyecto(tmp_path), sistema="Darwin", confirmar=sin_stdin, run=run, home=tmp_path) == 0
    assert run.cmds == []


def test_abrir_digest(tmp_path, monkeypatch):
    llamadas = []
    monkeypatch.setattr(pg.subprocess, "run", lambda cmd, **kw: llamadas.append(cmd))
    digest = tmp_path / "latest_digest.md"
    pg.abrir_digest(digest)   # no existe: no hace nada
    assert llamadas == []
    digest.write_text("x", encoding="utf-8")
    pg.abrir_digest(digest)
    assert llamadas == [["open", str(digest)]]

    def falla(cmd, **kw):
        raise subprocess.CalledProcessError(1, cmd)   # check=True: open devolvió error
    monkeypatch.setattr(pg.subprocess, "run", falla)
    pg.abrir_digest(digest)   # se registra, no lanza

    def roto(*a, **k):
        raise OSError("sin open")
    monkeypatch.setattr(pg.subprocess, "run", roto)
    pg.abrir_digest(digest)   # nunca lanza
