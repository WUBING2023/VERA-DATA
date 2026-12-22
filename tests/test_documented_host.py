"""Synthetic connector contract tests. No research module or model endpoint."""
import json

import duckdb
import pytest

from nexus.harness.documented import answer
from nexus.harness.local_sql import private_session


DOC = "book_id and purchase_id denote the same edition after the different prefixes."
RELATIONS = {"books_info": ["book_id", "title", "categories", "details"],
             "review": ["purchase_id", "rating", "review_time"]}


def source(db):
    db.execute("""CREATE TABLE books_info AS SELECT * FROM (VALUES
        ('Bk_08','Ebb','[]','issued in 1965'), ('Bk_8','Moss','[]','published in 1988'))
        b(book_id, title, categories, details)""")
    db.execute("""CREATE TABLE review AS SELECT * FROM (VALUES
        ('inv-08',5,'2024-02-07'), ('inv-08',2,'12 May 2023'), ('inv-8',1,'August 9, 2025'))
        r(purchase_id, rating, review_time)""")


def fixed(sql):
    def respond(messages):
        return json.dumps({"sql":sql}), "stop", "test-offline"
    return respond


def test_protected_host_compiles_the_real_facts_and_keeps_repeated_evidence():
    events = []
    def scripted(messages):
        events.append(json.dumps(messages))
        return (json.dumps({"sql":"SELECT title, sum(rating) AS total FROM book_review_facts "
                            "GROUP BY title ORDER BY total DESC"}) if len(events)==1 else
                '{"keep":true}'), "stop", "local-test"
    with private_session() as db:
        source(db)
        text, steps, proof = answer(db, RELATIONS, "What is the sum of ratings for each title?", scripted,
                                    description=DOC, attempts=2)
        assert text == "Ebb | 7\nMoss | 1"
        assert proof["library"]["fact_relations"] == ["book_review_facts"]
        assert proof["views"]["book_review_facts"]["tables"] == ["nx_books_info","nx_review"]
        assert len(steps) == len(events) == 2 and steps[-1]["shape"]["status"] == "audit_kept"
        assert all("Ebb" not in prompt and "Moss" not in prompt and "inv-08" not in prompt for prompt in events)
        assert "chi_square_tail" not in events[0]


def test_new_vocabulary_and_new_structure_without_any_named_family():
    with private_session() as db:
        db.execute("CREATE TABLE faults AS SELECT * FROM (VALUES (101,3),(707,4)) f(tag,elapsed)")
        db.execute("CREATE TABLE booths AS SELECT * FROM (VALUES (101,'B'),(707,'A')) b(tag,bay)")
        sql = "SELECT bay, sum(elapsed) AS delay FROM faults JOIN booths USING(tag) GROUP BY bay"
        text, steps, proof = answer(db, {"faults":["tag","elapsed"],"booths":["tag","bay"]},
            "Sum delay per bay.", fixed(sql), description="tag identifies a booth. elapsed is delay in minutes.",
            attempts=1)
        assert text == "A | 4\nB | 3"
        assert steps[0]["shape"]["status"]=="ok"
        assert not proof["library"].get("fact_relations")


@pytest.mark.parametrize("sql", [
    "SELECT * FROM confidential",
    "SELECT sum(rating) FROM book_review_facts; DROP TABLE review",
    "SELECT read_text('unapproved.txt') FROM book_review_facts",
    "SELECT title FROM books_info",
])
def test_inquiry_keeps_the_original_read_boundary(sql):
    with private_session() as db:
        source(db)
        db.execute("CREATE TABLE confidential AS SELECT 777 AS secret")
        text, steps, _ = answer(db, RELATIONS, "A count.", fixed(sql), description=DOC, attempts=1)
        assert text == "" and steps[0]["shape"]["status"] != "ok"
        assert db.execute("SELECT count(*) FROM review").fetchone() == (3,)


def test_blocked_before_model_when_contract_or_lock_is_missing():
    def forbidden(messages):
        pytest.fail("no external call authorized")
    with duckdb.connect() as db, pytest.raises(ValueError, match="source_session_not_locked"):
        answer(db, RELATIONS, "Count.", forbidden, description=DOC)
    with private_session() as db:
        source(db)
        with pytest.raises(ValueError, match="projection_mismatch"):
            answer(db, {"review":["rating"]}, "Count.", forbidden, description=DOC)
        with pytest.raises(ValueError, match="source_documentation_required"):
            answer(db, RELATIONS, "Count.", forbidden, description="")
        with pytest.raises(ValueError, match="invalid_query_budget"):
            answer(db, RELATIONS, "Count.", forbidden, description=DOC, attempts=5)


def test_registered_host_supports_membership_over_computed_list_fields():
    with private_session() as db:
        source(db)
        db.execute("UPDATE books_info SET details='published in 1965, written in French' WHERE title='Ebb'")
        sql = "SELECT count(*) AS total FROM book_review_facts WHERE list_contains(languages,'french')"
        text, steps, _ = answer(db, RELATIONS, "Count reviews of French books.", fixed(sql),
                                description=DOC, attempts=1)
        assert text == "2" and steps[0]["shape"]["status"] == "ok"


def test_regular_workspace_still_denies_unsupported_list_operations():
    from nexus.harness.local_sql import guarded
    with private_session() as db, pytest.raises(ValueError, match="unsupported_function"):
        guarded(db, "SELECT list_contains(label, 'a') FROM t", {"t": {"columns": {"label": "VARCHAR"}}})
