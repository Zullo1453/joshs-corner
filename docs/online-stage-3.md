# Online Stage 3 ownership audit

Baseline: main at 43ba9cee, migration b8e4c1d7f920. Local SQLite is authoritative.
Target staging schema: joshs_corner_stage2b. All staging fixtures must be synthetic.

| Classification | Tables | Owner or required relationship |
| --- | --- | --- |
| Direct | journal_entry, note, project, todo, recurrence_rule, deadline, upcoming_event | Verified user UUID. Optional project/journal links must have the same owner. Journal dates are unique per user. |
| Direct | game_journal, watchlist_item, reading_item | Verified user UUID |
| Direct | exercise, workout_session, workout_template, run_route | Verified user UUID. Route names are unique per user. |
| Direct | checklists, list_templates | Verified user UUID, including archived and completed records |
| Direct | attachment | Verified user UUID even for an unbound draft. Existing owner_type/owner_id identify the content record, not the person. Binding a draft requires ownership of both ends. |
| Direct | automation, weather_location, currency_pair | Verified user UUID. Saved location and currency identities are unique per user. |
| Inherited | task_occurrence, todo_activity, project_activity | Rule, To-Do, and project respectively. A linked activity To-Do must share the project's owner. |
| Inherited | game_play_entry, automation_run, run | Game, automation, and run route respectively |
| Inherited | workout_exercise, exercise_set, workout_template_exercise | Session, workout exercise, and template respectively. Referenced exercises must share the session/template owner. |
| Inherited | list_sections, list_items, list_template_sections, list_template_items | Owning checklist or template. A selected section must belong to the same list/template. |
| Infrastructure | alembic_version | Migration ledger, privileged writes only |
| Global | No application tables | Curated daily thoughts are packaged content. Browser navigation preferences contain no auth credentials. |

The deterministic trusted-local UUID is `c6c9fb54-30fd-5fe0-b4c6-e754b66d763b`. A future approved real-data migration remaps this UUID on directly owned records to Josh's verified Supabase subject. Child ownership follows the parent.

Before production, revoke the broad staging connector and replace it with project-scoped credentials. Add shared edge rate limits for login and abusive request traffic. Password recovery is deferred to a later official Supabase flow. Stage 3 uses Supabase's Auth rate limits.
