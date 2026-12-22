"""Daily health metrics read from health_record. Shared by the dashboard API and the AI agent's tools."""
from datetime import date, timedelta

from database import fetch_all, fetch_one

PREFIX = "HKQuantityTypeIdentifier"
# name: (Apple record type, how readings combine into a day, label)
METRICS = {
    "steps": ("StepCount", "sum", "Steps"),
    "heart_rate": ("HeartRate", "avg", "Heart rate"),
    "hrv": ("HeartRateVariabilitySDNN", "avg", "Heart rate variability"),
    "active_energy": ("ActiveEnergyBurned", "sum", "Active energy"),
    "distance": ("DistanceWalkingRunning", "sum", "Walking + running distance"),
    "flights_climbed": ("FlightsClimbed", "sum", "Flights climbed"),
    "exercise_minutes": ("AppleExerciseTime", "sum", "Exercise minutes"),
    "stand_minutes": ("AppleStandTime", "sum", "Stand minutes"),
    "respiratory_rate": ("RespiratoryRate", "avg", "Respiratory rate"),
    "walking_speed": ("WalkingSpeed", "avg", "Walking speed"),
    "daylight_minutes": ("TimeInDaylight", "sum", "Time in daylight"),
}
INSIGHT_FUNCTIONS = {  # stored functions in queries.sql
    "trend": ("fn_health_trend_summary", 14),
    "consistency": ("fn_health_consistency_score", 30),
    "correlations": ("fn_detect_correlations", 30),
}
BUCKET_SQL = {  # days are grouped by UTC date, as imported
    "day": "d",
    "week": "DATE_SUB(d, INTERVAL WEEKDAY(d) DAY)",
    "month": "DATE_SUB(d, INTERVAL DAYOFMONTH(d) - 1 DAY)",
}


def parse_date(value: str) -> date:
    return date.fromisoformat(str(value)[:10])


def series(user_id: int, metric: str, start: date, end: date, max_points: int = 120) -> dict:
    """One value per day (or week/month for long ranges so there are at most max_points). `end` is inclusive."""
    record_type, how, label = METRICS[metric]
    if end < start:
        raise ValueError("end_date is before start_date")
    days = (end - start).days + 1
    bucket = "day" if days <= max_points else "week" if days <= 7 * max_points else "month"
    combine, low, high = ("SUM", "SUM", "SUM") if how == "sum" else ("AVG", "MIN", "MAX")
    rows = fetch_all(
        f"""
        SELECT {BUCKET_SQL[bucket]} AS day, AVG(v) AS value, MIN(lo) AS lo, MAX(hi) AS hi,
               COUNT(*) AS days, MAX(unit) AS unit
        FROM (SELECT DATE(start_date) AS d, {combine}(value) AS v, {low}(value) AS lo,
                     {high}(value) AS hi, MAX(unit) AS unit
              FROM health_record
              WHERE user_id = %s AND type = %s AND start_date >= %s AND start_date < %s
              GROUP BY DATE(start_date)) AS daily
        GROUP BY day ORDER BY day
        """,
        (user_id, PREFIX + record_type, start, end + timedelta(days=1)),
    )
    points = [{"day": r["day"].isoformat(), "value": round(float(r["value"]), 2),
               "min": round(float(r["lo"]), 2), "max": round(float(r["hi"]), 2), "days": r["days"]}
              for r in rows]
    result = {"metric": metric, "label": label, "unit": rows[-1]["unit"] if rows else None,
              "bucket": bucket, "start": start.isoformat(), "end": end.isoformat(), "points": points,
              "value_means": ("daily total" if how == "sum" else "daily average")
                             + ("" if bucket == "day" else f", averaged per {bucket}")}
    if points:
        result["summary"] = _summary(points)
    return result


def _summary(points: list) -> dict:
    def mean(part):
        weight = sum(p["days"] for p in part)
        return sum(p["value"] * p["days"] for p in part) / weight
    half = len(points) // 2
    change = None
    if len(points) >= 4 and mean(points[:half]):
        change = round((mean(points[half:]) - mean(points[:half])) / mean(points[:half]) * 100, 1)
    return {"average": round(mean(points), 2), "lowest": min(p["min"] for p in points),
            "highest": max(p["max"] for p in points), "latest": points[-1]["value"],
            "days_with_data": sum(p["days"] for p in points),
            "change_second_half_vs_first_half_pct": change}


def activity(user_id: int, start: date, end: date) -> list:
    return fetch_all(
        """SELECT date, active_energy_burned, move_time, exercise_time, stand_hours
           FROM activity_summary WHERE user_id = %s AND date >= %s AND date <= %s ORDER BY date""",
        (user_id, start, end))


def workouts(user_id: int, start: date, end: date, limit: int = 50) -> list:
    return fetch_all(
        """SELECT workout_id, activity_type, duration, duration_unit, total_distance, total_distance_unit,
                  total_energy_burned, total_energy_burned_unit, start_date, end_date, source_name
           FROM workout WHERE user_id = %s AND start_date >= %s AND start_date < %s
           ORDER BY start_date DESC LIMIT %s""",
        (user_id, start, end + timedelta(days=1), limit))


def insight(user_id: int, kind: str) -> str:
    function, days = INSIGHT_FUNCTIONS[kind]  # names come from the dict above, never from the user
    row = fetch_one(f"SELECT {function}(%s, %s) AS result", (user_id, days))
    return str(row["result"]) if row and row["result"] is not None else "No data"


_coverage = {}


def coverage(user_id: int) -> dict:
    """What data the user has: metrics with counts and date ranges. Cached until the next import."""
    if user_id not in _coverage:
        rows = fetch_all(
            """SELECT type, COUNT(*) AS n, MIN(start_date) AS first, MAX(start_date) AS last
               FROM health_record WHERE user_id = %s GROUP BY type""", (user_id,))
        by_type = {r["type"]: r for r in rows}
        found = {name: {"label": label, "records": by_type[PREFIX + t]["n"],
                        "first": by_type[PREFIX + t]["first"].date().isoformat(),
                        "last": by_type[PREFIX + t]["last"].date().isoformat()}
                 for name, (t, _, label) in METRICS.items() if PREFIX + t in by_type}
        rings = fetch_one("SELECT COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last "
                          "FROM activity_summary WHERE user_id = %s", (user_id,))
        wk = fetch_one("SELECT COUNT(*) AS n, MIN(start_date) AS first, MAX(start_date) AS last "
                       "FROM workout WHERE user_id = %s", (user_id,))
        dates = [m[k] for m in found.values() for k in ("first", "last")]
        _coverage[user_id] = {
            "has_data": bool(found or rings["n"] or wk["n"]),
            "start": min(dates) if dates else None, "end": max(dates) if dates else None,
            "metrics": found,
            "activity_days": rings["n"], "workouts": wk["n"],
        }
    return _coverage[user_id]


def forget(user_id: int):
    _coverage.pop(user_id, None)
