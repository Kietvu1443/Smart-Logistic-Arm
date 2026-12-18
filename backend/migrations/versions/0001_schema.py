"""principals, credentials, products, product_specifications."""

from alembic import op

revision = '0001'
down_revision = None


def upgrade():
    op.execute("""
        CREATE DOMAIN grams_12_3 AS numeric CHECK (VALUE > -1000000000 AND VALUE < 1000000000 AND scale(VALUE) <= 3)
    """)
    op.execute("""
        CREATE TABLE principals (
        id UUID NOT NULL,
        username VARCHAR(128) NOT NULL,
        role VARCHAR NOT NULL,
        enabled BOOLEAN DEFAULT true NOT NULL,
        password_hash VARCHAR,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT principal_role CHECK (role IN ('ADMIN', 'OPERATOR', 'BRAIN')),
        CONSTRAINT principal_username CHECK (username <> '' AND username = lower(btrim(username))),
        CONSTRAINT principal_password CHECK ((role = 'BRAIN') = (password_hash IS NULL)),
        UNIQUE (username)
        )
    """)
    op.execute("""
        CREATE TABLE credentials (
        id UUID NOT NULL,
        principal_id UUID NOT NULL,
        kind VARCHAR NOT NULL,
        credential_hash VARCHAR NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE,
        revoked_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT credential_kind CHECK (kind IN ('SESSION', 'MACHINE')),
        CONSTRAINT session_expiry CHECK (kind <> 'SESSION' OR expires_at IS NOT NULL),
        FOREIGN KEY(principal_id) REFERENCES principals (id),
        UNIQUE (credential_hash)
        )
    """)
    op.execute("""
        CREATE INDEX ix_credentials_principal ON credentials (principal_id)
    """)
    op.execute("""
        CREATE TABLE products (
        id UUID NOT NULL,
        sku VARCHAR(128) NOT NULL,
        name VARCHAR NOT NULL,
        active BOOLEAN DEFAULT true NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT normalized_sku CHECK (sku <> '' AND sku = upper(btrim(sku))),
        CONSTRAINT product_name CHECK (btrim(name) <> ''),
        UNIQUE (sku)
        )
    """)
    op.execute("""
        CREATE TABLE product_specifications (
        id UUID NOT NULL,
        product_id UUID NOT NULL,
        version INTEGER NOT NULL,
        expected_weight_g grams_12_3 NOT NULL,
        tolerance_g grams_12_3 NOT NULL,
        created_by UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        reason TEXT NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_specification_version UNIQUE (product_id, version),
        CONSTRAINT uq_specification_snapshot UNIQUE (id, product_id, version, expected_weight_g, tolerance_g),
        CONSTRAINT valid_specification CHECK (version > 0 AND expected_weight_g > 0 AND tolerance_g >= 0),
        CONSTRAINT specification_reason CHECK (btrim(reason) <> ''),
        FOREIGN KEY(product_id) REFERENCES products (id),
        FOREIGN KEY(created_by) REFERENCES principals (id)
        )
    """)


def downgrade():
    op.drop_table("product_specifications")
    op.drop_table("products")
    op.drop_table("credentials")
    op.drop_table("principals")
    op.execute("DROP DOMAIN grams_12_3")
