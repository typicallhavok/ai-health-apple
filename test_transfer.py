"""python test_transfer.py  (no database needed)"""
import io
from datetime import date, datetime

import transfer


def record(kind, value, start, extra=""):
    return (f'<Record type="{kind}" unit="u" value="{value}" creationDate="{start}" '
            f'startDate="{start}" endDate="{start}">{extra}</Record>')


class FakeCursor:
    def __init__(self):
        self.rows, self.lastrowid, self.next_id = {}, None, 100

    def executemany(self, sql, rows):
        table = sql.split()[2]
        self.rows.setdefault(table, []).extend(rows)
        if table == "health_record":
            self.lastrowid = self.next_id
            self.next_id += len(rows)


MOTION = f'<MetadataEntry key="{transfer.MOTION}" value="1"/>'
XML = ('<HealthData>'
       + record(transfer.HEART_RATE, 60, "2024-06-29 15:00:00 +0530", MOTION)
       + record(transfer.HEART_RATE, 70, "2024-06-29 16:00:00 +0530")
       + record(transfer.HEART_RATE, 110, "2024-06-29 17:00:00 +0530", MOTION)
       + record(transfer.HRV, 45.5, "2024-06-29 17:00:00 +0530")
       + record("HKCategoryTypeIdentifierSleep", "HKCategoryValueAsleep", "2024-06-29 01:00:00 -0100")
       + '<ActivitySummary dateComponents="2024-06-29" activeEnergyBurned="500" appleStandHours="12"/>'
       + '</HealthData>')

for batch_size in (1, 2, 100):
    cur = FakeCursor()
    assert transfer.load(io.BytesIO(XML.encode()), cur, 7, batch_size) == 6
    records = cur.rows["health_record"]
    assert len(records) == 5
    assert records[0][8] == datetime(2024, 6, 29, 9, 30)    # +0530 -> UTC
    assert records[4][8] == datetime(2024, 6, 29, 2, 0)     # -0100 -> UTC
    assert records[4][3] is None                            # non-numeric value
    assert records[0][6] == " | MotionContext=1"
    # metadata points at the 1st and 3rd records whatever the batch size
    assert [(m[0], m[2]) for m in cur.rows["metadata_entry"]] == [(100, "1"), (102, "1")]
    # a true mean (80), not a running half-average (87.5)
    assert cur.rows["health_sample"] == [(7, "heart_rate", 80.0, 60.0, 110.0, "u",
                                          date(2024, 6, 29), date(2024, 6, 29))]
    assert len(cur.rows["hrv"]) == 1
    assert cur.rows["activity_summary"][0][5] == 12

print("ok")
