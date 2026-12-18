"""Introduce portable ownership, tenant-specific uniqueness and staging RLS."""
from alembic import op
import sqlalchemy as sa

revision = "d63fd82b501a"
down_revision = "b8e4c1d7f920"
branch_labels = None
depends_on = None

ROOTS = """journal_entry note todo project recurrence_rule deadline upcoming_event
game_journal watchlist_item reading_item exercise workout_session workout_template run_route
checklists list_templates attachment automation weather_location currency_pair""".split()
LOCAL = "c6c9fb5430fd5fe0b4c6e754b66d763b"
PARENTS = {
    "task_occurrence": ("recurrence_rule", "recurrence_rule_id"),
    "todo_activity": ("todo", "todo_id"), "project_activity": ("project", "project_id"),
    "game_play_entry": ("game_journal", "game_id"), "automation_run": ("automation", "automation_id"),
    "run": ("run_route", "route_id"), "workout_exercise": ("workout_session", "workout_session_id"),
    "exercise_set": ("workout_exercise", "workout_exercise_id"),
    "workout_template_exercise": ("workout_template", "template_id"),
    "list_sections": ("checklists", "checklist_id"), "list_items": ("checklists", "checklist_id"),
    "list_template_sections": ("list_templates", "template_id"),
    "list_template_items": ("list_templates", "template_id"),
}
# Visibility of a referenced row is independently enforced by that table's SELECT policy.
LINKS = {
    "todo": [("project", "project_id")],
    "deadline": [("journal_entry", "source_journal_entry_id")],
    "upcoming_event": [("journal_entry", "source_journal_entry_id")],
    "project_activity": [("todo", "todo_id")],
    "workout_exercise": [("exercise", "exercise_id")],
    "workout_template_exercise": [("exercise", "exercise_id")],
}


def policy(table):
    if table in ROOTS:
        visible = "user_id = (select auth.uid())"
    else:
        parent, fk = PARENTS[table]
        visible = f"EXISTS (SELECT FROM {parent} p WHERE p.id = {table}.{fk})"
    checks = [visible]
    for parent, fk in LINKS.get(table, []):
        checks.append(f"({fk} IS NULL OR EXISTS (SELECT FROM {parent} p WHERE p.id={table}.{fk}))")
    if table in ("list_items", "list_template_items"):
        section, parent_id = ("list_sections", "checklist_id") if table=="list_items" else ("list_template_sections","template_id")
        checks.append(f"(section_id IS NULL OR EXISTS (SELECT FROM {section} s WHERE s.id={table}.section_id AND s.{parent_id}={table}.{parent_id}))")
    if table == "attachment":
        choices = {"journal":"journal_entry","note":"note","game":"game_journal","game_play":"game_play_entry","reading":"reading_item","watchlist":"watchlist_item"}
        options = ["(owner_type='draft' AND owner_id IS NULL)"]
        options.extend(f"(owner_type='{kind}' AND EXISTS (SELECT FROM {parent} p WHERE p.id=attachment.owner_id))" for kind,parent in choices.items())
        checks.append("(" + " OR ".join(options) + ")")
    return visible, " AND ".join(checks)


def upgrade():
    pg = op.get_bind().dialect.name == "postgresql"
    for table in ROOTS:
        # SQLite needs a constant to backfill existing rows. Application creates always
        # supply a verified owner. PostgreSQL has no persistent local-owner default.
        op.add_column(table, sa.Column("user_id", sa.Uuid(), nullable=False, server_default=LOCAL))
        op.create_index(f"ix_{table}_user_id", table, ["user_id"])
        if pg:
            op.alter_column(table, "user_id", server_default=None)
    op.drop_index("ix_journal_entry_entry_date", table_name="journal_entry")
    op.create_index("ix_journal_entry_entry_date","journal_entry",["entry_date"])
    with op.batch_alter_table("journal_entry") as batch:
        batch.create_unique_constraint("uq_journal_owner_date", ["user_id","entry_date"])
    uniques = [
        ("run_route","run_route_name_key_key" if pg else "uq_run_route_name_key","uq_route_owner_name",["name_key"]),
        ("weather_location","weather_location_identity","weather_location_identity",["display_name","latitude","longitude"]),
        ("currency_pair","currency_pair_identity","currency_pair_identity",["base_currency","quote_currency"]),
    ]
    for table,old,new,cols in uniques:
        with op.batch_alter_table(table,naming_convention={"uq":"uq_%(table_name)s_%(column_0_name)s"}) as batch:
            batch.drop_constraint(old,type_="unique")
            batch.create_unique_constraint(new,["user_id",*cols])
    if pg:
        schema = op.get_bind().scalar(sa.text("SELECT current_schema()"))
        if schema not in {"joshs_corner_stage2b", "joshs_corner_stage3_rehearsal", "joshs_corner_production"}:
            raise RuntimeError("Ownership migration requires an approved private application schema")
        op.execute(f"GRANT USAGE ON SCHEMA {schema} TO authenticated")
        op.execute("GRANT SELECT ON alembic_version TO authenticated")
        for table in ROOTS + list(PARENTS):
            visible, checks = policy(table)
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"CREATE POLICY personal_records ON {table} FOR ALL TO authenticated USING ({visible}) WITH CHECK ({checks})")
            op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO authenticated")
            sequence = op.get_bind().scalar(sa.text("SELECT pg_get_serial_sequence(:table,'id')"), {"table":table})
            if sequence:
                op.execute(f"GRANT USAGE ON SEQUENCE {sequence} TO authenticated")


def downgrade():
    conn = op.get_bind()
    if conn.dialect.name != "sqlite":
        raise RuntimeError("Restore a validated backup to remove PostgreSQL tenant boundaries.")
    for table in ROOTS:
        if conn.scalar(sa.text(f"SELECT count(*) FROM {table} WHERE user_id <> :local"), {"local": LOCAL}):
            raise RuntimeError("Cannot remove ownership from a multi-user database")
    for table, current, original, columns in [
        ("run_route", "uq_route_owner_name", "uq_run_route_name_key", ["name_key"]),
        ("weather_location", "weather_location_identity", "weather_location_identity", ["display_name","latitude","longitude"]),
        ("currency_pair", "currency_pair_identity", "currency_pair_identity", ["base_currency","quote_currency"]),
    ]:
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(current, type_="unique")
            batch.create_unique_constraint(original, columns)
    with op.batch_alter_table("journal_entry") as batch:
        batch.drop_constraint("uq_journal_owner_date", type_="unique")
        batch.drop_index("ix_journal_entry_entry_date")
        batch.create_index("ix_journal_entry_entry_date", ["entry_date"], unique=True)
    for table in ROOTS:
        op.drop_index(f"ix_{table}_user_id", table_name=table)
        op.drop_column(table, "user_id")
