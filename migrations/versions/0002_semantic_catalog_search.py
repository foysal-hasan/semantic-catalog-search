"""Semantic catalog search: products with their words and embeddings, searches, labels and reports."""

from alembic import op

revision = "semantic_catalog_search_01"
down_revision = "0001"

TABLES = (
    "catalog_search_catalogs", "catalog_search_products", "catalog_search_words", "catalog_search_log",
    "catalog_search_vectors", "catalog_search_readings", "catalog_search_labels", "catalog_search_reports",
)


def upgrade() -> None:
    op.execute("""
    CREATE TABLE catalog_search_catalogs (
        org_id uuid PRIMARY KEY REFERENCES organizations ON DELETE CASCADE,
        version int NOT NULL DEFAULT 0,
        run int NOT NULL DEFAULT 1,
        upload text,
        import_error text,
        products int NOT NULL DEFAULT 0,
        average_length float8 NOT NULL DEFAULT 1,
        colors text[] NOT NULL DEFAULT '{}',
        brands text[] NOT NULL DEFAULT '{}',
        categories text[] NOT NULL DEFAULT '{}',
        embedded int NOT NULL DEFAULT 0,
        embedding boolean NOT NULL DEFAULT false,
        updated_by text,
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE catalog_search_products (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        version int NOT NULL,
        position int NOT NULL,
        sku text NOT NULL,
        title text NOT NULL,
        description text NOT NULL,
        category text NOT NULL,
        brand text NOT NULL,
        color text NOT NULL,
        price numeric,
        rating numeric,
        stock numeric,
        tags text NOT NULL,
        terms text[] NOT NULL,
        weights float8[] NOT NULL,
        unsaid text[] NOT NULL,
        length float8 NOT NULL,
        embedding vector(384),
        UNIQUE (org_id, sku)
    );
    CREATE INDEX ON catalog_search_products (org_id, id) WHERE embedding IS NULL;
    CREATE TABLE catalog_search_words (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        stem text NOT NULL,
        surface text NOT NULL,
        products int NOT NULL,
        PRIMARY KEY (org_id, stem)
    );
    CREATE INDEX ON catalog_search_words (org_id, length(stem));
    CREATE TABLE catalog_search_log (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        query text NOT NULL,
        times int NOT NULL DEFAULT 1,
        results int NOT NULL,
        last_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (org_id, query)
    );
    CREATE INDEX ON catalog_search_log (org_id, last_at DESC);
    CREATE TABLE catalog_search_vectors (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        text text NOT NULL,
        embedding vector(384),
        used_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (org_id, text)
    );
    CREATE INDEX ON catalog_search_vectors (org_id, used_at DESC);
    CREATE TABLE catalog_search_readings (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        query text NOT NULL,
        version int NOT NULL,
        run int NOT NULL DEFAULT 1,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        result jsonb NOT NULL DEFAULT '{}',
        error text,
        requested_by text NOT NULL,
        updated_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (org_id, query)
    );
    CREATE INDEX ON catalog_search_readings (org_id, updated_at DESC);
    CREATE TABLE catalog_search_labels (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        query text NOT NULL,
        sku text NOT NULL,
        grade smallint NOT NULL CHECK (grade BETWEEN 0 AND 2),
        labelled_by text NOT NULL,
        labelled_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (org_id, query, sku)
    );
    CREATE TABLE catalog_search_reports (
        org_id uuid PRIMARY KEY REFERENCES organizations ON DELETE CASCADE,
        run int NOT NULL DEFAULT 1,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        result jsonb NOT NULL DEFAULT '{}',
        error text,
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON {table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(reversed(TABLES))}")
