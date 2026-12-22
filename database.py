"""MySQL/MariaDB connection pool and small query helpers."""
import os
import threading
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from mysql.connector import pooling

load_dotenv()

DB_CONFIG = {
    "host": os.getenv("DB_HOST", "127.0.0.1"),
    "port": int(os.getenv("DB_PORT", "3306")),
    "database": os.getenv("DB_NAME", "apple_health"),
    "user": os.getenv("DB_USER", ""),
    "password": os.getenv("DB_PASS", ""),
}

_pool = None
_pool_lock = threading.Lock()


def get_connection():
    global _pool
    if _pool is None:  # created on first use, so importing this module never needs the database
        with _pool_lock:
            if _pool is None:
                _pool = pooling.MySQLConnectionPool(pool_name="health_pool", pool_size=32, **DB_CONFIG)
    return _pool.get_connection()


def fetch_all(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    cnx = get_connection()
    try:
        cur = cnx.cursor(dictionary=True)
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.close()
        return rows
    finally:
        cnx.close()


def fetch_one(sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: tuple = ()):
    """Run one write statement and commit. Returns (lastrowid, rowcount)."""
    cnx = get_connection()
    try:
        cur = cnx.cursor()
        cur.execute(sql, params)
        cnx.commit()
        result = (cur.lastrowid, cur.rowcount)
        cur.close()
        return result
    finally:
        cnx.close()
