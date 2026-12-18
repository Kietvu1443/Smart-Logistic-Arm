"""inspection_checks, system_events, audit_events, operations."""

from alembic import op

revision = '0003'
down_revision = '0002'


def upgrade():
    op.execute("""
        CREATE TABLE inspection_checks (
        id UUID NOT NULL,
        inspection_id UUID NOT NULL,
        check_type VARCHAR NOT NULL,
        status VARCHAR NOT NULL,
        reason_code VARCHAR NOT NULL,
        source VARCHAR NOT NULL,
        measurement_id UUID,
        confidence NUMERIC,
        model_version VARCHAR,
        evidence_ref VARCHAR,
        metadata JSONB DEFAULT '{}'::jsonb NOT NULL,
        captured_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT fk_check_measurement FOREIGN KEY(inspection_id, measurement_id) REFERENCES weight_measurements (inspection_id, id),
        CONSTRAINT check_type CHECK (check_type IN ('QR', 'WEIGHT', 'DAMAGE')),
        CONSTRAINT check_status CHECK (status IN ('PASS', 'FAIL', 'UNKNOWN', 'NOT_APPLICABLE')),
        CONSTRAINT check_provenance CHECK (source = 'SIMULATED' OR (check_type = 'WEIGHT' AND source = 'SENSOR') OR (check_type = 'QR' AND source = 'CAMERA') OR (check_type = 'DAMAGE' AND source IN ('MODEL', 'OPERATOR'))),
        CONSTRAINT evaluated_weight_measurement CHECK ((measurement_id IS NULL OR check_type = 'WEIGHT') AND (check_type <> 'WEIGHT' OR status NOT IN ('PASS', 'FAIL') OR measurement_id IS NOT NULL)),
        CONSTRAINT check_confidence CHECK (confidence BETWEEN 0 AND 1),
        FOREIGN KEY(inspection_id) REFERENCES inspections (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_checks_history ON inspection_checks (inspection_id, captured_at)
    """)
    op.execute("""
        CREATE TABLE system_events (
        id UUID NOT NULL,
        inspection_id UUID,
        operation_id UUID,
        actor_id UUID,
        event_type VARCHAR NOT NULL,
        severity VARCHAR NOT NULL,
        details JSONB DEFAULT '{}'::jsonb NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT bounded_event_details CHECK (jsonb_typeof(details) = 'object' AND octet_length(details::text) <= 16384),
        FOREIGN KEY(inspection_id) REFERENCES inspections (id),
        FOREIGN KEY(actor_id) REFERENCES principals (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_events_history ON system_events (inspection_id, event_type, created_at)
    """)
    op.execute("""
        CREATE TABLE audit_events (
        id UUID NOT NULL,
        actor_id UUID NOT NULL,
        action VARCHAR NOT NULL,
        entity_type VARCHAR NOT NULL,
        entity_id UUID NOT NULL,
        previous_values JSONB,
        new_values JSONB,
        reason TEXT NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT audit_reason CHECK (btrim(reason) <> ''),
        FOREIGN KEY(actor_id) REFERENCES principals (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_audit_entity ON audit_events (entity_type, entity_id, created_at)
    """)
    op.execute("""
        CREATE TABLE operations (
        principal_id UUID NOT NULL,
        operation_id UUID NOT NULL,
        action VARCHAR NOT NULL,
        request_digest VARCHAR NOT NULL,
        resource_id UUID,
        response JSONB NOT NULL,
        completed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        authorization_status VARCHAR,
        invalidation_reason VARCHAR,
        reconciliation_required BOOLEAN DEFAULT false NOT NULL,
        PRIMARY KEY (principal_id, operation_id),
        CONSTRAINT uq_operation_resource UNIQUE (principal_id, operation_id, resource_id),
        CONSTRAINT operation_authorization_state CHECK ((authorization_status IS NULL AND invalidation_reason IS NULL AND NOT reconciliation_required) OR (authorization_status = 'AUTHORIZED' AND resource_id IS NOT NULL AND invalidation_reason IS NULL AND NOT reconciliation_required) OR (authorization_status = 'INVALIDATED' AND resource_id IS NOT NULL AND invalidation_reason IS NOT NULL)),
        FOREIGN KEY(principal_id) REFERENCES principals (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_outstanding_authorization ON operations (resource_id) WHERE authorization_status = 'AUTHORIZED'
    """)
    op.execute("""
        ALTER TABLE inspections ADD CONSTRAINT fk_inspection_placement_operation FOREIGN KEY(brain_id, placement_operation_id, id) REFERENCES operations (principal_id, operation_id, resource_id)
    """)
    op.execute("""
        ALTER TABLE inspections ADD CONSTRAINT fk_reconciliation_event FOREIGN KEY(reconciliation_event_id) REFERENCES system_events (id)
    """)


def downgrade():
    op.drop_constraint("fk_reconciliation_event", "inspections", type_="foreignkey")
    op.drop_constraint("fk_inspection_placement_operation", "inspections", type_="foreignkey")
    op.drop_table("operations")
    op.drop_table("audit_events")
    op.drop_table("system_events")
    op.drop_table("inspection_checks")
