#!/usr/bin/env python3
"""Stream an Apple Health export.xml into MariaDB/MySQL using batched multi-row inserts."""
import argparse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import mysql.connector

HRV = "HKQuantityTypeIdentifierHeartRateVariabilitySDNN"
HEART_RATE = "HKQuantityTypeIdentifierHeartRate"
MOTION = "HKMetadataKeyHeartRateMotionContext"


def insert_sql(table, columns):
    return f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})"


RECORD_SQL = insert_sql("health_record", ["user_id", "type", "unit", "value", "source_name",
                                          "source_version", "device", "creation_date", "start_date", "end_date"])
META_SQL = insert_sql("metadata_entry", ["record_id", "meta_key", "meta_value"])
HRV_SQL = insert_sql("hrv", ["user_id", "value", "unit", "creation_date", "start_date", "end_date"])
SAMPLE_SQL = insert_sql("health_sample", ["user_id", "sample_type", "avg_value", "min_value",
                                          "max_value", "unit", "start_time", "end_time"])
WORKOUT_SQL = insert_sql("workout", ["user_id", "activity_type", "duration", "duration_unit",
                                     "total_distance", "total_distance_unit", "total_energy_burned",
                                     "total_energy_burned_unit", "start_date", "end_date", "source_name"])
ACTIVITY_SQL = insert_sql("activity_summary", ["user_id", "date", "active_energy_burned", "move_time",
                                               "exercise_time", "stand_hours"])


def parse_dt(s):
    """'2024-06-29 15:00:12 +0530' -> naive UTC datetime, or None."""
    if not s:
        return None
    # fromisoformat is many times faster than strptime; it only needs the offset reshaped
    aware = datetime.fromisoformat(f"{s[:19]}{s[20:23]}:{s[23:]}")
    return aware.astimezone(timezone.utc).replace(tzinfo=None)


def number(s):
    """The string if it is numeric (the DB converts it exactly), else None."""
    try:
        float(s)
        return s
    except (TypeError, ValueError):
        return None


def whole(s):
    return int(float(s)) if s else None


class Loader:
    def __init__(self, cur, user_id, batch_size):
        self.cur, self.user_id, self.batch_size = cur, user_id, batch_size
        self.records, self.metadata, self.hrv = [], [], []
        self.workouts, self.activity = [], []
        self.heart = {}  # (day_start, day_end) -> [sum, count, min, max, unit]
        self.count = 0

    def add(self, elem):
        a = elem.attrib
        if elem.tag == "Record":
            self.add_record(elem, a)
        elif elem.tag == "Workout":
            self.workouts.append((
                self.user_id, a.get("workoutActivityType"),
                number(a.get("duration")), a.get("durationUnit"),
                number(a.get("totalDistance")), a.get("totalDistanceUnit"),
                number(a.get("totalEnergyBurned")), a.get("totalEnergyBurnedUnit"),
                parse_dt(a.get("startDate")), parse_dt(a.get("endDate")), a.get("sourceName")))
        else:
            self.activity.append((
                self.user_id, a.get("dateComponents"), number(a.get("activeEnergyBurned")),
                whole(a.get("appleMoveTime")), whole(a.get("appleExerciseTime")),
                whole(a.get("appleStandHours"))))
        self.count += 1
        if len(self.records) >= self.batch_size:
            self.flush()

    def add_record(self, elem, a):
        kind, unit, value = a.get("type"), a.get("unit"), number(a.get("value"))
        created = parse_dt(a.get("creationDate"))
        start, end = parse_dt(a.get("startDate")), parse_dt(a.get("endDate"))
        device = a.get("device")

        for child in elem:
            if child.tag == "MetadataEntry":
                key, meta_value = child.get("key"), (child.get("value") or "")[:255]
                # second field: position of the parent record inside the current batch
                self.metadata.append((len(self.records), key, meta_value))
                if key == MOTION:
                    device = f"{device or ''} | MotionContext={meta_value}"

        self.records.append((self.user_id, kind, unit, value, a.get("sourceName"),
                             a.get("sourceVersion"), device, created, start, end))

        if kind == HRV:
            self.hrv.append((self.user_id, value, unit, created, start, end))
        elif kind == HEART_RATE and value is not None:
            v = float(value)
            day = self.heart.setdefault((start.date(), end.date()), [0.0, 0, v, v, unit])
            day[0] += v
            day[1] += 1
            day[2] = min(day[2], v)
            day[3] = max(day[3], v)

    def flush(self):
        if self.records:
            self.cur.executemany(RECORD_SQL, self.records)
            # a multi-row insert gets consecutive ids, and lastrowid is the first one
            first_id = self.cur.lastrowid
            if self.metadata:
                self.cur.executemany(META_SQL, [(first_id + i, k, v) for i, k, v in self.metadata])
        for sql, rows in ((HRV_SQL, self.hrv), (WORKOUT_SQL, self.workouts), (ACTIVITY_SQL, self.activity)):
            if rows:
                self.cur.executemany(sql, rows)
        for rows in (self.records, self.metadata, self.hrv, self.workouts, self.activity):
            rows.clear()

    def finish(self):
        self.flush()
        samples = [(self.user_id, "heart_rate", total / n, low, high, unit, day_start, day_end)
                   for (day_start, day_end), (total, n, low, high, unit) in self.heart.items()]
        if samples:
            self.cur.executemany(SAMPLE_SQL, samples)


def load(source, cur, user_id, batch_size=2000):
    """Parse `source` (path or binary file object) and insert it. Returns the number of entries."""
    loader = Loader(cur, user_id, batch_size)
    events = ET.iterparse(source, events=("start", "end"))
    _, root = next(events)
    for event, elem in events:
        if event == "end" and elem.tag in ("Record", "Workout", "ActivitySummary"):
            loader.add(elem)
            # frees finished elements; MetadataEntry children stay intact until their parent ends
            root.clear()
    loader.finish()
    return loader.count


def delete_health_data(cur, user_id):
    cur.execute("DELETE m FROM metadata_entry m JOIN health_record r ON r.record_id = m.record_id "
                "WHERE r.user_id = %s", (user_id,))
    for table in ("health_record", "hrv", "health_sample", "workout", "activity_summary"):
        cur.execute(f"DELETE FROM {table} WHERE user_id = %s", (user_id,))


def stream_import(source, db_cfg, user_id, batch_size=2000):
    """Replace the user's health data with the export, in one transaction."""
    cnx = mysql.connector.connect(**db_cfg)
    try:
        cur = cnx.cursor()
        # Older schemas did this work in per-row triggers; leaving them would double-insert.
        cur.execute("DROP TRIGGER IF EXISTS after_insert_health_record")
        cur.execute("DROP TRIGGER IF EXISTS after_insert_metadata")
        # An Apple Health export is a full snapshot, so it replaces what was there.
        delete_health_data(cur, user_id)
        count = load(source, cur, user_id, batch_size)
        if not count:
            raise ValueError("No health data found in export.xml")
        cnx.commit()
        return count
    finally:
        cnx.close()  # closing without a commit rolls back, so a failed import changes nothing


def main():
    parser = argparse.ArgumentParser(description="Import Apple Health XML export into MariaDB")
    parser.add_argument("--xml", required=True, help="Path to export.xml")
    parser.add_argument("--user-id", type=int, required=True, help="Existing user_id to associate data with")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3306)
    parser.add_argument("--db", required=True, help="Database name")
    parser.add_argument("--db-user", required=True, help="Database user")
    parser.add_argument("--db-pass", required=True, help="Database password")
    args = parser.parse_args()

    db_cfg = {"host": args.host, "port": args.port, "database": args.db,
              "user": args.db_user, "password": args.db_pass}
    count = stream_import(args.xml, db_cfg, args.user_id)
    print(f"Imported {count} entries.")


if __name__ == "__main__":
    main()
