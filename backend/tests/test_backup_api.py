"""/api/v1/backup over the real app: browser-only scope, download, inspect, restore, listing and secrets hygiene."""

from __future__ import annotations

import json
import os
import re
from typing import Any

import pytest
from conftest import make_client
from test_backup_data import NOW, make_db, raw_tables, seed_all

from app import security, timeutil
from app.main import create_app
from app.services import backup as svc

BASE = "/api/v1/backup"


@pytest.fixture(autouse=True)
def _clock_after_the_seeded_history():
    """seed_all() dates its records in January 2027; a restore refuses records that end in the future."""
    with timeutil.freeze("2027-01-07T09:00:00.000000Z"):
        yield


def error(response) -> dict:
    return response.json()["error"]


@pytest.fixture
def seeded_conn(conn):
    seed_all(conn)
    return conn


def export_json(client) -> dict[str, Any]:
    response = client.get(f"{BASE}/export")
    assert response.status_code == 200, response.text
    return response.json()


# --------------------------------------------------------------------------- export


def test_export_downloads_a_named_json_file(client, seeded_conn, freeze):
    freeze(NOW)  # 12:00 in Chicago
    response = client.get(f"{BASE}/export")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="learning-os-backup-20270106-120000.json"'
    )
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "x-learning-os-redacted" not in response.headers
    backup = response.json()
    assert backup["format"] == "learning-os-backup" and backup["exported_at"] == NOW
    assert backup["counts"]["records"] == 5
    assert backup["checksum"] == svc.compute_checksum(backup["tables"])
    assert backup["tables"] == raw_tables(seeded_conn)


def test_export_filename_follows_the_local_timezone_and_daylight_saving(client, conn, freeze):
    freeze("2027-07-04T04:59:59.000000Z")  # 23:59:59 CDT (UTC-5) on July 3
    assert (
        'filename="learning-os-backup-20270703-235959.json"'
        in client.get(f"{BASE}/export").headers["content-disposition"]
    )
    freeze("2027-01-04T05:59:59.000000Z")  # 23:59:59 CST (UTC-6) on Jan 3
    assert (
        'filename="learning-os-backup-20270103-235959.json"'
        in client.get(f"{BASE}/export").headers["content-disposition"]
    )


def test_export_contains_no_secrets(app, cfg, client, seeded_conn, monkeypatch):
    monkeypatch.setenv("LEARNING_OS_TEST_ENV_SECRET", "env-secret-marker-9f3a1c77")
    old_token = security.read_token(cfg)
    rotated = client.post(
        "/api/v1/settings/api-token/rotate"
    )  # real rotation: writes an audit row, returns the token once
    assert rotated.status_code == 200
    new_token = rotated.json()["token"]
    secret = cfg.secret_path.read_text().strip()
    csrf = client.headers["X-CSRF-Token"]
    seeded_conn.execute(
        "INSERT INTO settings(key, value_json, updated_at) VALUES ('api_token', ?, ?), ('server_secret', ?, ?)",
        (json.dumps(new_token), NOW, json.dumps(secret), NOW),
    )

    response = client.get(f"{BASE}/export")
    text = response.text
    for forbidden in (old_token, new_token, secret, csrf, "env-secret-marker-9f3a1c77"):
        assert forbidden and forbidden not in text
    for word in ("Authorization", "Bearer", "server_secret", "lo_csrf", "X-CSRF-Token"):
        assert word not in text, word
    backup = response.json()
    assert {r["key"] for r in backup["tables"]["settings"]} == {
        "timezone", "effort_levels", "plan", "course_range", "goals", "timer_stale_minutes",
    }  # fmt: skip
    rotation = [r for r in backup["tables"]["audit_log"] if r["entity"] == "token"]
    assert len(rotation) == 2 and all(new_token not in json.dumps(r) for r in rotation)
    assert "set-cookie" not in response.headers


def test_export_scrubs_a_token_that_was_pasted_into_user_text(client, cfg, seeded_conn):
    token = security.read_token(cfg)
    seeded_conn.execute("UPDATE plan_blocks SET note = ? WHERE id = 'b_20270104_mon_A'", (f"Bearer {token}",))
    response = client.get(f"{BASE}/export")
    assert token not in response.text and svc.REDACTED in response.text
    assert response.headers["x-learning-os-redacted"] == "1"
    assert svc.inspect_backup(response.json())["counts"]["plan_blocks"] == 5


def test_export_of_a_fresh_install_is_empty_not_fabricated(client):
    backup = export_json(client)
    assert all(n == 0 for n in backup["counts"].values())
    assert svc.inspect_backup(backup)["warnings"] == []


# --------------------------------------------------------------------------- scopes


ROUTES = [
    ("get", f"{BASE}/export", None),
    ("post", f"{BASE}/inspect", {"format": "x"}),
    ("post", f"{BASE}/restore", {"backup": {}, "confirm": True}),
    ("get", f"{BASE}/list", None),
]


@pytest.mark.parametrize(("method", "url", "body"), ROUTES)
def test_token_client_is_forbidden_on_every_backup_route(token_client, seeded_conn, method, url, body):
    response = getattr(token_client, method)(url, **({"json": body} if body is not None else {}))
    assert response.status_code == 403 and error(response)["code"] == "token_scope"
    assert "格式" not in response.text and "tables" not in response.text  # no data leaks with the refusal


@pytest.mark.parametrize(("method", "url", "body"), ROUTES)
def test_wrong_token_and_anonymous_requests_are_rejected(anon_client, app, cfg, method, url, body):
    kwargs = {"json": body} if body is not None else {}
    assert getattr(anon_client, method)(url, **kwargs).status_code in (401, 403)
    bad = getattr(anon_client, method)(url, headers={"Authorization": "Bearer nope"}, **kwargs)
    assert bad.status_code == 401 and error(bad)["code"] == "invalid_token"


def test_foreign_origin_and_missing_csrf_are_rejected(client, seeded_conn):
    foreign = client.get(f"{BASE}/export", headers={"Origin": "http://evil.example"})
    assert foreign.status_code == 403 and error(foreign)["code"] == "origin_rejected"
    body = {"backup": export_json(client), "confirm": True}
    no_csrf = client.post(f"{BASE}/restore", json=body, headers={"X-CSRF-Token": ""})
    assert no_csrf.status_code == 403 and error(no_csrf)["code"] == "csrf_failed"
    assert not os.path.exists(client.app.state.cfg.backups_dir)


def test_a_token_cannot_slip_a_restore_through_with_confirm(token_client, client, seeded_conn, cfg):
    backup = export_json(client)
    seeded_conn.execute("DELETE FROM day_logs")
    before = raw_tables(seeded_conn, only_allowed_settings=False)
    response = token_client.post(f"{BASE}/restore", json={"backup": backup, "confirm": True})
    assert response.status_code == 403
    assert raw_tables(seeded_conn, only_allowed_settings=False) == before
    assert not cfg.backups_dir.exists()


# --------------------------------------------------------------------------- inspect


def test_inspect_returns_a_summary(client, seeded_conn):
    backup = export_json(client)
    response = client.post(f"{BASE}/inspect", json=backup)
    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary["counts"] == backup["counts"] and summary["records_count"] == 4
    assert summary["plan_version_range"] == {"min": 1, "max": 4}
    assert summary["record_date_range"] == {"start": "2027-01-04", "end": "2027-01-06"}
    assert summary["timezone"] == "America/Chicago" and summary["exported_at"] == backup["exported_at"]
    assert isinstance(summary["warnings"], list) and summary["warnings"]


def test_inspect_does_not_modify_the_live_database(client, seeded_conn):
    backup = export_json(client)
    before = raw_tables(seeded_conn, only_allowed_settings=False)
    assert client.post(f"{BASE}/inspect", json=backup).status_code == 200
    assert raw_tables(seeded_conn, only_allowed_settings=False) == before


def test_inspect_malformed_backup_is_422_with_a_chinese_explanation(client, seeded_conn):
    backup = export_json(client)
    backup["tables"]["records"][0]["title"] = "edited by hand"
    response = client.post(f"{BASE}/inspect", json=backup)
    assert response.status_code == 422
    err = error(response)
    assert err["code"] == "invalid_backup" and "校验和不匹配" in err["message"]
    assert re.search(r"[\u4e00-\u9fff]", err["message"]) and "导出" in err["hint"]
    assert err["details"]["problems"] and err["details"]["problem_count"] == 1


def test_inspect_rejects_non_backup_json_and_broken_json(client):
    listing = client.post(f"{BASE}/inspect", json=[1, 2, 3])
    assert listing.status_code == 422 and error(listing)["code"] == "invalid_backup"
    wrong = client.post(f"{BASE}/inspect", json={"hello": "world"})
    assert wrong.status_code == 422 and "这不是 Learning OS 的备份文件" in error(wrong)["message"]
    broken = client.post(
        f"{BASE}/inspect", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert broken.status_code == 422 and error(broken)["code"] == "validation_error"
    assert "JSON" in error(broken)["message"]


def test_inspect_body_over_five_megabytes_is_413(client):
    huge = b'{"padding":"' + b"x" * (5 * 1024 * 1024 + 16) + b'"}'
    response = client.post(f"{BASE}/inspect", content=huge, headers={"Content-Type": "application/json"})
    assert response.status_code == 413 and error(response)["code"] == "payload_too_large"


# --------------------------------------------------------------------------- restore


def test_restore_requires_confirm_true(client, seeded_conn, cfg):
    backup = export_json(client)
    before = raw_tables(seeded_conn, only_allowed_settings=False)
    for body in ({"backup": backup}, {"backup": backup, "confirm": False}):
        response = client.post(f"{BASE}/restore", json=body)
        assert response.status_code == 400 and error(response)["code"] == "confirmation_required"
    for bad in ("true", "yes", 1, None):
        response = client.post(f"{BASE}/restore", json={"backup": backup, "confirm": bad})
        assert response.status_code == 422 and error(response)["code"] == "validation_error"
    unknown = client.post(f"{BASE}/restore", json={"backup": backup, "confirm": True, "force": True})
    assert unknown.status_code == 422
    assert raw_tables(seeded_conn, only_allowed_settings=False) == before
    assert not cfg.backups_dir.exists()


def test_restore_replaces_data_backs_up_first_and_bumps_the_plan_version(client, seeded_conn, cfg, freeze):
    freeze(NOW)
    backup = export_json(client)
    seeded_conn.execute("DELETE FROM record_segments")
    seeded_conn.execute("DELETE FROM timers")  # timer_segments cascade; records reference no timer rows by FK
    seeded_conn.execute("DELETE FROM records")
    seeded_conn.execute("DELETE FROM day_logs")
    emptied = raw_tables(seeded_conn)
    assert emptied["records"] == []

    freeze("2027-01-07T09:00:00.000000Z")
    response = client.post(f"{BASE}/restore", json={"backup": backup, "confirm": True})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["restored"] is True and result["counts"] == backup["counts"]
    assert result["plan_version"] == 5 and result["exported_at"] == NOW
    assert result["pre_restore_backup"] == "pre-restore-20270107T090000Z.json"

    snapshot = json.loads((cfg.backups_dir / result["pre_restore_backup"]).read_text(encoding="utf-8"))
    assert snapshot["counts"]["records"] == 0 and snapshot["tables"] == emptied  # the state that was replaced

    live = raw_tables(seeded_conn)
    assert live["records"] == backup["tables"]["records"] and live["day_logs"] == backup["tables"]["day_logs"]
    assert client.get("/api/v1/session").json()["plan_version"] == 5
    audit = client.get("/api/v1/audit", params={"entity": "backup"}).json()["items"]
    assert (
        audit[0]["action"] == "restore"
        and audit[0]["after"]["pre_restore_backup"] == result["pre_restore_backup"]
    )


def test_restore_of_a_tampered_backup_is_422_and_changes_nothing(client, seeded_conn, cfg):
    backup = export_json(client)
    backup["tables"]["records"][1]["level"] = "deep"
    before = raw_tables(seeded_conn, only_allowed_settings=False)
    response = client.post(f"{BASE}/restore", json={"backup": backup, "confirm": True})
    assert response.status_code == 422 and error(response)["code"] == "invalid_backup"
    assert raw_tables(seeded_conn, only_allowed_settings=False) == before
    assert not cfg.backups_dir.exists()


def test_a_failed_restore_over_http_rolls_back_completely(client, seeded_conn, cfg):
    backup = export_json(client)
    seeded_conn.execute("DELETE FROM day_logs")
    before = raw_tables(seeded_conn, only_allowed_settings=False)
    seeded_conn.execute(
        "CREATE TRIGGER nope BEFORE INSERT ON audit_log BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    response = client.post(f"{BASE}/restore", json={"backup": backup, "confirm": True})
    assert response.status_code == 500 and error(response)["code"] == "restore_failed"
    assert "没有变化" in error(response)["message"]
    assert raw_tables(seeded_conn, only_allowed_settings=False) == before


def test_restore_is_refused_when_the_backup_folder_is_unwritable(client, seeded_conn, cfg):
    backup = export_json(client)
    seeded_conn.execute("DELETE FROM day_logs")
    before = raw_tables(seeded_conn, only_allowed_settings=False)
    cfg.backups_dir.write_text("not a directory")
    response = client.post(f"{BASE}/restore", json={"backup": backup, "confirm": True})
    assert response.status_code == 500 and error(response)["code"] == "pre_restore_backup_failed"
    assert raw_tables(seeded_conn, only_allowed_settings=False) == before


def test_full_round_trip_between_two_apps_with_a_second_export(client, seeded_conn, tmp_path):
    exported = export_json(client)
    cfg2, conn2 = make_db(tmp_path, "second")
    conn2.close()
    app2 = create_app(cfg2)
    with make_client(app2, cfg2, "browser") as client2:
        assert client2.post(f"{BASE}/restore", json={"backup": exported, "confirm": True}).status_code == 200
        again = export_json(client2)
        assert client2.get("/api/v1/session").json()["initialized"] is True

    assert (
        again["schema_migration"] == exported["schema_migration"]
        and again["timezone"] == exported["timezone"]
    )
    for table, rows in exported["tables"].items():
        expected = len(rows) + (1 if table in ("plan_versions", "audit_log") else 0)
        assert len(again["tables"][table]) == expected, table
        assert again["tables"][table][: len(rows)] == rows, table
    assert again["tables"]["plan_versions"][-1]["source"] == "restore"
    assert again["tables"]["audit_log"][-1]["entity"] == "backup"
    assert svc.inspect_backup(again)["plan_version_range"] == {"min": 1, "max": 5}
    assert not any(secret in json.dumps(again) for secret in svc.secret_values(cfg2))


# --------------------------------------------------------------------------- listing


def test_list_is_empty_before_any_backup_exists(client):
    response = client.get(f"{BASE}/list")
    assert response.status_code == 200
    assert response.json()["items"] == [] and response.json()["directory"].endswith("backups")


def test_list_shows_only_regular_files_inside_the_backup_folder(client, seeded_conn, cfg, tmp_path):
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("do not list me")
    cfg.backups_dir.mkdir(parents=True)
    (cfg.backups_dir / "manual.json").write_text("{}")
    (cfg.backups_dir / ".hidden.tmp").write_text("partial")
    (cfg.backups_dir / "nested").mkdir()
    (cfg.backups_dir / "nested" / "deep.json").write_text("{}")
    (cfg.backups_dir / "link.json").symlink_to(outside)
    (cfg.backups_dir / "linkdir").symlink_to(tmp_path, target_is_directory=True)

    items = client.get(f"{BASE}/list").json()["items"]
    assert [i["name"] for i in items] == ["manual.json"]
    assert items[0]["size_bytes"] == 2 and items[0]["kind"] == "other"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", items[0]["modified_at"])


def test_list_includes_pre_restore_backups_newest_first(client, seeded_conn, cfg, freeze):
    backup = export_json(client)
    for stamp in ("2027-01-07T09:00:00.000000Z", "2027-01-07T09:00:05.000000Z"):
        freeze(stamp)
        assert client.post(f"{BASE}/restore", json={"backup": backup, "confirm": True}).status_code == 200
    names = [i["name"] for i in client.get(f"{BASE}/list").json()["items"]]
    assert sorted(names) == ["pre-restore-20270107T090000Z.json", "pre-restore-20270107T090005Z.json"]
    kinds = {i["kind"] for i in client.get(f"{BASE}/list").json()["items"]}
    assert kinds == {"pre-restore"}
    mode = os.stat(cfg.backups_dir / names[0]).st_mode & 0o777
    assert mode == 0o600 and (os.stat(cfg.backups_dir).st_mode & 0o777) == 0o700


def test_openapi_documents_the_four_backup_routes(client):
    spec = client.get("/api/openapi.json").json()
    routes = {
        (m.upper(), path) for path, item in spec["paths"].items() if path.startswith(BASE) for m in item
    }
    assert routes == {
        ("GET", f"{BASE}/export"),
        ("POST", f"{BASE}/inspect"),
        ("POST", f"{BASE}/restore"),
        ("GET", f"{BASE}/list"),
    }
    restore = spec["components"]["schemas"]["RestoreRequest"]
    assert restore["additionalProperties"] is False and "backup" in restore["properties"]


def test_export_works_as_a_plain_download_link_in_the_browser(app, cfg, seeded_conn):
    """An <a href download> navigation sends the SameSite cookies and Sec-Fetch-Site, but no Origin or CSRF header."""
    with make_client(app, cfg, "anon") as link_client:
        assert link_client.get(f"{BASE}/export").status_code == 401  # not logged in
        with make_client(app, cfg, "browser") as logged_in:  # the login sets the session and CSRF cookies
            link_client.cookies.update(logged_in.cookies)
        via_cookie = link_client.get(f"{BASE}/export")
        assert via_cookie.status_code == 200 and via_cookie.json()["format"] == "learning-os-backup"
        via_fetch_metadata = link_client.get(f"{BASE}/export", headers={"Sec-Fetch-Site": "same-origin"})
        assert via_fetch_metadata.status_code == 200
        cross_site = link_client.get(f"{BASE}/export", headers={"Sec-Fetch-Site": "cross-site"})
        assert cross_site.status_code == 403 and error(cross_site)["code"] == "origin_rejected"
    with make_client(app, cfg, "anon") as navigation:  # same-origin metadata alone is not a login
        no_login = navigation.get(f"{BASE}/export", headers={"Sec-Fetch-Site": "same-origin"})
        assert no_login.status_code == 401 and error(no_login)["code"] == "login_required"
