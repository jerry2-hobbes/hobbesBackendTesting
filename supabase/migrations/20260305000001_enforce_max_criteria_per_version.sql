-- Enforce max 10 criteria per eval set version at the DB level.
-- This is a defense-in-depth complement to the Python-side
-- MAX_CRITERIA_PER_VERSION = 10 check in custom_eval_service.py.

CREATE OR REPLACE FUNCTION enforce_max_criteria_per_version()
RETURNS TRIGGER AS $$
DECLARE
    criteria_count INTEGER;
BEGIN
    SELECT COUNT(*) INTO criteria_count
    FROM custom_eval_criteria
    WHERE set_version_id = NEW.set_version_id;

    IF criteria_count >= 10 THEN
        RAISE EXCEPTION 'Maximum of 10 criteria per version exceeded for version %', NEW.set_version_id;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS enforce_max_criteria_per_version_trigger ON custom_eval_criteria;
CREATE TRIGGER enforce_max_criteria_per_version_trigger
    BEFORE INSERT ON custom_eval_criteria
    FOR EACH ROW
    EXECUTE FUNCTION enforce_max_criteria_per_version();
