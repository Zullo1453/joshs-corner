"""Fictional fixtures for exercising ownership on both database engines."""
from datetime import date

from app import models as m


def records(tag):
    day = date(2040, 4, 6)
    dated = m.JournalEntry(entry_date=day, body=tag)
    project = m.Project(title=tag)
    todo = m.Todo(text=tag, project=project)
    rule = m.RecurrenceRule(text=tag, recurrence_type="daily", start_date=day)
    game = m.GameJournal(title=tag)
    exercise = m.Exercise(name=tag, body_part="Other")
    workout = m.WorkoutSession(workout_date=day)
    performed = m.WorkoutExercise(session=workout, exercise=exercise)
    routine = m.WorkoutTemplate(name=tag)
    route = m.RunRoute(name=tag, name_key=tag)
    checklist = m.Checklist(name=tag, is_completed=True)
    section = m.ListSection(checklist=checklist, name=tag)
    template = m.ListTemplate(name=tag)
    template_section = m.ListTemplateSection(template=template, name=tag)
    automation = m.Automation(name=tag, automation_type="synthetic")
    return [
        dated, m.Note(title=tag), project, todo, rule,
        m.Deadline(title=tag, due_date=day, source_journal_entry=dated),
        m.UpcomingEvent(title=tag, event_date=day, source_journal_entry=dated),
        game, m.WatchlistItem(title=tag, media_type="Movie"), m.ReadingItem(title=tag),
        exercise, workout, routine, route, checklist, template,
        m.Attachment(owner_type="draft", draft_token=tag, stored_filename=tag+".png",
                     original_filename="synthetic.png", mime_type="image/png", width=1, height=1, file_size=0),
        automation, m.WeatherLocation(display_name=tag, latitude=0, longitude=0, timezone="UTC"),
        m.CurrencyPair(base_currency="AUD", quote_currency="USD", display_name=tag),
        m.TaskOccurrence(rule=rule, due_date=day),
        m.TodoActivity(todo=todo, event_type="created"),
        m.ProjectActivity(project=project, todo=todo, event_type="created"),
        m.GamePlayEntry(game=game, played_on=day, title=tag, body=tag),
        m.AutomationRun(automation=automation, status="succeeded"),
        m.Run(route=route, run_date=day, distance_km=2, elapsed_seconds=500),
        performed, m.ExerciseSet(workout_exercise=performed, set_number=1, reps=4),
        m.WorkoutTemplateExercise(template=routine, exercise=exercise),
        section, m.ListItem(checklist=checklist, section=section, text=tag, is_completed=True),
        template_section, m.ListTemplateItem(template=template, section=template_section, text=tag),
    ]
