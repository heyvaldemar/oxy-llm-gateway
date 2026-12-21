"""Default privileges of database functions made later, and the provider-key function's own checks.

db/schema.sql revokes PUBLIC's default EXECUTE without IN SCHEMA (a per-schema
REVOKE only undoes a per-schema GRANT), for each role that creates functions, and
the function that decrypts a provider key checks its caller's role and its
organization itself. The proofs (proofs/run_proofs.py, "surface") run all of it
on a real PostgreSQL behind PostgREST; these tests read the files and the engine's
call as text, so a change that undoes any of it fails before any stack starts.
"""
import json
import re
from pathlib import Path

import pytest

from core import resources
from routes.proxy import get_provider_api_key

DB = Path(__file__).resolve().parent.parent.parent.parent / "db"
SCHEMA = (DB / "schema.sql").read_text(encoding="utf-8")
ROOT = DB.parent

# Functions in the schemas PostgREST serves that are written in SQL and run with their caller's rights.
# Each is called by everyone on purpose; a new one is a decision, so it is added here by a reviewer.
SQL_INVOKERS = {"auth.uid", "auth.jwt", "auth.role", "auth.email"}
EXPOSED = ("public", "auth")

ORG = "7b1f1c52-4d1a-4f43-9a52-0f0f0f0f0f01"
SECRET = "c4b8c1d2-6a2b-4e5f-8a10-0a0a0a0a0a02"


class Res:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data


class Http:
    """The providers row of the organization, and the vault's answer; every POST is kept."""

    def __init__(self):
        self.posts = []

    async def get(self, url, params=None, headers=None, timeout=None):
        return Res(200, [{"key_secret_id": SECRET}])

    async def post(self, url, json=None, headers=None, timeout=None):
        self.posts.append((url, json))
        return Res(200, {"decrypted_secret": "the-organizations-own-key-0123456789"})


def _statement(start, end="$$;"):
    i = SCHEMA.index(start)
    return SCHEMA[i:SCHEMA.index(end, i) + len(end)]


@pytest.mark.asyncio
async def test_the_engine_names_the_organization_when_it_asks_the_vault(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    http = Http()
    monkeypatch.setattr(resources, "http_client", http)
    assert await get_provider_api_key(ORG, "openai") == "the-organizations-own-key-0123456789"
    (url, body), = http.posts
    assert url.endswith("/rpc/fn_decrypt_provider_key"), url
    assert body == {"p_secret_id": SECRET, "p_organization_id": ORG}


def test_the_default_function_privileges_are_revoked_for_every_role_that_creates_functions():
    block = _statement("DO $$\nDECLARE r TEXT;", "END $$;")
    assert "FOREACH r IN ARRAY ARRAY['postgres', 'supabase_admin']" in block
    # The global form: no IN SCHEMA between the role and REVOKE.
    assert re.search(r"ALTER DEFAULT PRIVILEGES FOR ROLE %I REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC, anon, authenticated", block), block


def test_no_function_default_is_left_to_a_revoke_that_cannot_work():
    # A per-schema REVOKE of the PUBLIC default changes nothing: it only undoes a per-schema GRANT.
    assert "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;" not in SCHEMA


def test_the_function_that_decrypts_a_provider_key_checks_its_caller_and_its_organization():
    fn = _statement("CREATE OR REPLACE FUNCTION fn_decrypt_provider_key(")
    assert "p_secret_id UUID, p_organization_id UUID" in fn
    assert "'service_role'" in fn, "the caller's role is not checked"
    assert re.search(r"FROM providers WHERE key_secret_id = p_secret_id AND organization_id = p_organization_id", fn), \
        "the secret is not tied to the organization"
    assert fn.count("ERRCODE = '42501'") == 2
    # Only the two-argument function exists: the one-argument version checked nothing.
    defined = re.findall(r"CREATE OR REPLACE FUNCTION\s+(?:public\.)?fn_decrypt_provider_key\s*\((.*?)\)", SCHEMA, re.S)
    assert [d.count(",") for d in defined] == [1], defined
    assert "DROP FUNCTION IF EXISTS fn_decrypt_provider_key(UUID);" in SCHEMA


FUNCTION = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+([\w.\"]+)\s*\(", re.I)
BODY = re.compile(r"\bAS\s+(\$\w*\$|')", re.I)


def _functions(text):
    """(name, attributes) of every CREATE FUNCTION in the text: the header between the name and AS, and
    what follows the body up to the statement's end, where LANGUAGE and SECURITY may stand."""
    found = []
    for m in FUNCTION.finditer(text):
        rest = text[m.end():]
        body = BODY.search(rest)
        assert body, "no body found for " + m.group(1)
        quote = body.group(1)
        if quote == "'":
            i = body.end()
            while True:
                i = rest.index("'", i)
                if rest[i:i + 2] != "''":
                    break
                i += 2
            end = i + 1
        else:
            end = rest.index(quote, body.end()) + len(quote)
        trailer = rest[end:rest.index(";", end)]
        found.append((m.group(1).replace('"', '').lower(), rest[:body.start()] + " " + trailer))
    return found


def _sql_invokers():
    names = set()
    for path in sorted(DB.glob("*.sql")):
        for name, attributes in _functions(path.read_text(encoding="utf-8")):
            schema, _, bare = name.rpartition(".")
            language = re.search(r"LANGUAGE\s+(\w+)", attributes, re.I)
            if (schema or "public") in EXPOSED and language and language.group(1).lower() == "sql" \
                    and not re.search(r"SECURITY\s+DEFINER", attributes, re.I):
                names.add("%s.%s" % (schema or "public", bare))
    return names


def test_the_function_reader_sees_the_functions_it_is_meant_to():
    got = dict(_functions("CREATE FUNCTION a.f() RETURNS int AS 'SELECT ''x;'' ;' LANGUAGE sql;\n"
                          "CREATE OR REPLACE FUNCTION g(x int) RETURNS int LANGUAGE plpgsql SECURITY DEFINER AS $f$ BEGIN RETURN 1; END $f$;\n"
                          "CREATE FUNCTION h() RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql STABLE;"))
    assert set(got) == {"a.f", "g", "h"}
    assert "LANGUAGE sql" in got["a.f"] and "SECURITY DEFINER" in got["g"] and "LANGUAGE sql" in got["h"]
    assert "SECURITY" not in got["h"]
    found = {name for name, _ in _functions((DB / "schema.sql").read_text(encoding="utf-8"))}
    assert "fn_decrypt_provider_key" in found and len(found) >= 25, len(found)


def test_no_function_in_the_exposed_schemas_is_plain_sql_but_the_listed_ones():
    # A SQL function that runs with its caller's rights is the kind a query plan can absorb;
    # the exposed schemas keep to plpgsql and SECURITY DEFINER, bar the four everyone calls.
    assert _sql_invokers() == SQL_INVOKERS, sorted(_sql_invokers() ^ SQL_INVOKERS)


def test_postgrest_plans_each_request_for_the_role_that_makes_it():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    service = compose[compose.index("\n  postgrest:\n"):]
    service = service[:service.index("\n  # ====", 10)]
    assert re.search(r'^\s+PGRST_DB_PREPARED_STATEMENTS:\s*"false"\s*$', service, re.M), service


def test_the_proofs_make_each_kind_of_function_and_the_plant_turns_the_setting_back_on():
    proofs = (ROOT / "proofs" / "run_proofs.py").read_text(encoding="utf-8")
    assert '("sql", "LANGUAGE sql' in proofs and '("plpgsql", "LANGUAGE plpgsql' in proofs
    plants = (ROOT / "proofs" / "plant_violations.py").read_text(encoding="utf-8")
    assert '"prepared_statements": {' in plants and "docker-compose.plant-prepared.yml" in plants
    overlay = (ROOT / "proofs" / "docker-compose.plant-prepared.yml").read_text(encoding="utf-8")
    assert re.search(r'PGRST_DB_PREPARED_STATEMENTS:\s*"true"', overlay)


def test_the_upgrade_script_holds_the_schemas_own_statements():
    # db/upgrade-1.1.7.sql is for a database that already ran schema.sql, which runs once, on a fresh volume.
    up = (DB / "upgrade-1.1.7.sql").read_text(encoding="utf-8")
    statements = [
        _statement("DO $$\nDECLARE r TEXT;", "END $$;"),
        "DROP FUNCTION IF EXISTS fn_decrypt_provider_key(UUID);",
        _statement("CREATE OR REPLACE FUNCTION fn_decrypt_provider_key("),
        "REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC, anon, authenticated;",
        "GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO postgres, service_role;",
    ]
    for statement in statements:
        assert statement in SCHEMA, statement[:60]
        assert statement in up, statement[:60]
    # The defaults first, so that the function made next starts under them; one transaction.
    assert up.index("DO $$") < up.index("CREATE OR REPLACE FUNCTION fn_decrypt_provider_key(") < up.index("REVOKE ALL ON ALL FUNCTIONS")
    assert up.count("\nBEGIN;\n") == 1 and up.rstrip().endswith("COMMIT;")
