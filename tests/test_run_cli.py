"""run.py: --auto, --programar, --desprogramar y apertura del digest (D3). Sin red ni sistema real."""
from datetime import datetime

import pytest

import run as run_cli
from jobagent import programar as pg

DIA = datetime(2026, 12, 4, 10, 0)


@pytest.fixture
def cli(monkeypatch, tmp_path):
    """pipeline.run simulado (escribe .last_run_date como el real), reloj fijo, sin red ni avisos reales."""
    estado = {"codigo": 0, "runs": 0, "abiertos": [], "ahora": DIA}

    def fake_run(opts):
        estado["runs"] += 1
        if estado["codigo"] == 0 and not opts.dry_run:
            (tmp_path / "datos").mkdir(exist_ok=True)
            (tmp_path / "datos" / ".last_run_date").write_text(estado["ahora"].date().isoformat(), encoding="utf-8")
        return estado["codigo"]

    monkeypatch.setattr(run_cli.pipeline, "run", fake_run)
    monkeypatch.setattr(run_cli, "_ahora", lambda: estado["ahora"])
    monkeypatch.setattr(pg, "abrir_digest", lambda p: estado["abiertos"].append(p))
    monkeypatch.setattr(pg.socket, "create_connection", lambda *a, **k: type("C", (), {"close": lambda s: None})())
    monkeypatch.setattr(pg.platform, "system", lambda: "Linux")   # sin notificaciones reales
    estado["main"] = lambda *args: run_cli.main([*args, "--datos", str(tmp_path)])
    estado["digest"] = tmp_path / "results" / "latest_digest.md"
    estado["datos"] = tmp_path / "datos"
    return estado


def test_manual_ok_abre_digest_de_la_carpeta_datos(cli):
    cli["ahora"] = DIA.replace(hour=23)   # en manual se abre también de noche
    assert cli["main"]() == 0
    assert cli["abiertos"] == [cli["digest"]]


def test_no_abre_si_falla_o_dry_run(cli):
    cli["codigo"] = 2
    assert cli["main"]() == 2
    cli["codigo"] = 0
    assert cli["main"]("--dry-run") == 0
    assert cli["abiertos"] == []


def test_auto_ejecuta_una_vez_y_abre(cli):
    assert cli["main"]("--auto") == 0
    assert cli["main"]("--auto") == 0   # ya se ejecutó hoy: comparte .last_run_date con pipeline
    assert cli["runs"] == 1
    assert cli["abiertos"] == [cli["digest"]]   # el salto del guard (también 0) no reabre el digest


def test_auto_de_noche_no_abre(cli):
    cli["ahora"] = DIA.replace(hour=21, minute=59)
    assert cli["main"]("--auto") == 0
    assert len(cli["abiertos"]) == 1
    cli["datos"].joinpath(".last_run_date").unlink()
    cli["ahora"] = DIA.replace(hour=22)
    assert cli["main"]("--auto") == 0
    assert cli["runs"] == 2 and len(cli["abiertos"]) == 1


def test_auto_fallo_cuenta_intento_y_no_abre(cli):
    cli["codigo"] = 2
    assert cli["main"]("--auto") == 2
    assert (cli["datos"] / ".intentos_hoy").read_text(encoding="utf-8") == "2026-12-04 1"
    assert cli["abiertos"] == []


def test_auto_registra_el_motivo_del_salto(cli, caplog):
    cli["ahora"] = DIA.replace(hour=7)
    with caplog.at_level("INFO"):
        assert cli["main"]("--auto") == 0
    assert "no ejecuto (antes de las 9:00)" in caplog.text
    assert cli["runs"] == 0


def test_programar_y_desprogramar(cli, monkeypatch):
    llamadas = []
    monkeypatch.setattr(pg, "programar", lambda base: llamadas.append(("p", base)) or 0)
    monkeypatch.setattr(pg, "desprogramar", lambda base: llamadas.append(("d", base)) or 1)
    assert cli["main"]("--programar") == 0
    assert cli["main"]("--desprogramar") == 1
    assert llamadas == [("p", run_cli.BASE_DIR), ("d", run_cli.BASE_DIR)]
    assert cli["runs"] == 0


@pytest.mark.parametrize("flags", [["--auto", "--check"], ["--programar", "--desprogramar"],
                                   ["--programar", "--auto"], ["--auto", "--dry-run"]])
def test_flags_incompatibles(cli, flags):
    with pytest.raises(SystemExit) as exc:
        cli["main"](*flags)
    assert exc.value.code == 2
