"""Pruebas del almacén: URLs, SeenJobsStore y cola de pendientes (solo archivos temporales)."""
import datetime as dt
import sqlite3

import pandas as pd

from jobagent import almacen as al

COLUMNAS_ANTIGUAS = ["id", "site", "title", "company", "job_url", "location", "description", "date_posted",
                     "job_type", "company_industry", "search_query", "min_amount", "max_amount", "currency",
                     "interval", "pending_tries", "queued_at"]


def fila(n="x", **extra):
    return {"id": f"in-{n}", "site": "indeed", "title": f"Data Science Intern {n}", "company": "D",
            "job_url": f"https://i/viewjob?jk={n}", **extra}


def job_id(store, row):
    return store.build_job_id(row["id"], row["job_url"], row["site"], row["title"], row["company"])


def test_normalize_url_keeps_ids():
    a = al.normalize_url("https://www.glassdoor.es/job-listing/j?jl=111&src=GD")
    b = al.normalize_url("https://www.glassdoor.es/job-listing/j?jl=222")
    assert a != b and a.endswith("jl=111")
    assert al.normalize_url("https://x.com/careers?gh_jid=7&utm=1").endswith("gh_jid=7")


def test_esquema_sqlite_identico(tmp_path):
    db = tmp_path / "seen.db"
    al.SeenJobsStore(db)
    with sqlite3.connect(db) as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(seen_jobs)")]
    assert cols == ["job_id", "job_url", "site", "title", "company", "is_internship", "match_score",
                    "priority", "evaluated_at"]


def test_store_mark_seen_y_is_seen(tmp_path):
    store = al.SeenJobsStore(tmp_path / "seen.db")
    r = fila("a")
    jid = job_id(store, r)
    assert not store.is_seen(jid, r["job_url"], r["title"], r["company"])
    store.mark_seen(jid, r["job_url"], r["site"], r["title"], r["company"], True, 80, 1.5)
    assert store.is_seen(jid, r["job_url"], r["title"], r["company"])
    assert store.forget_since("2000-01-01") == 1


def test_pending_old_entries_expire(tmp_path):
    path = tmp_path / "results" / "pendientes.csv"
    store = al.SeenJobsStore(tmp_path / "seen.db")
    old = (dt.date.today() - dt.timedelta(days=al.PENDING_MAX_AGE_DAYS + 1)).isoformat()
    assert al.save_pending([fila("o", queued_at=old)], store, set(), path) == 0
    assert pd.read_csv(path).empty


def test_corrupt_pending_is_ignored(tmp_path):
    path = tmp_path / "pendientes.csv"
    path.write_bytes(b"\x00\xff garbage")
    assert al.load_pending(path).empty
    assert al.load_pending(tmp_path / "no_existe.csv").empty


def test_failed_eval_retried_then_dropped(tmp_path):
    path = tmp_path / "pendientes.csv"
    store = al.SeenJobsStore(tmp_path / "seen.db")
    r = fila("x")
    jid = job_id(store, r)
    rows = [r]
    for expected_left in (1, 1, 0):
        left = al.save_pending(rows, store, {jid}, path)
        assert left == expected_left
        assert len(pd.read_csv(path)) == expected_left
        rows = al.load_pending(path).to_dict("records")


def test_pending_antiguo_sin_columnas_nuevas(tmp_path):
    path = tmp_path / "pendientes.csv"
    pd.DataFrame([{**fila("o"), "queued_at": dt.date.today().isoformat(), "pending_tries": 1}],
                 columns=COLUMNAS_ANTIGUAS).to_csv(path, index=False)
    df = al.load_pending(path)
    assert len(df) == 1 and df["pending_reason"].iloc[0] == "" and df["busqueda_id"].iloc[0] == ""


def test_sin_descripcion_cuenta_intentos(tmp_path):
    path = tmp_path / "pendientes.csv"
    store = al.SeenJobsStore(tmp_path / "seen.db")
    r = fila("s", busqueda_id="b1")
    jid = job_id(store, r)
    rows = [r]
    for esperado in (1, 2):
        assert al.save_pending(rows, store, set(), path, no_desc_ids={jid}) == 1
        df = al.load_pending(path)
        assert int(df["pending_tries"].iloc[0]) == esperado
        assert df["pending_reason"].iloc[0] == "sin_descripcion"
        assert df["busqueda_id"].iloc[0] == "b1"
        rows = df.to_dict("records")
    assert al.save_pending(rows, store, set(), path, no_desc_ids={jid}) == 0
