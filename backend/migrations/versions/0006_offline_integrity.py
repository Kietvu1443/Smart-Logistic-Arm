"""Keep offline evidence isolated and make product invalidation permanent."""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    op.execute("""
        CREATE FUNCTION guard_offline_evidence() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE mode text;
        BEGIN
            SELECT evidence_mode INTO mode FROM inspections WHERE id = NEW.inspection_id;
            IF (NEW.evidence_source = 'SIMULATED') IS DISTINCT FROM (mode = 'SIMULATED') THEN
                RAISE EXCEPTION 'evidence provenance conflicts with inspection mode' USING ERRCODE = '23514';
            END IF;
            IF mode = 'PHYSICAL' THEN
                RAISE EXCEPTION 'physical evidence is disabled offline' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER guard_offline_measurement BEFORE INSERT ON weight_measurements
            FOR EACH ROW EXECUTE FUNCTION guard_offline_evidence();
    """)
    op.execute("""
        CREATE FUNCTION guard_offline_check() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            PERFORM 1 FROM inspections WHERE id = NEW.inspection_id
                AND evidence_mode = 'SIMULATED' AND NEW.source = 'SIMULATED';
            IF NOT FOUND THEN
                RAISE EXCEPTION 'check is ineligible offline' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER guard_offline_check BEFORE INSERT ON inspection_checks
            FOR EACH ROW EXECUTE FUNCTION guard_offline_check();
    """)
    op.execute("""
        CREATE FUNCTION guard_offline_inspection() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NEW.evidence_mode <> 'PHYSICAL' THEN
                RETURN NEW;
            END IF;
            IF TG_OP = 'INSERT' THEN
                IF NEW.stage = 'TRACKED' AND NEW.operational_status = 'IN_PROGRESS'
                   AND NEW.qr_status = 'PENDING' AND NEW.qr_attempt_count = 0 AND NEW.quality_verdict = 'PENDING'
                   AND NEW.parcel_id IS NULL AND NEW.selected_measurement_id IS NULL
                   AND NEW.requested_destination IS NULL AND NEW.placement_operation_id IS NULL THEN
                    RETURN NEW;
                END IF;
            ELSIF (NEW.operational_status = OLD.operational_status OR NEW.operational_status IN ('HOLD', 'ABORTED'))
               AND (NEW.quality_verdict = OLD.quality_verdict OR (NEW.operational_status = 'HOLD'
                   AND OLD.quality_verdict = 'PENDING' AND NEW.quality_verdict = 'INCONCLUSIVE'))
               AND ROW(NEW.stage, NEW.qr_status, NEW.qr_attempt_count, NEW.parcel_id, NEW.selected_measurement_id,
                       NEW.requested_destination, NEW.placement_operation_id, NEW.confirmed_destination,
                       NEW.confirmation_source, NEW.confirmed_at)
                   IS NOT DISTINCT FROM
                   ROW(OLD.stage, OLD.qr_status, OLD.qr_attempt_count, OLD.parcel_id, OLD.selected_measurement_id,
                       OLD.requested_destination, OLD.placement_operation_id, OLD.confirmed_destination,
                       OLD.confirmation_source, OLD.confirmed_at) THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'physical inspection cannot progress offline' USING ERRCODE = '23514';
        END;
        $$;
        CREATE TRIGGER guard_offline_inspection BEFORE INSERT OR UPDATE ON inspections
            FOR EACH ROW EXECUTE FUNCTION guard_offline_inspection();
    """)
    # Take the parcel and product locks before guard_operation takes the inspection lock.
    # A product update already owns the product lock and only locks downstream operation rows.
    op.execute("""
        CREATE FUNCTION guard_grant_product() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE
            registered_parcel uuid;
            registered_product uuid;
        BEGIN
            IF NEW.authorization_status IS DISTINCT FROM 'AUTHORIZED' THEN
                RETURN NEW;
            END IF;
            SELECT parcel_id INTO registered_parcel FROM inspections
                WHERE id = NEW.resource_id AND brain_id = NEW.principal_id AND evidence_mode = 'SIMULATED';
            IF NOT FOUND THEN
                RAISE EXCEPTION 'sorting authorization requires a simulated inspection' USING ERRCODE = '23514';
            END IF;
            IF registered_parcel IS NOT NULL THEN
                SELECT product_id INTO registered_product FROM parcels WHERE id = registered_parcel FOR UPDATE;
                PERFORM 1 FROM products WHERE id = registered_product AND active FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'product is inactive' USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER guard_grant_product BEFORE INSERT ON operations
            FOR EACH ROW EXECUTE FUNCTION guard_grant_product();

        CREATE FUNCTION lock_deactivation_product() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            PERFORM 1 FROM products WHERE id = OLD.product_id FOR UPDATE;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER guard_deactivation_product_lock BEFORE UPDATE OF status ON parcels
            FOR EACH ROW WHEN (OLD.status = 'ACTIVE' AND NEW.status IN ('INACTIVE', 'RETIRED'))
            EXECUTE FUNCTION lock_deactivation_product();

        CREATE FUNCTION invalidate_product_grants() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            UPDATE operations SET authorization_status = 'INVALIDATED',
                invalidation_reason = 'PRODUCT_DEACTIVATED', reconciliation_required = true
            FROM inspections WHERE operations.resource_id = inspections.id
                AND operations.principal_id = inspections.brain_id AND inspections.product_id = OLD.id
                AND inspections.operational_status IN ('IN_PROGRESS', 'HOLD') AND inspections.confirmed_at IS NULL
                AND operations.authorization_status = 'AUTHORIZED';
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER invalidate_product_grants AFTER UPDATE OF active ON products
            FOR EACH ROW WHEN (OLD.active AND NOT NEW.active) EXECUTE FUNCTION invalidate_product_grants();
    """)
    op.execute("""
        UPDATE operations SET authorization_status = 'INVALIDATED', reconciliation_required = true,
            invalidation_reason = CASE WHEN inspections.evidence_mode = 'PHYSICAL'
                THEN 'PHYSICAL_PROGRESSION_DISABLED' ELSE 'PRODUCT_DEACTIVATED' END
        FROM inspections LEFT JOIN products ON products.id = inspections.product_id
        WHERE operations.resource_id = inspections.id AND operations.principal_id = inspections.brain_id
            AND operations.authorization_status = 'AUTHORIZED' AND inspections.confirmed_at IS NULL
            AND inspections.operational_status IN ('IN_PROGRESS', 'HOLD')
            AND (inspections.evidence_mode = 'PHYSICAL' OR NOT products.active);
    """)


def downgrade():
    for trigger, table in (
        ("invalidate_product_grants", "products"), ("guard_deactivation_product_lock", "parcels"),
        ("guard_grant_product", "operations"), ("guard_offline_inspection", "inspections"),
        ("guard_offline_check", "inspection_checks"), ("guard_offline_measurement", "weight_measurements"),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
    for function in ("invalidate_product_grants", "lock_deactivation_product", "guard_grant_product",
                     "guard_offline_inspection", "guard_offline_check", "guard_offline_evidence"):
        op.execute(f"DROP FUNCTION {function}()")
