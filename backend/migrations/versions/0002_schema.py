"""parcels, inspections, weight_measurements."""

from alembic import op

revision = '0002'
down_revision = '0001'


def upgrade():
    op.execute("""
        CREATE TABLE parcels (
        id UUID NOT NULL,
        public_id VARCHAR(16) NOT NULL,
        product_id UUID NOT NULL,
        status VARCHAR DEFAULT 'ACTIVE' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT parcel_public_id CHECK (public_id ~ '^PKG-[0-9A-HJKMNP-TV-Z]{12}$'),
        CONSTRAINT parcel_status CHECK (status IN ('ACTIVE', 'INACTIVE', 'RETIRED')),
        UNIQUE (public_id),
        FOREIGN KEY(product_id) REFERENCES products (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_parcels_product ON parcels (product_id)
    """)
    op.execute("""
        CREATE TABLE inspections (
        id UUID NOT NULL,
        tracking_id UUID NOT NULL,
        brain_id UUID NOT NULL,
        parcel_id UUID,
        qr_status VARCHAR DEFAULT 'PENDING' NOT NULL,
        qr_attempt_count INTEGER DEFAULT '0' NOT NULL,
        evidence_mode VARCHAR NOT NULL,
        product_id UUID,
        specification_id UUID,
        specification_version INTEGER,
        expected_weight_g grams_12_3,
        tolerance_g grams_12_3,
        selected_measurement_id UUID,
        stage VARCHAR DEFAULT 'TRACKED' NOT NULL,
        operational_status VARCHAR DEFAULT 'IN_PROGRESS' NOT NULL,
        revision INTEGER DEFAULT '0' NOT NULL,
        quality_verdict VARCHAR DEFAULT 'PENDING' NOT NULL,
        requested_destination VARCHAR,
        confirmed_destination VARCHAR,
        placement_operation_id UUID,
        confirmation_source VARCHAR,
        confirmed_at TIMESTAMP WITH TIME ZONE,
        hold_reason VARCHAR,
        reconciliation_event_id UUID,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        finished_at TIMESTAMP WITH TIME ZONE,
        PRIMARY KEY (id),
        CONSTRAINT fk_frozen_specification FOREIGN KEY(specification_id, product_id, specification_version, expected_weight_g, tolerance_g) REFERENCES product_specifications (id, product_id, version, expected_weight_g, tolerance_g) MATCH FULL,
        CONSTRAINT bound_specification CHECK ((parcel_id IS NULL) = (specification_id IS NULL)),
        CONSTRAINT evidence_mode CHECK (evidence_mode IN ('SIMULATED', 'PHYSICAL')),
        CONSTRAINT inspection_counters CHECK (qr_attempt_count >= 0 AND revision >= 0),
        CONSTRAINT operational_status CHECK (operational_status IN ('IN_PROGRESS', 'HOLD', 'COMPLETED', 'ABORTED')),
        CONSTRAINT quality_verdict CHECK (quality_verdict IN ('PENDING', 'PASS', 'REJECT', 'INCONCLUSIVE')),
        CONSTRAINT requested_destination CHECK (requested_destination IN ('A', 'B')),
        CONSTRAINT confirmed_destination CHECK (confirmed_destination IN ('A', 'B')),
        CONSTRAINT destination_evidence CHECK ((confirmed_destination IS NULL AND confirmed_at IS NULL AND confirmation_source IS NULL) OR (confirmed_destination IS NOT NULL AND confirmed_at IS NOT NULL AND placement_operation_id IS NOT NULL AND confirmation_source IS NOT NULL AND ((evidence_mode = 'SIMULATED' AND confirmation_source = 'SIMULATED') OR (evidence_mode = 'PHYSICAL' AND confirmation_source IN ('SENSOR_CONFIRMED', 'OPERATOR_CONFIRMED'))))),
        CONSTRAINT inspection_finish_time CHECK ((operational_status IN ('COMPLETED', 'ABORTED')) = (finished_at IS NOT NULL)),
        CONSTRAINT completion_destination CHECK (operational_status <> 'COMPLETED' OR (requested_destination IS NOT NULL AND confirmed_destination IS NOT NULL AND requested_destination = confirmed_destination AND quality_verdict IN ('PASS', 'REJECT'))),
        UNIQUE (tracking_id),
        FOREIGN KEY(brain_id) REFERENCES principals (id),
        FOREIGN KEY(parcel_id) REFERENCES parcels (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_inspections_parcel_history ON inspections (parcel_id, created_at DESC)
    """)
    op.execute("""
        CREATE INDEX ix_inspections_work_queue ON inspections (operational_status, updated_at)
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_unfinished_brain ON inspections (brain_id) WHERE operational_status IN ('IN_PROGRESS', 'HOLD')
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_unfinished_parcel ON inspections (parcel_id) WHERE operational_status IN ('IN_PROGRESS', 'HOLD')
    """)
    op.execute("""
        CREATE TABLE weight_measurements (
        id UUID NOT NULL,
        inspection_id UUID NOT NULL,
        session_token VARCHAR(32) NOT NULL,
        scale_cycle_token VARCHAR(32) NOT NULL,
        sample_token VARCHAR(32) NOT NULL,
        measured_weight_g grams_12_3 NOT NULL,
        stable BOOLEAN NOT NULL,
        evidence_source VARCHAR NOT NULL,
        captured_at TIMESTAMP WITH TIME ZONE NOT NULL,
        persisted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_inspection_measurement UNIQUE (inspection_id, id),
        CONSTRAINT uq_firmware_sample UNIQUE (inspection_id, session_token, scale_cycle_token, sample_token),
        CONSTRAINT firmware_tokens CHECK (session_token ~ '^[0-9a-f]{32}$' AND scale_cycle_token ~ '^[0-9a-f]{32}$' AND sample_token ~ '^[0-9a-f]{32}$'),
        CONSTRAINT nonnegative_measurement CHECK (measured_weight_g >= 0),
        CONSTRAINT measurement_source CHECK (evidence_source IN ('SIMULATED', 'SENSOR')),
        FOREIGN KEY(inspection_id) REFERENCES inspections (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_measurements_history ON weight_measurements (inspection_id, captured_at)
    """)
    op.execute("""
        ALTER TABLE inspections ADD CONSTRAINT fk_inspection_selected_measurement FOREIGN KEY(id, selected_measurement_id) REFERENCES weight_measurements (inspection_id, id)
    """)


def downgrade():
    op.drop_constraint("fk_inspection_selected_measurement", "inspections", type_="foreignkey")
    op.drop_table("weight_measurements")
    op.drop_table("inspections")
    op.drop_table("parcels")
