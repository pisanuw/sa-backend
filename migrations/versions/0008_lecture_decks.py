"""lecture decks: slides read for logic circuits and shared with students

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-02

Three tables: lecture_decks, lecture_slides and lecture_diagrams. Slide and crop images go in the
existing stem_images table. Only the API reads these tables (the backend connects as the table
owner), so on Supabase they get row-level security with no policies, like stem_images in 0007:
the public REST API sees nothing.

Backend PR #5 (slide decks) also uses revision 0008. Whichever merges second renumbers its
migration to 0009 with down_revision "0008"; nothing else changes.
"""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

TABLES = ("lecture_decks", "lecture_slides", "lecture_diagrams")


def _is_supabase(bind) -> bool:
    if bind.dialect.name != "postgresql":
        return False
    return bool(
        bind.execute(
            sa.text("select 1 from information_schema.schemata where schema_name = 'auth'")
        ).scalar()
    )


def upgrade():
    op.create_table(
        "lecture_decks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("deck_id", sa.String(36), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("title", sa.String(255), nullable=True),
        sa.Column("source_kind", sa.String(16), nullable=False, server_default="upload"),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("source_name", sa.String(255), nullable=True),
        sa.Column("source_hash", sa.String(64), nullable=True),
        sa.Column("stage", sa.String(16), nullable=False, server_default="finding"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("checked_at", sa.DateTime(), nullable=True),
        sa.Column("check_json", sa.Text(), nullable=True),
        sa.Column("pending_json", sa.Text(), nullable=True),
        sa.Column("is_published", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("visibility", sa.String(16), nullable=False, server_default="private"),
        sa.Column("public_slug", sa.String(64), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("image_public", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("deck_id", name="uq_lecture_decks_deck_id"),
        sa.UniqueConstraint("public_slug", name="uq_lecture_decks_public_slug"),
    )
    op.create_index("ix_lecture_decks_owner_id", "lecture_decks", ["owner_id"])

    op.create_table(
        "lecture_slides",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("deck_id", sa.String(36), nullable=False),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("image_id", sa.String(36), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("dhash", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="new"),
        sa.Column("detect_error", sa.Text(), nullable=True),
        sa.Column("detect_json", sa.Text(), nullable=True),
        sa.UniqueConstraint("deck_id", "page", name="uq_lecture_slides_deck_page"),
    )
    op.create_index("ix_lecture_slides_deck_id", "lecture_slides", ["deck_id"])

    op.create_table(
        "lecture_diagrams",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("diagram_id", sa.String(36), nullable=False),
        sa.Column("deck_id", sa.String(36), nullable=False),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False, server_default="circuit"),
        sa.Column("box_json", sa.Text(), nullable=False),
        sa.Column("origin", sa.String(16), nullable=False, server_default="drawn"),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("reviewed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("slide_hash", sa.String(64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("crop_image_id", sa.String(36), nullable=True),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("flowchart_id", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("diagram_id", name="uq_lecture_diagrams_diagram_id"),
    )
    op.create_index("ix_lecture_diagrams_deck_id", "lecture_diagrams", ["deck_id"])

    if _is_supabase(op.get_bind()):
        for table in TABLES:
            op.execute(f"alter table {table} enable row level security")


def downgrade():
    op.drop_index("ix_lecture_diagrams_deck_id", table_name="lecture_diagrams")
    op.drop_table("lecture_diagrams")
    op.drop_index("ix_lecture_slides_deck_id", table_name="lecture_slides")
    op.drop_table("lecture_slides")
    op.drop_index("ix_lecture_decks_owner_id", table_name="lecture_decks")
    op.drop_table("lecture_decks")
