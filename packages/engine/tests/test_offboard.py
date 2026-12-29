"""Delete Account: what holds an account, and the keys of a deleted one, which stop working at once."""

import pathlib
import re

import pytest
from fastapi import HTTPException

from routes import auth

DB = pathlib.Path(__file__).resolve().parents[3] / "db"
# References to a profile that do not hold an account back, each with why.
NOT_HELD = {
    ("profiles", "referred_by"): "another person's referral, in no organization",
    ("notifications", "user_id"): "the account's own inbox",
    ("subscriptions", "user_id"): "the account's own billing",
    ("billing_audit_log", "user_id"): "the account's own billing",
    ("payment_methods", "user_id"): "the account's own billing",
    ("prompts", "author_user_id"): "what the account published itself, in no organization",
    ("prompt_ratings", "user_id"): "what the account rated itself, in no organization",
}


def test_every_reference_to_a_profile_is_weighed_by_the_deletion():
    """A new column that names a person is either counted by the refusal or listed above."""
    schema = (DB / "schema.sql").read_text(encoding="utf-8")
    references = {
        (table, column)
        for table, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", schema, re.S)
        for column in re.findall(r"^\s+(\w+) UUID[^\n]*REFERENCES (?:public\.)?profiles\(id\)", body, re.M)
    }
    assert len(references) >= 27, references
    refusal = schema[schema.index("    WITH mine AS (") : schema.index("    IF v_held IS NOT NULL THEN")]
    counted = {
        (table, column)
        for part in refusal.split("UNION ALL")
        for table, column in references
        if re.search(rf"\b(?:FROM|JOIN) {table}\b", part) and re.search(rf"\b{column}\b", part)
    }
    assert references - counted - set(NOT_HELD) == set()

ROWS = {
    "organizations": [{"id": "org-1"}],
    "projects": [{"id": "proj-1"}, {"id": "proj-2"}],
    "api_keys": [{"key_hash": "hash-1", "project_id": "proj-1"}, {"key_hash": "hash-2", "project_id": "proj-2"}],
}


class Answer:
    def __init__(self, data, ok=True):
        self.data, self.ok = data, ok

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError("refused")

    def json(self):
        return self.data


@pytest.fixture
def stack(monkeypatch):
    """What the database and the cache are asked, in order."""
    asked, forgotten = [], []

    class Database:
        deletes = True
        says = {"success": True}
        filters = {}

        async def get(self, url, params=None, headers=None, timeout=None):
            table = url.rsplit("/", 1)[1]
            asked.append(table)
            self.filters[table] = params
            return Answer(ROWS[table])

        async def post(self, url, headers=None, json=None, timeout=None):
            asked.append("delete")
            return Answer(self.says, ok=self.deletes)

    async def forget(key_hash, project_id=None):
        asked.append("forget")
        forgotten.append((key_hash, project_id))

    database = Database()
    monkeypatch.setattr(auth.resources, "http_client", database, raising=False)
    monkeypatch.setattr(auth, "forget_cached_api_key", forget)
    return database, asked, forgotten


async def delete_account():
    return await auth.offboard_user.__wrapped__(request=None, user_id="user-1")


@pytest.mark.asyncio
async def test_the_keys_are_read_before_the_rows_go_and_forgotten_after(stack):
    database, asked, forgotten = stack

    assert await delete_account() == {"status": "offboarded"}
    assert asked == ["organizations", "projects", "api_keys", "delete", "forget", "forget"]
    assert forgotten == [("hash-1", "proj-1"), ("hash-2", "proj-2")]
    assert database.filters["projects"]["or"] == "(user_id.eq.user-1,organization_id.in.(org-1))"
    assert database.filters["api_keys"]["or"] == "(created_by.eq.user-1,project_id.in.(proj-1,proj-2))"


@pytest.mark.asyncio
async def test_a_refused_deletion_forgets_nothing(stack):
    database, _, forgotten = stack
    database.deletes = False

    with pytest.raises(HTTPException) as refused:
        await delete_account()
    assert refused.value.status_code == 500 and forgotten == []


@pytest.mark.asyncio
async def test_an_account_that_others_rely_on_is_refused_with_what_holds_it(stack):
    database, _, forgotten = stack
    database.says = {
        "success": False,
        "error": "held",
        "held": [{"what": "audit log entries", "organization": "Acme", "count": 3}],
    }

    with pytest.raises(HTTPException) as refused:
        await delete_account()
    assert refused.value.status_code == 409 and forgotten == []
    assert "nothing was removed" in refused.value.detail
    assert "audit log entries in Acme: 3" in refused.value.detail


@pytest.mark.asyncio
async def test_an_account_the_database_does_not_know_is_not_reported_as_deleted(stack):
    database, _, forgotten = stack
    database.says = {"success": False, "error": "User not found"}

    with pytest.raises(HTTPException) as refused:
        await delete_account()
    assert refused.value.status_code == 404 and forgotten == []


@pytest.mark.asyncio
async def test_a_cache_that_cannot_be_cleared_is_said(stack, monkeypatch):
    async def unreachable(key_hash, project_id=None):
        raise ConnectionError("no cache")

    monkeypatch.setattr(auth, "forget_cached_api_key", unreachable)

    answer = await delete_account()
    assert answer["status"] == "offboarded" and "five minutes" in answer["warning"]
