"""Records service + /api/v1/records over a real SQLite database with a frozen clock."""

from __future__ import annotations

import json

import pytest
from rhelpers import AFTER_ALL_DST, add_record, err_code, insert_block

from app import timeutil
from app.errors import AppError
from app.services import audit, records
from app.services import settings as settings_service

NOW = "2027-02-01T20:00:00Z"  # Monday 2027-02-01 14:00 in Chicago (CST, UTC-6)


@pytest.fixture(autouse=True)
def _now(freeze):
    return freeze(NOW)


def code_of(exc_info) -> str:
    return exc_info.value.code


def payload(**over):
    base = {
        "date": "2027-01-04",
        "start_time": "09:00",
        "end_time": "10:30",
        "level": "deep",
        "category": "coding",
    }
    return {**base, **over}


# --------------------------------------------------------------------------- creating


def test_fresh_database_has_no_records(conn):
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    assert records.list(conn, "2027-01-01", "2027-03-01") == {"items": []}


def test_manual_record_converts_local_time_and_snapshots_the_weight(conn):
    record = records.create_manual(conn, payload(title="  刷题  ", tags=["dp", "dp", " 图 "], note="备注"))
    assert record["id"].startswith("r_") and len(record["id"]) == 14
    assert record["start_utc"] == "2027-01-04T15:00:00.000000Z"  # CST is UTC-6 in January
    assert record["end_utc"] == "2027-01-04T16:30:00.000000Z"
    assert record["duration_seconds"] == 5400
    assert record["weight_snapshot"] == 1.0
    assert record["raw_seconds"] == 5400 and record["effort_seconds"] == 5400
    assert record["source"] == "manual" and record["timer_id"] is None
    assert record["title"] == "刷题" and record["tags"] == ["dp", "图"]
    assert record["is_class"] is False and record["deleted_at"] is None
    assert [s["seconds"] for s in record["segments"]] == [5400]
    assert record["day_parts"] == [
        {"date": "2027-01-04", "seconds": 5400, "raw_seconds": 5400, "effort_seconds": 5400}
    ]
    assert record["local_start"] == {"date": "2027-01-04", "time": "09:00", "fold": None}
    assert record["local_end"]["time"] == "10:30"
    rows = conn.execute("SELECT * FROM record_segments WHERE record_id = ?", (record["id"],)).fetchall()
    assert len(rows) == 1


def test_summer_time_uses_the_real_offset_not_a_fixed_one(conn):
    record = records.create_manual(conn, payload(date="2026-07-06"))
    assert record["start_utc"] == "2026-07-06T14:00:00.000000Z"  # CDT is UTC-5


def test_creation_is_audited_with_after_json(conn):
    record = records.create_manual(conn, payload(), actor="user")
    rows = audit.recent(conn, entity="record", entity_id=record["id"])
    assert [r["action"] for r in rows] == ["create"]
    assert rows[0]["actor"] == "user" and rows[0]["before"] is None
    assert rows[0]["after"]["duration_seconds"] == 5400
    assert rows[0]["after"]["segments"][0]["start_utc"] == record["start_utc"]


def test_block_link_defaults_category_and_class_flag(conn):
    class_block = insert_block(
        conn, "2027-01-06", "14:00", "17:00", kind="class", title="Python", category="coursework"
    )
    record = records.create_manual(
        conn,
        {
            "date": "2027-01-06",
            "start_time": "14:00",
            "end_time": "15:00",
            "level": "normal",
            "block_id": class_block,
        },
    )
    assert record["category"] == "coursework"
    assert record["is_class"] is True
    assert record["block_id"] == class_block and record["block_title"] == "Python"
    explicit = records.create_manual(
        conn,
        {
            "date": "2027-01-06",
            "start_time": "15:00",
            "end_time": "16:00",
            "level": "low",
            "block_id": class_block,
            "is_class": False,
        },
    )
    assert explicit["is_class"] is False


def test_unlinked_adhoc_work_is_allowed(conn):
    record = records.create_manual(conn, payload(category="interview_soft_skills"))
    assert record["block_id"] is None and record["block_title"] is None


def test_category_is_required_when_nothing_provides_one(conn):
    body = payload()
    del body["category"]
    with pytest.raises(AppError) as exc:
        records.create_manual(conn, body)
    assert code_of(exc) == "category_required"
    flex = insert_block(conn, "2027-01-04", "19:00", "21:00", kind="flex", title="机动", category=None)
    with pytest.raises(AppError) as exc:
        records.create_manual(conn, {**body, "date": "2027-01-04", "block_id": flex})
    assert code_of(exc) == "category_required"


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"category": "gaming"}, "invalid_category"),
        ({"level": "extreme"}, "invalid_level"),
        ({"block_id": "b_missing"}, "block_not_found"),
        ({"output_link": "javascript:alert(1)"}, "invalid_output_link"),
        ({"output_link": "ftp://example.com/x"}, "invalid_output_link"),
        ({"output_link": "https://"}, "invalid_output_link"),
        ({"output_link": "https://exa mple.com"}, "invalid_output_link"),
        ({"date": "2027-13-01"}, "invalid_date"),
        ({"date": "1999-01-01"}, "invalid_date"),
        ({"start_time": "9:00"}, "invalid_time"),
        ({"start_time": None}, "validation_error"),
        ({"tags": [f"t{i}" for i in range(11)]}, "validation_error"),
        ({"tags": ["x" * 31]}, "validation_error"),
        ({"note": "n" * 2001}, "validation_error"),
        ({"overridee": True}, "validation_error"),
    ],
)
def test_invalid_input_is_rejected_with_a_specific_code(conn, override, code):
    with pytest.raises(AppError) as exc:
        records.create_manual(conn, payload(**override))
    assert code_of(exc) == code
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0


def test_http_and_https_links_and_empty_link_are_accepted(conn):
    a = records.create_manual(conn, payload(output_link="https://github.com/o/r/pull/1"))
    b = records.create_manual(conn, payload(start_time="11:00", end_time="12:00", output_link="  "))
    assert a["output_link"] == "https://github.com/o/r/pull/1" and b["output_link"] is None


def test_notes_are_stored_as_plain_text_unchanged(conn):
    record = records.create_manual(conn, payload(note="<script>alert(1)</script> & <b>x</b>"))
    assert record["note"] == "<script>alert(1)</script> & <b>x</b>"


# --------------------------------------------------------------------------- time rules


def test_zero_and_negative_durations_are_rejected(conn):
    with pytest.raises(AppError) as exc:
        records.create_manual(conn, payload(start_time="09:00", end_time="09:00"))
    assert code_of(exc) == "record_invalid_range"
    with pytest.raises(AppError) as exc:
        records.create_manual(conn, payload(end_date="2027-01-03"))  # explicit end_date before the start
    assert code_of(exc) == "record_invalid_range"
    same = {"segments": [{"start_utc": "2027-01-04T15:00:00Z", "end_utc": "2027-01-04T15:00:00Z"}]}
    backwards = {"segments": [{"start_utc": "2027-01-04T16:00:00Z", "end_utc": "2027-01-04T15:00:00Z"}]}
    for seg in (same, backwards):
        with pytest.raises(AppError) as exc:
            records.create_manual(conn, {"level": "deep", "category": "coding", **seg})
        assert code_of(exc) == "record_invalid_range"
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0


def test_a_full_24_hours_needs_an_explicit_end_date(conn):
    record = records.create_manual(
        conn, payload(date="2027-01-04", start_time="00:00", end_time="00:00", end_date="2027-01-05")
    )
    assert record["duration_seconds"] == 86400
    assert [p["date"] for p in record["day_parts"]] == ["2027-01-04"]


def test_future_records_are_rejected_but_the_present_is_fine(conn):
    with pytest.raises(AppError) as exc:
        records.create_manual(conn, payload(date="2027-02-01", start_time="13:00", end_time="15:00"))
    assert code_of(exc) == "future_record"
    with pytest.raises(AppError) as exc:
        records.create_manual(conn, payload(date="2027-02-02", start_time="09:00", end_time="10:00"))
    assert code_of(exc) == "future_record"
    ok = records.create_manual(conn, payload(date="2027-02-01", start_time="13:00", end_time="14:00"))
    assert ok["end_utc"] == "2027-02-01T20:00:00.000000Z"
    within_grace = {
        "level": "low",
        "category": "coding",
        "segments": [{"start_utc": "2027-02-01T20:00:00Z", "end_utc": "2027-02-01T20:01:00Z"}],
    }
    assert records.create_manual(conn, within_grace)["duration_seconds"] == 60
    beyond = {
        **within_grace,
        "segments": [{"start_utc": "2027-02-01T20:01:00Z", "end_utc": "2027-02-01T20:01:01Z"}],
    }
    with pytest.raises(AppError) as exc:
        records.create_manual(conn, beyond)
    assert code_of(exc) == "future_record"


def test_cross_midnight_input_is_split_by_local_date(conn):
    record = records.create_manual(conn, payload(date="2027-01-04", start_time="23:00", end_time="01:00"))
    assert record["duration_seconds"] == 7200
    assert record["day_parts"] == [
        {"date": "2027-01-04", "seconds": 3600, "raw_seconds": 3600, "effort_seconds": 3600},
        {"date": "2027-01-05", "seconds": 3600, "raw_seconds": 3600, "effort_seconds": 3600},
    ]
    explicit = records.create_manual(
        conn,
        payload(
            date="2027-01-10", start_time="22:30", end_time="00:30", end_date="2027-01-11", level="normal"
        ),
    )
    assert [p["seconds"] for p in explicit["day_parts"]] == [5400, 1800]
    assert explicit["effort_seconds"] == 3600


def test_fall_back_day_is_25_hours_long(conn):
    with timeutil.freeze(AFTER_ALL_DST):
        full = records.create_manual(
            conn,
            payload(
                date="2026-11-01", start_time="00:00", end_time="00:00", end_date="2026-11-02", level="low"
            ),
        )
    assert full["duration_seconds"] == 25 * 3600
    assert full["day_parts"] == [
        {
            "date": "2026-11-01",
            "seconds": 25 * 3600,
            "raw_seconds": 25 * 3600,
            "effort_seconds": 25 * 3600 * 0.25,
        }
    ]


def test_records_spanning_the_fall_back_change(conn):
    with timeutil.freeze(AFTER_ALL_DST):
        before = records.create_manual(
            conn, payload(date="2026-10-30", start_time="22:00", end_time="02:00", category="review")
        )
        crossing = records.create_manual(
            conn,
            payload(
                date="2026-10-31",
                start_time="22:00",
                end_time="02:00",
                end_date="2026-11-01",
                category="review",
            ),
        )
    assert before["duration_seconds"] == 4 * 3600
    assert [p["date"] for p in before["day_parts"]] == ["2026-10-30", "2026-10-31"]
    assert (
        crossing["duration_seconds"] == 5 * 3600
    )  # the clock repeats 01:00-02:00, so 22:00 -> 02:00 is 5 real hours
    assert [(p["date"], p["seconds"]) for p in crossing["day_parts"]] == [
        ("2026-10-31", 2 * 3600),
        ("2026-11-01", 3 * 3600),
    ]


def test_spring_forward_day_is_23_hours_long(conn):
    with timeutil.freeze(AFTER_ALL_DST):
        full = records.create_manual(
            conn, payload(date="2027-03-14", start_time="00:00", end_time="00:00", end_date="2027-03-15")
        )
    assert full["duration_seconds"] == 23 * 3600
    assert [(p["date"], p["seconds"]) for p in full["day_parts"]] == [("2027-03-14", 23 * 3600)]


def test_records_spanning_the_spring_forward_gap(conn):
    with timeutil.freeze(AFTER_ALL_DST):
        across_gap = records.create_manual(
            conn, payload(date="2027-03-14", start_time="01:00", end_time="04:00", category="review")
        )
        overnight = records.create_manual(
            conn,
            payload(date="2027-03-13", start_time="22:00", end_time="01:00", category="review", level="low"),
        )
    assert (
        across_gap["duration_seconds"] == 2 * 3600
    )  # 01:59 is followed by 03:00: 01:00 -> 04:00 is 2 real hours
    assert overnight["duration_seconds"] == 3 * 3600
    assert [(p["date"], p["seconds"]) for p in overnight["day_parts"]] == [
        ("2027-03-13", 2 * 3600),
        ("2027-03-14", 3600),
    ]


def test_nonexistent_local_time_is_rejected_even_with_a_fold(conn):
    with timeutil.freeze(AFTER_ALL_DST):
        for fold in (None, 0, 1):
            for field in ("start_time", "end_time"):
                body = payload(date="2027-03-14", start_time="01:00", end_time="04:00", fold=fold)
                body[field] = "02:30"
                with pytest.raises(AppError) as exc:
                    records.create_manual(conn, body)
                assert code_of(exc) == "nonexistent_local_time", (fold, field)
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0


def test_ambiguous_local_time_needs_an_explicit_fold(conn):
    with timeutil.freeze(AFTER_ALL_DST):
        for field in ("start_time", "end_time"):
            body = payload(date="2026-11-01", start_time="00:30", end_time="02:30")
            body[field] = "01:30"
            with pytest.raises(AppError) as exc:
                records.create_manual(conn, body)
            assert code_of(exc) == "ambiguous_local_time", field
            assert exc.value.details["first_utc"] == "2026-11-01T06:30:00.000000Z"
            assert exc.value.details["second_utc"] == "2026-11-01T07:30:00.000000Z"
        first = records.create_manual(
            conn, payload(date="2026-11-01", start_time="01:30", end_time="02:30", fold=0, category="review")
        )
        assert first["start_utc"] == "2026-11-01T06:30:00.000000Z" and first["duration_seconds"] == 7200
        assert first["local_start"] == {"date": "2026-11-01", "time": "01:30", "fold": 0}
        second = records.create_manual(
            conn, payload(date="2026-11-01", start_time="02:30", end_time="03:30", category="review")
        )
        assert second["duration_seconds"] == 3600
        with pytest.raises(AppError):  # 01:30 fold 0 overlaps `first`
            records.create_manual(
                conn, payload(date="2026-11-01", start_time="01:00", end_time="02:00", fold=0)
            )


def test_fold_one_applies_to_start_and_end_unless_end_fold_overrides(conn):
    with timeutil.freeze(AFTER_ALL_DST):
        both = records.create_manual(
            conn, payload(date="2026-11-01", start_time="00:30", end_time="01:30", fold=1, category="review")
        )
    assert both["duration_seconds"] == 2 * 3600  # 00:30 CDT -> the second 01:30 (CST)
    assert both["local_end"] == {"date": "2026-11-01", "time": "01:30", "fold": 1}


def test_mixed_fold_and_end_fold(conn):
    with timeutil.freeze(AFTER_ALL_DST):
        mixed = records.create_manual(
            conn,
            payload(
                date="2026-11-01",
                start_time="01:30",
                end_time="01:10",
                end_date="2026-11-01",
                fold=0,
                end_fold=1,
            ),
        )
    assert mixed["duration_seconds"] == 40 * 60  # first 01:30 -> second 01:10
    assert mixed["local_start"]["fold"] == 0 and mixed["local_end"]["fold"] == 1


def test_explicit_utc_segments_with_a_pause(conn):
    record = records.create_manual(
        conn,
        {
            "level": "normal",
            "category": "coding",
            "segments": [
                {"start_utc": "2027-01-04T16:00:00Z", "end_utc": "2027-01-04T16:30:00Z"},
                {"start_utc": "2027-01-04T15:00:00-00:00", "end_utc": "2027-01-04T15:10:00+00:00"},
            ],
        },
    )
    assert record["duration_seconds"] == 2400
    assert (
        record["start_utc"] == "2027-01-04T15:00:00.000000Z"
        and record["end_utc"] == "2027-01-04T16:30:00.000000Z"
    )
    assert [s["seconds"] for s in record["segments"]] == [600, 1800]
    assert record["effort_seconds"] == 1200
    with pytest.raises(AppError) as exc:
        records.create_manual(
            conn,
            {
                "level": "deep",
                "category": "coding",
                "segments": [
                    {"start_utc": "2027-01-05T15:00:00Z", "end_utc": "2027-01-05T16:00:00Z"},
                    {"start_utc": "2027-01-05T15:30:00Z", "end_utc": "2027-01-05T16:30:00Z"},
                ],
            },
        )
    assert code_of(exc) == "segments_overlap"
    with pytest.raises(AppError) as exc:
        records.create_manual(
            conn,
            {
                "level": "deep",
                "category": "coding",
                "segments": [{"start_utc": "not a time", "end_utc": "2027-01-05T16:00:00Z"}],
            },
        )
    assert code_of(exc) == "invalid_timestamp"
    with pytest.raises(AppError):  # naive timestamps carry no zone: never guessed
        records.create_manual(
            conn,
            {
                "level": "deep",
                "category": "coding",
                "segments": [{"start_utc": "2027-01-05T15:00:00", "end_utc": "2027-01-05T16:00:00"}],
            },
        )


def test_time_input_modes_cannot_be_mixed(conn):
    seg = [{"start_utc": "2027-01-04T15:00:00Z", "end_utc": "2027-01-04T16:00:00Z"}]
    for body in (
        payload(segments=seg),
        {"level": "deep", "category": "coding"},
        {"level": "deep", "category": "coding", "date": "2027-01-04", "start_time": "09:00"},
    ):
        with pytest.raises(AppError) as exc:
            records.create_manual(conn, body)
        assert code_of(exc) == "validation_error"


# --------------------------------------------------------------------------- overlap


def test_overlapping_records_are_rejected_with_the_conflicts(conn):
    first = add_record(conn, "2027-01-04", "09:00", "10:30", title="A")
    for start, end in [("10:00", "11:00"), ("08:00", "09:01"), ("09:30", "10:00"), ("08:00", "12:00")]:
        with pytest.raises(AppError) as exc:
            add_record(conn, "2027-01-04", start, end)
        assert code_of(exc) == "record_overlap" and exc.value.status == 409
        (conflict,) = exc.value.details["conflicts"]
        assert conflict["id"] == first["id"] and conflict["title"] == "A"
        assert conflict["local_start"]["time"] == "09:00" and conflict["local_end"]["time"] == "10:30"
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1


def test_adjacent_records_are_not_overlapping(conn):
    add_record(conn, "2027-01-04", "10:00", "11:00")
    add_record(conn, "2027-01-04", "09:00", "10:00")
    add_record(conn, "2027-01-04", "11:00", "12:00")
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 3


def test_overlap_lists_every_conflicting_record_and_uses_the_pause_gaps(conn):
    a = add_record(conn, "2027-01-04", "09:00", "10:00")
    b = add_record(conn, "2027-01-04", "11:00", "12:00")
    with pytest.raises(AppError) as exc:
        add_record(conn, "2027-01-04", "09:30", "11:30")
    assert {c["id"] for c in exc.value.details["conflicts"]} == {a["id"], b["id"]}
    # a record with a pause leaves room inside its own span
    paused = records.create_manual(
        conn,
        {
            "level": "deep",
            "category": "coding",
            "segments": [
                {"start_utc": "2027-01-05T15:00:00Z", "end_utc": "2027-01-05T15:30:00Z"},
                {"start_utc": "2027-01-05T16:30:00Z", "end_utc": "2027-01-05T17:00:00Z"},
            ],
        },
    )
    inside_pause = add_record(conn, "2027-01-05", "09:30", "10:30")
    assert inside_pause["duration_seconds"] == 3600 and paused["duration_seconds"] == 3600


def test_overlap_across_midnight_is_detected(conn):
    add_record(conn, "2027-01-04", "23:00", "01:00")
    with pytest.raises(AppError) as exc:
        add_record(conn, "2027-01-05", "00:30", "02:00")
    assert code_of(exc) == "record_overlap"


def test_deleted_records_do_not_block_overlapping_ones(conn):
    old = add_record(conn, "2027-01-04", "09:00", "10:00")
    records.delete(conn, old["id"], confirm=True)
    replacement = add_record(conn, "2027-01-04", "09:15", "10:15")
    assert replacement["id"] != old["id"]


def test_editing_a_record_revalidates_overlap_but_ignores_itself(conn):
    a = add_record(conn, "2027-01-04", "09:00", "10:00")
    b = add_record(conn, "2027-01-04", "10:30", "11:30")
    moved = records.update(conn, a["id"], {"date": "2027-01-04", "start_time": "09:10", "end_time": "10:20"})
    assert moved["start_utc"] == "2027-01-04T15:10:00.000000Z"
    with pytest.raises(AppError) as exc:
        records.update(conn, a["id"], {"date": "2027-01-04", "start_time": "09:10", "end_time": "10:40"})
    assert code_of(exc) == "record_overlap"
    assert exc.value.details["conflicts"][0]["id"] == b["id"]
    assert (
        records.get(conn, a["id"])["end_utc"] == "2027-01-04T16:20:00.000000Z"
    )  # unchanged after the rejection


def test_editing_into_the_future_or_to_zero_length_is_rejected(conn):
    a = add_record(conn, "2027-01-04", "09:00", "10:00")
    with pytest.raises(AppError) as exc:
        records.update(conn, a["id"], {"date": "2027-02-01", "start_time": "13:00", "end_time": "15:00"})
    assert code_of(exc) == "future_record"
    with pytest.raises(AppError) as exc:
        records.update(conn, a["id"], {"date": "2027-01-04", "start_time": "09:00", "end_time": "09:00"})
    assert code_of(exc) == "record_invalid_range"


# --------------------------------------------------------------------------- update semantics


def test_patch_changes_only_the_given_fields_and_is_audited(conn):
    rec = add_record(conn, "2027-01-04", "09:00", "10:00", title="旧", note="n", tags=["a"])
    updated = records.update(
        conn, rec["id"], {"title": "新", "output_link": "https://x.dev/y", "tags": ["b", "c"]}
    )
    assert updated["title"] == "新" and updated["note"] == "n" and updated["tags"] == ["b", "c"]
    assert updated["start_utc"] == rec["start_utc"] and updated["duration_seconds"] == 3600
    assert updated["output_link"] == "https://x.dev/y" and updated["updated_at"] >= rec["updated_at"]
    rows = audit.recent(conn, entity="record", entity_id=rec["id"])
    assert [r["action"] for r in rows] == ["update", "create"]
    assert rows[0]["before"]["title"] == "旧" and rows[0]["after"]["title"] == "新"
    cleared = records.update(conn, rec["id"], {"note": None, "title": "", "block_id": None})
    assert cleared["note"] is None and cleared["title"] is None


def test_patch_with_no_effective_change_writes_nothing(conn):
    rec = add_record(conn, "2027-01-04", "09:00", "10:00", title="x")
    before = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    same = records.update(conn, rec["id"], {"title": "x", "level": "deep", "category": "coding"})
    assert same["updated_at"] == rec["updated_at"]
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == before


def test_patch_rejects_explicit_nulls_for_required_fields(conn):
    rec = add_record(conn, "2027-01-04", "09:00", "10:00")
    for body in ({"category": None}, {"level": None}, {"tags": None}, {"segments": None}):
        with pytest.raises(AppError) as exc:
            records.update(conn, rec["id"], body)
        assert code_of(exc) == "validation_error", body


def test_changing_the_level_takes_the_current_weight_and_an_unchanged_level_keeps_its_snapshot(conn):
    rec = add_record(conn, "2027-01-04", "09:00", "10:00", level="normal")
    assert rec["weight_snapshot"] == 0.5
    settings_service.set(
        conn,
        "effort_levels",
        {
            **settings_service.effort_levels(conn),
            "normal": {"label": "普通", "weight": 0.6},
            "deep": {"label": "深", "weight": 0.9},
        },
    )
    kept = records.update(conn, rec["id"], {"title": "x", "level": "normal"})
    assert kept["weight_snapshot"] == 0.5 and kept["effort_seconds"] == 1800
    switched = records.update(conn, rec["id"], {"level": "deep"})
    assert switched["weight_snapshot"] == 0.9 and switched["effort_seconds"] == pytest.approx(3240)
    back = records.update(conn, rec["id"], {"level": "normal"})
    assert back["weight_snapshot"] == 0.6  # re-snapshotted to the weight in force NOW


def test_changing_times_keeps_the_weight_snapshot(conn):
    rec = add_record(conn, "2027-01-04", "09:00", "10:00", level="deep")
    settings_service.set(
        conn,
        "effort_levels",
        {**settings_service.effort_levels(conn), "deep": {"label": "深", "weight": 0.5}},
    )
    moved = records.update(
        conn, rec["id"], {"date": "2027-01-04", "start_time": "09:00", "end_time": "11:00"}
    )
    assert (
        moved["weight_snapshot"] == 1.0
        and moved["duration_seconds"] == 7200
        and moved["effort_seconds"] == 7200
    )


def test_replacing_times_replaces_the_segments(conn):
    rec = records.create_manual(
        conn,
        {
            "level": "deep",
            "category": "coding",
            "segments": [
                {"start_utc": "2027-01-04T15:00:00Z", "end_utc": "2027-01-04T15:30:00Z"},
                {"start_utc": "2027-01-04T16:00:00Z", "end_utc": "2027-01-04T16:30:00Z"},
            ],
        },
    )
    assert rec["duration_seconds"] == 3600 and len(rec["segments"]) == 2
    single = records.update(
        conn, rec["id"], {"date": "2027-01-04", "start_time": "09:00", "end_time": "10:30"}
    )
    assert single["duration_seconds"] == 5400 and len(single["segments"]) == 1
    assert (
        conn.execute("SELECT COUNT(*) FROM record_segments WHERE record_id = ?", (rec["id"],)).fetchone()[0]
        == 1
    )


def test_editing_and_deleting_unknown_or_deleted_records_is_a_404(conn):
    with pytest.raises(AppError) as exc:
        records.update(conn, "r_nope", {"title": "x"})
    assert code_of(exc) == "record_not_found" and exc.value.status == 404
    rec = add_record(conn, "2027-01-04", "09:00", "10:00")
    records.delete(conn, rec["id"], confirm=True)
    for action in (
        lambda: records.update(conn, rec["id"], {"title": "x"}),
        lambda: records.delete(conn, rec["id"], confirm=True),
        lambda: records.get(conn, rec["id"]),
    ):
        with pytest.raises(AppError) as exc:
            action()
        assert code_of(exc) == "record_not_found"
    assert records.get(conn, rec["id"], include_deleted=True)["deleted_at"] is not None


# --------------------------------------------------------------------------- delete and audit


def test_delete_requires_confirmation_and_is_soft_and_audited(conn):
    rec = add_record(conn, "2027-01-04", "09:00", "10:00", title="将被删")
    for confirm in (False, None, "yes", 1):
        with pytest.raises(AppError) as exc:
            records.delete(conn, rec["id"], confirm=confirm)
        assert code_of(exc) == "confirm_required"
    assert records.get(conn, rec["id"])["deleted_at"] is None
    deleted = records.delete(conn, rec["id"], confirm=True)
    assert deleted["deleted_at"] is not None
    row = conn.execute("SELECT deleted_at FROM records WHERE id = ?", (rec["id"],)).fetchone()
    assert row["deleted_at"] == deleted["deleted_at"]  # the row survives
    assert (
        conn.execute("SELECT COUNT(*) FROM record_segments WHERE record_id = ?", (rec["id"],)).fetchone()[0]
        == 1
    )
    assert records.list(conn, "2027-01-04", "2027-01-04")["items"] == []
    trail = records.audit_trail(conn, rec["id"])["items"]
    assert [r["action"] for r in trail] == ["delete", "create"]
    assert (
        trail[0]["before"]["deleted_at"] is None and trail[0]["after"]["deleted_at"] == deleted["deleted_at"]
    )
    assert trail[0]["before"]["title"] == "将被删"


def test_audit_trail_of_unknown_record_is_404(conn):
    with pytest.raises(AppError) as exc:
        records.audit_trail(conn, "r_missing")
    assert code_of(exc) == "record_not_found"


def test_plan_changes_never_touch_records(conn):
    block = insert_block(conn, "2027-01-04", "09:00", "10:30", title="A")
    rec = records.create_manual(
        conn,
        {
            "date": "2027-01-04",
            "start_time": "09:00",
            "end_time": "10:30",
            "level": "deep",
            "block_id": block,
        },
    )
    snapshot = conn.execute("SELECT * FROM records WHERE id = ?", (rec["id"],)).fetchone()
    conn.execute(
        "UPDATE plan_blocks SET status = 'cancelled', title = 'changed', start_time = '14:00', end_time = '15:00' WHERE id = ?",
        (block,),
    )
    assert tuple(conn.execute("SELECT * FROM records WHERE id = ?", (rec["id"],)).fetchone()) == tuple(
        snapshot
    )
    after = records.get(conn, rec["id"])
    assert (
        after["block_id"] == block
        and after["effort_seconds"] == 5400
        and after["local_start"]["time"] == "09:00"
    )
    conn.execute(
        "DELETE FROM plan_blocks WHERE id = ?", (block,)
    )  # backstop: ON DELETE SET NULL, never a cascade
    survived = records.get(conn, rec["id"])
    assert survived["block_id"] is None and survived["duration_seconds"] == 5400


# --------------------------------------------------------------------------- listing


def test_list_by_date_range_block_and_default_window(conn):
    block = insert_block(conn, "2027-01-04", "09:00", "10:30")
    a = records.create_manual(conn, payload(block_id=block))
    b = add_record(conn, "2027-01-05", "23:00", "01:00")
    c = add_record(conn, "2027-01-20", "09:00", "10:00")
    ids = lambda **kw: [r["id"] for r in records.list(conn, **kw)["items"]]  # noqa: E731
    assert ids(start="2027-01-04", end="2027-01-04") == [a["id"]]
    assert ids(start="2027-01-05", end="2027-01-05") == [b["id"]]
    assert ids(start="2027-01-06", end="2027-01-06") == [b["id"]]  # the after-midnight part
    assert ids(start="2027-01-04", end="2027-01-31") == [a["id"], b["id"], c["id"]]
    assert ids(block_id=block) == [a["id"]]
    assert ids() == [a["id"], b["id"], c["id"]]  # default window: the last 30 days up to 2027-02-01
    with pytest.raises(AppError) as exc:
        records.list(conn, start="2027-01-04")
    assert code_of(exc) == "invalid_range"
    with pytest.raises(AppError) as exc:
        records.list(conn, start="2025-01-01", end="2027-01-01")
    assert code_of(exc) == "range_too_large"


# --------------------------------------------------------------------------- HTTP API


def test_api_create_list_patch_delete_and_audit(client, conn):
    created = client.post("/api/v1/records", json=payload(title="API", note="n"))
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["duration_seconds"] == 5400 and body["day_parts"][0]["date"] == "2027-01-04"
    rid = body["id"]

    listed = client.get("/api/v1/records", params={"start": "2027-01-04", "end": "2027-01-04"}).json()
    assert [r["id"] for r in listed["items"]] == [rid]
    assert client.get(f"/api/v1/records/{rid}").json()["title"] == "API"

    patched = client.patch(f"/api/v1/records/{rid}", json={"level": "low", "note": None})
    assert (
        patched.status_code == 200
        and patched.json()["weight_snapshot"] == 0.25
        and patched.json()["note"] is None
    )

    refused = client.request("DELETE", f"/api/v1/records/{rid}", json={"confirm": False})
    assert refused.status_code == 422 and err_code(refused) == "confirm_required"
    assert client.delete(f"/api/v1/records/{rid}").status_code == 422
    deleted = client.request("DELETE", f"/api/v1/records/{rid}", json={"confirm": True})
    assert deleted.status_code == 200 and deleted.json()["deleted_at"]
    assert client.get(f"/api/v1/records/{rid}").status_code == 404

    trail = client.get(f"/api/v1/records/{rid}/audit").json()["items"]
    assert [r["action"] for r in trail] == ["delete", "update", "create"]
    assert {r["actor"] for r in trail} == {"user"}
    assert [
        r["action"]
        for r in client.get("/api/v1/audit", params={"entity": "record", "entity_id": rid}).json()["items"]
    ] == ["delete", "update", "create"]


def test_api_delete_with_query_confirm(client):
    rid = client.post("/api/v1/records", json=payload()).json()["id"]
    assert client.delete(f"/api/v1/records/{rid}", params={"confirm": "true"}).status_code == 200


def test_api_errors_use_the_uniform_shape(client):
    client.post("/api/v1/records", json=payload())
    overlap = client.post("/api/v1/records", json=payload(start_time="10:00", end_time="11:00"))
    assert overlap.status_code == 409
    error = overlap.json()["error"]
    assert error["code"] == "record_overlap" and error["hint"] and "重叠" in error["message"]
    assert error["details"]["conflicts"][0]["local_start"]["time"] == "09:00"

    future = client.post("/api/v1/records", json=payload(date="2027-02-02"))
    assert future.status_code == 422 and err_code(future) == "future_record"
    bad = client.post("/api/v1/records", json=payload(category="nope"))
    assert bad.status_code == 422 and err_code(bad) == "invalid_category"
    extra = client.post("/api/v1/records", json=payload(weight_snapshot=99))
    assert extra.status_code == 422 and err_code(extra) == "validation_error"
    ambiguous = client.post(
        "/api/v1/records", json=payload(date="2026-11-01", start_time="01:30", end_time="03:00")
    )
    assert ambiguous.status_code == 422 and err_code(ambiguous) == "ambiguous_local_time"
    assert client.get("/api/v1/records/r_missing").status_code == 404


def test_api_records_are_browser_only(client, token_client, anon_client):
    rid = client.post("/api/v1/records", json=payload()).json()["id"]
    checks = [
        ("GET", "/api/v1/records", None),
        ("POST", "/api/v1/records", payload(start_time="12:00", end_time="13:00")),
        ("PATCH", f"/api/v1/records/{rid}", {"title": "x"}),
        ("DELETE", f"/api/v1/records/{rid}", {"confirm": True}),
        ("GET", f"/api/v1/records/{rid}/audit", None),
    ]
    for method, url, body in checks:
        response = token_client.request(method, url, json=body)
        assert response.status_code == 403 and err_code(response) == "token_scope", (method, url)
        anonymous = anon_client.request(method, url, json=body)
        assert anonymous.status_code in (401, 403), (method, url)
    assert client.get(f"/api/v1/records/{rid}").json()["deleted_at"] is None
    assert json.dumps(client.get("/api/v1/records").json())  # still intact
