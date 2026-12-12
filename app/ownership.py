"""Owner identity and SQL predicates shared by the ORM and Universal Search."""
from uuid import UUID

from flask import current_app, g, has_request_context
from sqlalchemy import Uuid, event, inspect, select
from sqlalchemy.orm import Mapped, Session, mapped_column, with_loader_criteria

LOCAL_OWNER_ID = UUID("c6c9fb54-30fd-5fe0-b4c6-e754b66d763b")


def owner_id():
    if current_app.config.get("JC_AUTH_MODE") == "trusted_local":
        return LOCAL_OWNER_ID
    if has_request_context() and hasattr(g, "verified_subject"):
        return g.verified_subject
    raise RuntimeError("A verified application identity is required")


class Owned:
    user_id: Mapped[UUID] = mapped_column(Uuid, default=owner_id, nullable=False, index=True)


# Required, non-null parent for each indirectly owned record.
PARENTS = {
    "task_occurrence": "recurrence_rule_id", "todo_activity": "todo_id",
    "project_activity": "project_id", "game_play_entry": "game_id",
    "automation_run": "automation_id", "run": "route_id",
    "workout_exercise": "workout_session_id", "exercise_set": "workout_exercise_id",
    "workout_template_exercise": "template_id", "list_sections": "checklist_id",
    "list_items": "checklist_id", "list_template_sections": "template_id",
    "list_template_items": "template_id",
}


def visible(table, subject):
    if "user_id" in table.c:
        return table.c.user_id == subject
    fk = table.c[PARENTS[getattr(table, "original", table).name]]
    parent = next(iter(fk.foreign_keys)).column.table.alias()
    return select(1).select_from(parent).where(
        parent.c.id == fk, visible(parent, subject)
    ).correlate(table).exists()


@event.listens_for(Session, "do_orm_execute")
def scope_orm(state):
    if not state.is_orm_statement or not (state.is_select or state.is_update or state.is_delete):
        return
    from .extensions import db
    subject = owner_id()
    for mapper in db.Model.registry.mappers:
        model = mapper.class_
        if issubclass(model, Owned):
            predicate = model.user_id == subject
        else:
            # Filter mapped IDs so SQLAlchemy adapts the outer column when a
            # relationship is eagerly loaded under an alias.
            table = mapper.local_table.alias()
            predicate = model.id.in_(select(table.c.id).where(visible(table, subject)).correlate(None))
        state.statement = state.statement.options(with_loader_criteria(model, predicate, include_aliases=True))


@event.listens_for(Session, "before_flush")
def assign_owner(session, context, instances):
    for row in session.new.union(session.dirty):
        if isinstance(row, Owned):
            subject = owner_id()
            if row in session.new and row.user_id is None:
                row.user_id = subject
            if row.user_id != subject or (row not in session.new and inspect(row).attrs.user_id.history.has_changes()):
                raise ValueError("Invalid record ownership")
