"""Runtime privileges and cross-row integrity rules."""

from alembic import op

revision = "0004"
down_revision = "0003"

APPEND_ONLY = (
    "product_specifications", "weight_measurements", "inspection_checks",
    "system_events", "audit_events",
)
MUTABLE = ("principals", "credentials", "products", "parcels", "inspections", "operations")


def upgrade():
    for table in APPEND_ONLY:
        op.execute(f"GRANT SELECT, INSERT ON {table} TO kilo_runtime")
    for table in MUTABLE:
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO kilo_runtime")

    op.execute("""
        CREATE FUNCTION guard_inspection() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF OLD.operational_status IN ('COMPLETED', 'ABORTED') THEN
                    RAISE EXCEPTION 'finalized inspection is immutable' USING ERRCODE = '23514';
                END IF;
                IF ROW(NEW.id, NEW.brain_id, NEW.tracking_id, NEW.evidence_mode)
                   IS DISTINCT FROM ROW(OLD.id, OLD.brain_id, OLD.tracking_id, OLD.evidence_mode) THEN
                    RAISE EXCEPTION 'inspection identity is immutable' USING ERRCODE = '23514';
                END IF;
                IF OLD.parcel_id IS NOT NULL AND
                   ROW(NEW.parcel_id, NEW.product_id, NEW.specification_id,
                       NEW.specification_version, NEW.expected_weight_g, NEW.tolerance_g)
                   IS DISTINCT FROM
                   ROW(OLD.parcel_id, OLD.product_id, OLD.specification_id,
                       OLD.specification_version, OLD.expected_weight_g, OLD.tolerance_g) THEN
                    RAISE EXCEPTION 'frozen reference is immutable' USING ERRCODE = '23514';
                END IF;
                IF OLD.requested_destination IS NOT NULL AND
                   NEW.requested_destination IS DISTINCT FROM OLD.requested_destination THEN
                    RAISE EXCEPTION 'requested destination is immutable' USING ERRCODE = '23514';
                END IF;
            END IF;

            IF NEW.parcel_id IS NOT NULL AND (TG_OP = 'INSERT' OR OLD.parcel_id IS NULL) THEN
                PERFORM 1 FROM parcels JOIN products ON products.id = parcels.product_id
                    WHERE parcels.id = NEW.parcel_id AND parcels.status = 'ACTIVE'
                    AND products.id = NEW.product_id AND products.active
                    FOR UPDATE OF parcels, products;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'parcel cannot bind to this product' USING ERRCODE = '23514';
                END IF;
            END IF;

            IF NEW.selected_measurement_id IS NOT NULL THEN
                PERFORM 1 FROM weight_measurements
                    WHERE id = NEW.selected_measurement_id AND inspection_id = NEW.id AND stable
                    AND evidence_source = CASE NEW.evidence_mode
                        WHEN 'SIMULATED' THEN 'SIMULATED' ELSE 'SENSOR' END;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'selected measurement is ineligible' USING ERRCODE = '23514';
                END IF;
            END IF;

            IF NEW.quality_verdict = 'PASS' AND (
                NEW.parcel_id IS NULL OR NEW.selected_measurement_id IS NULL OR
                EXISTS (SELECT 1 FROM inspection_checks
                        WHERE inspection_id = NEW.id AND status = 'FAIL') OR
                (SELECT count(DISTINCT check_type) FROM inspection_checks
                 WHERE inspection_id = NEW.id AND status = 'PASS'
                 AND (check_type <> 'WEIGHT' OR measurement_id = NEW.selected_measurement_id)) <> 3
            ) THEN
                RAISE EXCEPTION 'inspection lacks passing evidence' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER guard_inspection BEFORE INSERT OR UPDATE ON inspections
            FOR EACH ROW EXECUTE FUNCTION guard_inspection();
    """)
    op.execute("""
        CREATE FUNCTION guard_evidence() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE parent inspections%ROWTYPE;
        BEGIN
            SELECT * INTO parent FROM inspections WHERE id = NEW.inspection_id FOR UPDATE;
            IF parent.operational_status IN ('COMPLETED', 'ABORTED') THEN
                RAISE EXCEPTION 'finalized inspection cannot accept evidence' USING ERRCODE = '23514';
            END IF;
            IF TG_TABLE_NAME = 'inspection_checks' THEN
                IF NEW.status IN ('PASS', 'FAIL')
                   AND (NEW.source = 'SIMULATED') <> (parent.evidence_mode = 'SIMULATED') THEN
                    RAISE EXCEPTION 'check provenance conflicts with inspection mode'
                        USING ERRCODE = '23514';
                END IF;
                IF NEW.measurement_id IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM weight_measurements WHERE id = NEW.measurement_id
                    AND inspection_id = NEW.inspection_id AND evidence_source = NEW.source
                    AND (stable OR NEW.status NOT IN ('PASS', 'FAIL'))
                ) THEN
                    RAISE EXCEPTION 'check does not match measurement provenance'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER guard_measurement BEFORE INSERT ON weight_measurements
            FOR EACH ROW EXECUTE FUNCTION guard_evidence();
        CREATE TRIGGER guard_check BEFORE INSERT ON inspection_checks
            FOR EACH ROW EXECUTE FUNCTION guard_evidence();
    """)
    op.execute("""
        CREATE FUNCTION guard_parcel() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id OR NEW.public_id IS DISTINCT FROM OLD.public_id
               OR (OLD.status = 'RETIRED' AND NEW.status <> 'RETIRED') THEN
                RAISE EXCEPTION 'parcel identity or retirement is permanent' USING ERRCODE = '23514';
            END IF;
            IF NEW.product_id <> OLD.product_id AND EXISTS (
                SELECT 1 FROM inspections WHERE parcel_id = OLD.id
                AND operational_status IN ('IN_PROGRESS', 'HOLD')
            ) THEN
                RAISE EXCEPTION 'parcel has an unfinished inspection' USING ERRCODE = '23514';
            END IF;
            IF OLD.status = 'ACTIVE' AND NEW.status IN ('INACTIVE', 'RETIRED') THEN
                UPDATE operations SET authorization_status = 'INVALIDATED',
                    invalidation_reason = 'PARCEL_DEACTIVATED', reconciliation_required = true
                FROM inspections WHERE operations.resource_id = inspections.id
                    AND operations.principal_id = inspections.brain_id
                    AND inspections.parcel_id = OLD.id AND inspections.confirmed_at IS NULL
                    AND operations.authorization_status = 'AUTHORIZED';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER guard_parcel BEFORE UPDATE ON parcels
            FOR EACH ROW EXECUTE FUNCTION guard_parcel();
    """)
    op.execute("""
        CREATE FUNCTION guard_operation() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE registered_parcel uuid;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF ROW(NEW.principal_id, NEW.operation_id, NEW.action, NEW.request_digest,
                       NEW.resource_id, NEW.response, NEW.completed_at)
                   IS DISTINCT FROM
                   ROW(OLD.principal_id, OLD.operation_id, OLD.action, OLD.request_digest,
                       OLD.resource_id, OLD.response, OLD.completed_at)
                   OR (
                       OLD.authorization_status IS DISTINCT FROM NEW.authorization_status
                       AND NOT (OLD.authorization_status IS NOT DISTINCT FROM 'AUTHORIZED'
                                AND NEW.authorization_status IS NOT DISTINCT FROM 'INVALIDATED')
                   )
                   OR (OLD.authorization_status = 'INVALIDATED'
                       AND NEW.invalidation_reason IS DISTINCT FROM OLD.invalidation_reason) THEN
                    RAISE EXCEPTION 'operation result and invalidation history are immutable'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END IF;
            IF NEW.authorization_status = 'AUTHORIZED' THEN
                SELECT parcel_id INTO registered_parcel FROM inspections
                    WHERE id = NEW.resource_id AND brain_id = NEW.principal_id;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'sorting authorization requires its inspection'
                        USING ERRCODE = '23514';
                END IF;
                IF registered_parcel IS NOT NULL THEN
                    PERFORM 1 FROM parcels WHERE id = registered_parcel AND status = 'ACTIVE'
                        FOR UPDATE;
                    IF NOT FOUND THEN
                        RAISE EXCEPTION 'parcel is inactive' USING ERRCODE = '23514';
                    END IF;
                END IF;
                PERFORM 1 FROM inspections
                    WHERE id = NEW.resource_id AND brain_id = NEW.principal_id
                    AND parcel_id IS NOT DISTINCT FROM registered_parcel
                    AND operational_status = 'IN_PROGRESS'
                    AND quality_verdict IN ('PASS', 'REJECT') FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'inspection is ineligible for sorting' USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER guard_operation BEFORE INSERT OR UPDATE ON operations
            FOR EACH ROW EXECUTE FUNCTION guard_operation();
    """)
    # Sorting state is nullable for non-sorting operations. Require a definitely valid state.
    op.execute("""
        ALTER TABLE operations ADD CONSTRAINT definite_authorization_state
        CHECK (authorization_status IS NOT NULL OR
               (invalidation_reason IS NULL AND NOT reconciliation_required))
    """)


def downgrade():
    op.drop_constraint("definite_authorization_state", "operations", type_="check")
    for trigger, table in (
        ("guard_operation", "operations"), ("guard_parcel", "parcels"),
        ("guard_check", "inspection_checks"), ("guard_measurement", "weight_measurements"),
        ("guard_inspection", "inspections"),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
    for function in ("guard_operation", "guard_parcel", "guard_evidence", "guard_inspection"):
        op.execute(f"DROP FUNCTION {function}()")
    for table in (*APPEND_ONLY, *MUTABLE):
        op.execute(f"REVOKE ALL ON {table} FROM kilo_runtime")
