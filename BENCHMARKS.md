# Ingestion benchmark

Real Apple Health export: **154 MB `export.xml`** (6.7 MB zip), **355,630 entries** (354,779 records, 851 activity summaries), 126,068 metadata entries. About 482k rows are written to MariaDB.

| | Before | After |
|---|---|---|
| Time, zip to database | **543 s** (9 min 3 s) | **13.7 s** (14.2 / 13.0 / 14.0) |
| Throughput | 655 entries/s | **26,000 entries/s** |
| Speed-up | 1x | **~40x** |
| Peak Python memory | 65 MB | 44 MB |
| Metadata saved with its key | **0 / 126,068** (bug) | 126,068 / 126,068 |

Rows written match exactly in both versions: 354,779 health records, 126,068 metadata entries, 276 HRV, 137 heart-rate days and 851 activity summaries.

## What changed

- **Batched inserts.** Multi-row `INSERT`s of 2,000 rows replace one `INSERT` per row, so there are far fewer database round trips.
- **Triggers moved into Python.** The two per-row triggers (HRV copy, heart-rate daily aggregate) are gone. The importer builds those rows itself, and each daily aggregate is written once.
- **Faster date parsing.** `datetime.fromisoformat` replaces `strptime`, which was called three times per record.
- **No extraction to disk.** The XML streams straight out of the uploaded zip, and the upload endpoint no longer writes a copy first.
- **One transaction.** A failed import rolls back and leaves the user's old data alone.

## Bugs fixed along the way

- Metadata was **never saved**. `elem.clear()` wiped each `MetadataEntry` before its parent record read it, so every row had a NULL key and value. Motion-context queries returned nothing.
- The daily heart-rate "average" was `(old + new) / 2` on every row, which weights recent readings too much. It is now the true mean. For example, the latest day is 99.12 bpm, which matches a direct `AVG` over the raw records.
- Uploading the same export twice doubled every row. A new upload now replaces the user's health data.

## Method

- Windows 11, Python 3.14, `mysql-connector-python` 9.6 (C extension), MariaDB 11.8 in Docker (default settings).
- **The database data directory is a tmpfs (in memory)** because the C: drive was full. Disk-backed MariaDB will be slower for both versions. Treat the speed-up as the same order of magnitude, not exactly 40x.
- Before: 1 run. After: 3 runs on the same machine, empty schema each time.
- Reproduce: `python bench.py export.zip` for the new importer, `python bench.py export.zip <importer.py> <schema.sql>` for another version. `python test_transfer.py` is a unit check that needs no database.

## Resume line

> Rewrote the Apple Health importer to batch-insert instead of row-by-row triggers, cutting a 154 MB / 355k-record export from 9 min to 14 s (~40x) and fixing silent loss of 126k metadata entries.
