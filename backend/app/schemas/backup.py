"""Pydantic models for /api/v1/backup. The backup file itself is validated by services/backup.py, not here."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class VersionRange(BaseModel):
    min: int
    max: int


class DateRange(BaseModel):
    start: str = Field(description="备份时区下最早一条记录的本地日期 YYYY-MM-DD")
    end: str = Field(description="备份时区下最晚一条记录的本地日期 YYYY-MM-DD")


class BackupSummary(BaseModel):
    format_version: int
    schema_migration: int = Field(description="备份导出时数据库已应用的最高迁移编号")
    current_schema_migration: int = Field(description="当前程序支持的最高迁移编号")
    app_version: str
    exported_at: str
    timezone: str
    checksum: str
    counts: dict[str, int] = Field(description="每张表的行数")
    plan_version_range: VersionRange | None
    records_count: int = Field(description="未删除的实际投入记录数")
    records_deleted_count: int
    record_date_range: DateRange | None
    warnings: list[str]


class RestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backup: dict[str, Any] = Field(description="GET /backup/export 生成的备份文件内容（原样）")
    confirm: bool = Field(
        default=False,
        strict=True,
        description="必须为 true：恢复会用备份替换当前所有数据（恢复前会自动备份当前数据）",
    )


class RestoreResult(BaseModel):
    restored: bool
    exported_at: str
    timezone: str
    counts: dict[str, int]
    plan_version: int = Field(description="本次恢复生成的新计划版本（source=restore）")
    pre_restore_backup: str = Field(description="恢复前自动生成的备份文件名（位于数据目录的 backups/ 下）")
    warnings: list[str]


class BackupFileItem(BaseModel):
    name: str
    size_bytes: int
    modified_at: str
    kind: str = Field(description="pre-restore（恢复前自动备份）或 other")


class BackupListOut(BaseModel):
    directory: str
    items: list[BackupFileItem]
