#!/usr/bin/env python3
"""Inspect and optionally purge historical scraped UI-chrome / junk rows in MongoDB `arrests`.

SAFE BY DEFAULT: runs in --dry-run mode unless --execute is explicitly passed.
Uses the exact single-source-of-truth filter from ``core.record_hygiene``.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.record_hygiene import junk_arrest_mongo_nor_clauses  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or purge scraped UI-chrome junk rows in arrests")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually delete matching junk rows (default is dry-run count + sample only)",
    )
    args = parser.parse_args()

    uri = os.getenv("MONGODB_URI", "").strip()
    db_name = os.getenv("MONGODB_DB_NAME", "ShamrockBailDB").strip()
    if not uri:
        print("ERROR: MONGODB_URI is not set.", file=sys.stderr)
        return 1

    from pymongo import MongoClient

    client = MongoClient(uri, serverSelectionTimeoutMS=10000)
    col = client[db_name]["arrests"]

    junk_query = {"$or": junk_arrest_mongo_nor_clauses()}
    count = col.count_documents(junk_query)
    print(f"Matched {count} junk/UI-chrome arrest rows in {db_name}.arrests.")

    if count > 0:
        print("\nSample breakdown by (county, state):")
        pipeline = [
            {"$match": junk_query},
            {"$group": {"_id": {"county": "$county", "state": "$state"}, "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$limit": 20},
        ]
        for row in col.aggregate(pipeline):
            grp = row.get("_id") or {}
            print(f"  - {grp.get('county') or '?'} ({grp.get('state') or 'FL'}): {row['count']}")

    if not args.execute:
        print("\nDRY RUN ONLY — no rows were deleted. Re-run with --execute to purge these junk rows.")
        return 0

    res = col.delete_many(junk_query)
    print(f"\nDeleted {res.deleted_count} junk arrest rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
