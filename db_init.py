"""Creates what the app needs on startup: the usage table and the stored functions/procedures/triggers."""
import logging
import re
from pathlib import Path

import mysql.connector

from database import get_connection

log = logging.getLogger("vital")

USAGE_TABLE = """
CREATE TABLE IF NOT EXISTS ai_usage (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NOT NULL,
    tokens INT NOT NULL DEFAULT 0,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    KEY idx_usage_user (user_id, created_at),
    KEY idx_usage_time (created_at)
)"""
EXPORT_TABLE = """
CREATE TABLE IF NOT EXISTS export_hash (
    sha256 CHAR(64) PRIMARY KEY,
    user_id INT NOT NULL,
    KEY idx_export_user (user_id)
)"""

# columns added after v1; applied to databases created before them (duplicate column/key errors are fine)
USER_COLUMNS = ["ALTER TABLE user ADD COLUMN email VARCHAR(255) NULL",
                "ALTER TABLE user ADD COLUMN google_id VARCHAR(64) NULL",
                "ALTER TABLE user ADD COLUMN consented_at DATETIME NULL",
                "ALTER TABLE user ADD UNIQUE KEY uq_user_google (google_id)"]


def init():
    cnx = get_connection()
    try:
        cur = cnx.cursor()
        cur.execute(USAGE_TABLE)
        cur.execute(EXPORT_TABLE)
        # Older schemas did the import work in per-row triggers; leaving them would double-insert.
        cur.execute("DROP TRIGGER IF EXISTS after_insert_health_record")
        cur.execute("DROP TRIGGER IF EXISTS after_insert_metadata")
        for ddl in USER_COLUMNS:
            try:
                cur.execute(ddl)
            except mysql.connector.Error as err:
                if err.errno not in (1060, 1061):  # 1060 duplicate column, 1061 duplicate key
                    raise
        # queries.sql stays the single source of truth for routines: run each DELIMITER // block
        sql = Path(__file__).with_name("queries.sql").read_text(encoding="utf-8").replace("\r\n", "\n")
        for block in re.findall(r"DELIMITER //\n(.*?)\nDELIMITER ;", sql, re.S):
            for statement in block.split("//"):
                if not re.sub(r"--.*", "", statement).strip():
                    continue  # only comments
                try:
                    cur.execute(statement.strip())
                except mysql.connector.Error as err:
                    log.warning("queries.sql statement skipped (%s): %.60s", err, statement.strip())
        cnx.commit()
    finally:
        cnx.close()
