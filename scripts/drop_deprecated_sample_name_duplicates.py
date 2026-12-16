#!/usr/bin/env python3
"""Gated removal script for deprecated duplicate ``sample_name`` fields on
``omics/SequencingRun`` and ``omics/AlignmentResult``.

IMPORTANT: Do NOT run with ``--apply`` without explicit owner approval and a verified
backup branch. Dry-run by default (no writes).

``--apply`` requires BOTH ``--owner-approved`` AND ``--confirm-drop-deprecated-sample-name``
and fails closed unless zero non-null values remain in the deprecated ``sample_name``
Meta fields on ``omics/SequencingRun`` and ``omics/AlignmentResult``.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import sys
from typing import Any, Optional, Sequence

import psycopg

from goliath_omics.security.migration import _build_conn_kwargs, _query_rows
from goliath_omics.security.sample_restricted import (
    ALIGNMENT_RESULT_CLASS_NAME,
    SEQUENCING_RUN_CLASS_NAME,
)

DEPRECATED_DUPLICATE_CLASSES: tuple[str, ...] = (
    SEQUENCING_RUN_CLASS_NAME,
    ALIGNMENT_RESULT_CLASS_NAME,
)


def inspect_or_drop_deprecated_sample_name_duplicates(
    conn: Any,
    *,
    apply: bool = False,
    owner_approved: bool = False,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Inspect (dry-run) or remove deprecated duplicate ``sample_name`` Meta fields."""
    per_class: list[dict[str, Any]] = []
    total_non_null = 0
    for cls_name in DEPRECATED_DUPLICATE_CLASSES:
        field_rows = _query_rows(
            conn,
            """
            SELECT c."ID", f."ID"
            FROM "Meta"."Classes" c
            LEFT JOIN "Meta"."Fields" f
              ON f."ClassID" = c."ID" AND f."Name" = 'sample_name'
            WHERE c."Name" = %s
            LIMIT 1
            """,
            (cls_name,),
        )
        cls_id = int(field_rows[0][0]) if field_rows else None
        field_id = int(field_rows[0][1]) if (field_rows and field_rows[0][1] is not None) else None

        non_null_rows = _query_rows(
            conn,
            """
            SELECT count(*)
            FROM "Meta"."ObjValues" v
            JOIN "Meta"."Classes" c ON c."ID" = v."ClassID"
            WHERE c."Name" = %s
              AND v."Data" ? 'sample_name'
              AND jsonb_typeof(v."Data" -> 'sample_name') <> 'null'
            """,
            (cls_name,),
        )
        non_null_count = int(non_null_rows[0][0]) if non_null_rows else 0
        total_non_null += non_null_count
        per_class.append(
            {
                "class_name": cls_name,
                "class_id": cls_id,
                "deprecated_field_exists": field_id is not None,
                "deprecated_field_id": field_id,
                "non_null_rows": non_null_count,
            }
        )

    retired_sql_rows = _query_rows(
        conn,
        'SELECT count(*) FROM portal."Samples" '
        'WHERE "SampleName" IS NOT NULL OR "Age" IS NOT NULL '
        '   OR "Height" IS NOT NULL OR "Weight" IS NOT NULL OR "Extras" IS NOT NULL',
    )
    retired_sql_non_null = int(retired_sql_rows[0][0]) if retired_sql_rows else 0

    if not apply:
        return {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "mode": "dry-run",
            "owner_approval_required": True,
            "deprecated_duplicates": per_class,
            "retired_samples_sql_non_null_rows": retired_sql_non_null,
            "dropped_fields": [],
        }

    if not (owner_approved and confirmed):
        raise RuntimeError(
            "Refusing to drop deprecated sample_name fields without explicit owner approval: "
            "pass both --owner-approved and --confirm-drop-deprecated-sample-name"
        )
    if total_non_null != 0:
        raise RuntimeError(
            f"Refusing to drop deprecated sample_name fields while {total_non_null} object(s) "
            "still have non-null sample_name; run scripts/migrate_sample_restricted_fields.py --apply first"
        )

    dropped: list[str] = []
    with conn.cursor() as cur:
        for entry in per_class:
            cls_id = entry["class_id"]
            field_id = entry["deprecated_field_id"]
            if cls_id is None or field_id is None:
                continue
            cur.execute(
                'UPDATE "Meta"."ObjValues" '
                'SET "Data" = "Data" - \'sample_name\' '
                'WHERE "ClassID" = %s AND "Data" ? \'sample_name\'',
                (cls_id,),
            )
            cur.execute('DELETE FROM "Meta"."Fields" WHERE "ID" = %s', (field_id,))
            cur.execute('SELECT "Meta".sp_class_refresh_view(%s)', (cls_id,))
            dropped.append(f"{entry['class_name']}.sample_name")

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "apply",
        "owner_approval_required": True,
        "deprecated_duplicates": per_class,
        "retired_samples_sql_non_null_rows": retired_sql_non_null,
        "dropped_fields": dropped,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Gated script to drop deprecated duplicate sample_name Meta fields on "
            "omics/SequencingRun and omics/AlignmentResult once migrated and explicitly "
            "approved by the owner. Dry-run by default."
        )
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Drop the deprecated duplicate Meta fields (requires --owner-approved and --confirm-drop-deprecated-sample-name).",
    )
    parser.add_argument(
        "--owner-approved",
        action="store_true",
        help="Attest that the repository/database owner explicitly approved dropping the deprecated fields.",
    )
    parser.add_argument(
        "--confirm-drop-deprecated-sample-name",
        action="store_true",
        help="Explicit confirmation flag required together with --owner-approved.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    conn_kwargs = _build_conn_kwargs(os.environ)
    with psycopg.connect(**conn_kwargs) as conn:
        try:
            report = inspect_or_drop_deprecated_sample_name_duplicates(
                conn,
                apply=bool(args.apply),
                owner_approved=bool(args.owner_approved),
                confirmed=bool(args.confirm_drop_deprecated_sample_name),
            )
            if args.apply:
                conn.commit()
            else:
                conn.rollback()
        except Exception:
            conn.rollback()
            raise

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
