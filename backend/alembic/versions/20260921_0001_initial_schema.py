"""initial schema

Revision ID: 20260921_0001
Revises:
Create Date: 2026-09-21 00:00:00+00:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260921_0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "funds",
        sa.Column("code", sa.String(length=10), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("fund_type", sa.String(length=50), nullable=True),
        sa.Column("tracking_index_secid", sa.String(length=20), nullable=True),
        sa.Column("tracking_index_name", sa.String(length=50), nullable=True),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("code"),
    )
    op.create_table(
        "fund_holdings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("fund_code", sa.String(length=10), nullable=False),
        sa.Column("quarter", sa.String(length=20), nullable=False),
        sa.Column("stock_code", sa.String(length=10), nullable=False),
        sa.Column("stock_name", sa.String(length=50), nullable=False),
        sa.Column("weight_pct", sa.Float(), nullable=False),
        sa.Column("shares_held", sa.Float(), nullable=True),
        sa.Column("market_value", sa.Float(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fund_code", "quarter", "stock_code"),
    )
    op.create_index(op.f("ix_fund_holdings_fund_code"), "fund_holdings", ["fund_code"], unique=False)
    op.create_table(
        "fund_nav_history",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("fund_code", sa.String(length=10), nullable=False),
        sa.Column("nav_date", sa.String(length=10), nullable=False),
        sa.Column("unit_nav", sa.Float(), nullable=False),
        sa.Column("cumulative_nav", sa.Float(), nullable=True),
        sa.Column("daily_change_pct", sa.Float(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fund_code", "nav_date"),
    )
    op.create_index(op.f("ix_fund_nav_history_fund_code"), "fund_nav_history", ["fund_code"], unique=False)
    op.create_table(
        "estimation_snapshots",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("fund_code", sa.String(length=10), nullable=False),
        sa.Column("snapshot_time", sa.DateTime(), nullable=False),
        sa.Column("estimated_nav", sa.Float(), nullable=False),
        sa.Column("estimated_change_pct", sa.Float(), nullable=False),
        sa.Column("base_nav", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fund_code", "snapshot_time"),
    )
    op.create_index(op.f("ix_estimation_snapshots_fund_code"), "estimation_snapshots", ["fund_code"], unique=False)
    op.create_table(
        "user_positions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("fund_code", sa.String(length=10), nullable=False),
        sa.Column("shares", sa.Float(), nullable=False),
        sa.Column("avg_cost", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fund_code"),
    )
    op.create_table(
        "crawler_sources",
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("registry_version", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("source_id"),
    )
    op.create_table(
        "crawler_artifacts",
        sa.Column("artifact_hash", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("artifact_hash"),
    )
    op.create_table(
        "crawler_parse_batches",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("artifact_hash", sa.String(length=64), nullable=False),
        sa.Column("parser_version", sa.String(length=128), nullable=False),
        sa.Column("schema_version", sa.String(length=128), nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("error", sa.String(length=128), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["artifact_hash"], ["crawler_artifacts.artifact_hash"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("artifact_hash", "parser_version", "schema_version", name="uq_crawler_parse"),
    )
    op.create_table(
        "crawler_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("canonical_target", sa.String(length=2048), nullable=False),
        sa.Column("schedule_slot", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("observation_id", sa.String(length=36), nullable=True),
        sa.Column("artifact_hash", sa.String(length=64), nullable=True),
        sa.Column("quality_report_id", sa.String(length=36), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["artifact_hash"], ["crawler_artifacts.artifact_hash"]),
        sa.ForeignKeyConstraint(["observation_id"], ["crawler_observations.id"], name="fk_run_observation", use_alter=True),
        sa.ForeignKeyConstraint(["quality_report_id"], ["crawler_quality_reports.id"], name="fk_run_report", use_alter=True),
        sa.ForeignKeyConstraint(["source_id"], ["crawler_sources.source_id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "canonical_target", "schedule_slot", name="uq_crawler_fetch"),
    )
    op.create_index(op.f("ix_crawler_runs_lease_expires_at"), "crawler_runs", ["lease_expires_at"], unique=False)
    op.create_index("ix_crawler_runs_source_started", "crawler_runs", ["source_id", "started_at"], unique=False)
    op.create_index(op.f("ix_crawler_runs_status"), "crawler_runs", ["status"], unique=False)
    op.create_table(
        "crawler_observations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("artifact_hash", sa.String(length=64), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["artifact_hash"], ["crawler_artifacts.artifact_hash"]),
        sa.ForeignKeyConstraint(["run_id"], ["crawler_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "attempt", name="uq_crawler_observation_attempt"),
    )
    op.create_index(op.f("ix_crawler_observations_artifact_hash"), "crawler_observations", ["artifact_hash"], unique=False)
    op.create_index(op.f("ix_crawler_observations_expires_at"), "crawler_observations", ["expires_at"], unique=False)
    op.create_index(op.f("ix_crawler_observations_run_id"), "crawler_observations", ["run_id"], unique=False)
    op.create_index(op.f("ix_crawler_observations_source_id"), "crawler_observations", ["source_id"], unique=False)
    op.create_table(
        "crawler_quality_reports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("artifact_hash", sa.String(length=64), nullable=False),
        sa.Column("observation_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("parser_version", sa.String(length=128), nullable=False),
        sa.Column("schema_version", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["artifact_hash"], ["crawler_artifacts.artifact_hash"]),
        sa.ForeignKeyConstraint(["observation_id"], ["crawler_observations.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_crawler_quality_reports_observation_id"), "crawler_quality_reports", ["observation_id"], unique=False)
    op.create_index(op.f("ix_crawler_quality_reports_source_id"), "crawler_quality_reports", ["source_id"], unique=False)
    op.create_index(op.f("ix_crawler_quality_reports_status"), "crawler_quality_reports", ["status"], unique=False)
    if op.get_bind().dialect.name != "sqlite":
        # use_alter on a create_table constraint suppresses its inline DDL; it
        # does not make Alembic emit a later ALTER TABLE automatically.
        op.create_foreign_key("fk_run_observation", "crawler_runs", "crawler_observations",
                              ["observation_id"], ["id"])
        op.create_foreign_key("fk_run_report", "crawler_runs", "crawler_quality_reports",
                              ["quality_report_id"], ["id"])
    op.create_table(
        "crawler_normalized_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("quality_report_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("artifact_hash", sa.String(length=64), nullable=False),
        sa.Column("parser_version", sa.String(length=128), nullable=False),
        sa.Column("schema_version", sa.String(length=128), nullable=False),
        sa.Column("record_key", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["quality_report_id"], ["crawler_quality_reports.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("quality_report_id", "record_key", name="uq_crawler_normalized_record"),
    )
    op.create_index(op.f("ix_crawler_normalized_records_artifact_hash"), "crawler_normalized_records", ["artifact_hash"], unique=False)
    op.create_index(op.f("ix_crawler_normalized_records_quality_report_id"), "crawler_normalized_records", ["quality_report_id"], unique=False)
    op.create_index(op.f("ix_crawler_normalized_records_source_id"), "crawler_normalized_records", ["source_id"], unique=False)
    op.create_table(
        "crawler_repair_incidents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("observation_id", sa.String(length=36), nullable=True),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retain_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["observation_id"], ["crawler_observations.id"]),
        sa.ForeignKeyConstraint(["run_id"], ["crawler_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "observation_id", "category", name="uq_crawler_run_incident"),
    )
    op.create_index(op.f("ix_crawler_repair_incidents_observation_id"), "crawler_repair_incidents", ["observation_id"], unique=False)
    op.create_index(op.f("ix_crawler_repair_incidents_retain_until"), "crawler_repair_incidents", ["retain_until"], unique=False)
    op.create_index(op.f("ix_crawler_repair_incidents_run_id"), "crawler_repair_incidents", ["run_id"], unique=False)
    op.create_index(op.f("ix_crawler_repair_incidents_source_id"), "crawler_repair_incidents", ["source_id"], unique=False)
    op.create_index(op.f("ix_crawler_repair_incidents_status"), "crawler_repair_incidents", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_crawler_repair_incidents_status"), table_name="crawler_repair_incidents")
    op.drop_index(op.f("ix_crawler_repair_incidents_source_id"), table_name="crawler_repair_incidents")
    op.drop_index(op.f("ix_crawler_repair_incidents_run_id"), table_name="crawler_repair_incidents")
    op.drop_index(op.f("ix_crawler_repair_incidents_retain_until"), table_name="crawler_repair_incidents")
    op.drop_index(op.f("ix_crawler_repair_incidents_observation_id"), table_name="crawler_repair_incidents")
    op.drop_table("crawler_repair_incidents")
    op.drop_index(op.f("ix_crawler_normalized_records_source_id"), table_name="crawler_normalized_records")
    op.drop_index(op.f("ix_crawler_normalized_records_quality_report_id"), table_name="crawler_normalized_records")
    op.drop_index(op.f("ix_crawler_normalized_records_artifact_hash"), table_name="crawler_normalized_records")
    op.drop_table("crawler_normalized_records")
    op.drop_index(op.f("ix_crawler_quality_reports_status"), table_name="crawler_quality_reports")
    op.drop_index(op.f("ix_crawler_quality_reports_source_id"), table_name="crawler_quality_reports")
    op.drop_index(op.f("ix_crawler_quality_reports_observation_id"), table_name="crawler_quality_reports")
    if op.get_bind().dialect.name != "sqlite":
        op.drop_constraint("fk_run_report", "crawler_runs", type_="foreignkey")
    op.drop_table("crawler_quality_reports")
    op.drop_index(op.f("ix_crawler_observations_source_id"), table_name="crawler_observations")
    op.drop_index(op.f("ix_crawler_observations_run_id"), table_name="crawler_observations")
    op.drop_index(op.f("ix_crawler_observations_expires_at"), table_name="crawler_observations")
    op.drop_index(op.f("ix_crawler_observations_artifact_hash"), table_name="crawler_observations")
    if op.get_bind().dialect.name != "sqlite":
        op.drop_constraint("fk_run_observation", "crawler_runs", type_="foreignkey")
    op.drop_table("crawler_observations")
    op.drop_index(op.f("ix_crawler_runs_status"), table_name="crawler_runs")
    op.drop_index("ix_crawler_runs_source_started", table_name="crawler_runs")
    op.drop_index(op.f("ix_crawler_runs_lease_expires_at"), table_name="crawler_runs")
    op.drop_table("crawler_runs")
    op.drop_table("crawler_parse_batches")
    op.drop_table("crawler_artifacts")
    op.drop_table("crawler_sources")
    op.drop_table("user_positions")
    op.drop_index(op.f("ix_estimation_snapshots_fund_code"), table_name="estimation_snapshots")
    op.drop_table("estimation_snapshots")
    op.drop_index(op.f("ix_fund_nav_history_fund_code"), table_name="fund_nav_history")
    op.drop_table("fund_nav_history")
    op.drop_index(op.f("ix_fund_holdings_fund_code"), table_name="fund_holdings")
    op.drop_table("fund_holdings")
    op.drop_table("funds")
