"""Ingestion benchmark against a throwaway MariaDB in Docker (container `vital-bench`, port 3307).

    docker run -d --name vital-bench -p 3307:3306 -e MARIADB_ROOT_PASSWORD=bench mariadb:11
    python bench.py export.zip                      # current importer
    python bench.py export.zip old_transfer.py      # any other version, for comparison

Each run starts from an empty schema, so it never touches real data.
"""
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import time
import zipfile

import mysql.connector

CONTAINER = "vital-bench"
DB = {"host": "127.0.0.1", "port": 3307, "user": "root", "password": "bench", "database": "apple_health"}


def reset_schema(schema_path):
    sql = open(schema_path, encoding="utf-8").read()
    # tables, triggers, procedures and functions only; no sample data or example queries
    ddl = sql.split("-- 2. INSERT STATEMENTS")[0]
    code = sql[sql.index("-- 3. TRIGGERS"):].split("-- 6. NESTED QUERIES")[0]
    script = "DROP DATABASE IF EXISTS apple_health;\n" + ddl + "\n-- " + code.lstrip("- ")
    script += "\nINSERT INTO user (user_id, username, name, password) VALUES (1,'bench','bench','x');\n"
    subprocess.run(["docker", "exec", "-i", CONTAINER, "mariadb", "-uroot", "-pbench"],
                   input=script.encode(), check=True)


def peak_memory_mb():
    if sys.platform != "win32":
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in
            ("peak_wset", "wset", "qpp", "qp", "qnpp", "qnp", "pagefile", "peak_pagefile")]

    c = Counters()
    ctypes.windll.kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    ctypes.windll.psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(c), ctypes.sizeof(c))
    return c.peak_wset / 2**20


def run(zip_path, importer_path):
    spec = importlib.util.spec_from_file_location("importer", importer_path)
    importer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(importer)

    # same work the upload endpoint does: open the zip, then import export.xml
    start = time.perf_counter()
    with zipfile.ZipFile(zip_path) as z:
        name = next(n for n in z.namelist() if re.fullmatch(r"(apple_health_export/)?export\.xml", n))
        if "old" in importer_path:  # the old endpoint extracted to disk first
            with tempfile.TemporaryDirectory() as tmp:
                importer.stream_import(z.extract(name, tmp), DB, 1)
        else:
            with z.open(name) as xml:
                importer.stream_import(xml, DB, 1)
    seconds = time.perf_counter() - start
    peak = peak_memory_mb()

    cnx = mysql.connector.connect(**DB)
    cur = cnx.cursor()
    rows = {}
    for table in ("health_record", "metadata_entry", "hrv", "health_sample", "activity_summary", "workout"):
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        rows[table] = cur.fetchone()[0]
    cur.execute("SELECT COUNT(meta_key) FROM metadata_entry")
    rows["metadata_with_key"] = cur.fetchone()[0]
    print(json.dumps({"seconds": round(seconds, 1), "peak_mb": round(peak), "rows": rows}))


if __name__ == "__main__":
    zip_path = sys.argv[1]
    importer_path = sys.argv[2] if len(sys.argv) > 2 else "transfer.py"
    schema = sys.argv[3] if len(sys.argv) > 3 else "queries.sql"
    reset_schema(schema)
    run(zip_path, importer_path)
