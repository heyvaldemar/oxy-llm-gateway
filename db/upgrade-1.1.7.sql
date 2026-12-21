-- Oxy 1.1.7, for a database that already ran db/schema.sql (a fresh stack gets all of this from schema.sql).
-- Stop the engine and the workers, run this as the database's owner, start 1.1.7:
--   docker compose exec -T postgres psql -U postgres -d oxy -v ON_ERROR_STOP=1 < db/upgrade-1.1.7.sql
-- It is one transaction, and running it twice changes nothing more. Each statement below is the one
-- in db/schema.sql (tests/test_function_privileges.py keeps them equal).

BEGIN;

DO $$
DECLARE r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY['postgres', 'supabase_admin'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            BEGIN
                EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC, anon, authenticated', r);
                EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM anon, authenticated', r);
            EXCEPTION WHEN insufficient_privilege THEN
                RAISE NOTICE 'default function privileges of role % not changed: %', r, SQLERRM;
            END;
        END IF;
    END LOOP;
END $$;

DROP FUNCTION IF EXISTS fn_decrypt_provider_key(UUID);
CREATE OR REPLACE FUNCTION fn_decrypt_provider_key(p_secret_id UUID, p_organization_id UUID)
RETURNS JSON
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, vault, extensions, temp
AS $$
DECLARE v_secret TEXT;
BEGIN
    -- PostgREST sets the claims of the verified JWT for the request. A session that carries
    -- none and logged in as postgres is the database's own, never a browser role's.
    IF COALESCE(auth.jwt() ->> 'role', '') <> 'service_role'
       AND NOT (auth.jwt() = '{}'::JSONB AND session_user = 'postgres') THEN
        RAISE EXCEPTION 'permission denied for function fn_decrypt_provider_key' USING ERRCODE = '42501';
    END IF;
    -- The secret must belong to the organization asked for; the same answer as above, so
    -- a wrong organization and a wrong secret cannot be told apart.
    IF p_organization_id IS NULL OR NOT EXISTS (
        SELECT 1 FROM providers WHERE key_secret_id = p_secret_id AND organization_id = p_organization_id
    ) THEN
        RAISE EXCEPTION 'permission denied for function fn_decrypt_provider_key' USING ERRCODE = '42501';
    END IF;
    SELECT decrypted_secret INTO v_secret FROM vault.decrypted_secrets WHERE id = p_secret_id;
    IF v_secret IS NULL THEN
        SELECT decrypted_secret INTO v_secret FROM vault.decrypted_secrets WHERE name LIKE '%' || p_secret_id::text || '%';
    END IF;
    IF v_secret IS NULL THEN RAISE EXCEPTION 'Secret not found: %', p_secret_id; END IF;
    RETURN json_build_object('decrypted_secret', v_secret);
END;
$$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO postgres, service_role;

COMMIT;
