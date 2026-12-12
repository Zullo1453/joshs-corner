from uuid import uuid4

from flask import g
import pytest
from sqlalchemy import select

from app.extensions import db
from app.models import Attachment, Checklist, JournalEntry, ListItem, Note
from app.search import UniversalSearchService
from stage3_fixtures import records


def test_two_subjects_have_disjoint_records_and_search(app):
    from datetime import date
    a,b=uuid4(),uuid4()
    app.config["JC_AUTH_MODE"]="supabase"
    saved={}
    with app.test_request_context("/"):
        for owner in (a,b):
            g.verified_subject=owner
            note=Note(title=f"common {owner}", body=f"private {owner}")
            checklist=Checklist(name=f"common {owner}")
            entry=JournalEntry(entry_date=date(2026,12,12))
            db.session.add_all([note,checklist,entry])
            db.session.flush()
            item=ListItem(checklist_id=checklist.id,text=f"common {owner}")
            db.session.add(item)
            db.session.commit()
            saved[owner]=(note.id,item.id)
            db.session.remove()
        for owner,other in ((a,b),(b,a)):
            g.verified_subject=owner
            assert db.session.get(Note,saved[other][0]) is None
            assert db.session.get(ListItem,saved[other][1]) is None
            assert [n.id for n in db.session.scalars(select(Note))]==[saved[owner][0]]
            assert list(db.session.scalars(select(ListItem.id)))==[saved[owner][1]]
            results,unavailable=UniversalSearchService().search("common")
            assert not unavailable
            assert len(results)==3
            assert all(str(owner) in r.title for r in results)
            db.session.add(Note(user_id=other,title="foreign"))
            with pytest.raises(ValueError,match="ownership"):
                db.session.flush()
            db.session.rollback()
            db.session.remove()



def test_scope_covers_every_table_and_search_source(app):
    owners = (uuid4(), uuid4())
    rows = {}
    app.config["JC_AUTH_MODE"] = "supabase"
    with app.test_request_context("/"):
        for index, owner in enumerate(owners):
            g.verified_subject = owner
            batch = records(f"Fictionalmarker tenant{index}")
            db.session.add_all(batch)
            db.session.flush()
            rows[owner] = {type(row): row.id for row in batch}
            db.session.commit()
            db.session.remove()
        for index, owner in enumerate(owners):
            g.verified_subject = owner
            foreign = rows[owners[1-index]]
            assert len(foreign) == len(db.metadata.tables) == 33
            for model, own_id in rows[owner].items():
                assert db.session.scalars(select(model.id)).all() == [own_id]
                assert db.session.get(model, foreign[model]) is None
            results, unavailable = UniversalSearchService().search("fictionalmarker")
            assert not unavailable and len(results) == 15
            assert not UniversalSearchService().search(f"tenant{1-index}")[0]
            assert {"Journal", "List item", "List template", "Game"} <= {result.result_type for result in results}
            db.session.remove()
