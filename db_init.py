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


def init():
    cnx = get_connection()
    try:
        cur = cnx.cursor()
        cur.execute(USAGE_TABLE)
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
