CREATE TABLE IF NOT EXISTS Product_Images (
    product_image_id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES Products(product_id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    image_url TEXT NOT NULL,
    alt_text TEXT NOT NULL DEFAULT '',
    is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
    UNIQUE (product_id, position)
);

CREATE TABLE IF NOT EXISTS App_Catalog_Genres (
    genre_id INTEGER PRIMARY KEY,
    genre_slug TEXT NOT NULL UNIQUE,
    genre_name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS App_Catalog_Category_Audiences (
    category_id INTEGER NOT NULL REFERENCES Categories(category_id) ON DELETE CASCADE,
    genre_id INTEGER NOT NULL REFERENCES App_Catalog_Genres(genre_id) ON DELETE CASCADE,
    PRIMARY KEY (category_id, genre_id)
);

CREATE TABLE IF NOT EXISTS App_Modules (
    module_id INTEGER PRIMARY KEY,
    module_key TEXT NOT NULL UNIQUE,
    module_name TEXT NOT NULL,
    description TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('core', 'integration')),
    installed INTEGER NOT NULL DEFAULT 0 CHECK (installed IN (0, 1))
);

CREATE TABLE IF NOT EXISTS App_Audit_Log (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS App_Metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS Checkout_Sessions (
    checkout_id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    customer_email TEXT NOT NULL,
    customer_phone TEXT NOT NULL,
    shipping_address TEXT NOT NULL,
    shipping_state TEXT NOT NULL,
    shipping_city TEXT NOT NULL,
    shipping_postal_code TEXT NOT NULL,
    items_json TEXT NOT NULL,
    subtotal NUMERIC NOT NULL,
    shipping_amount NUMERIC NOT NULL,
    grand_total NUMERIC NOT NULL,
    status TEXT NOT NULL,
    provider_order_id TEXT UNIQUE,
    provider_payment_id TEXT,
    order_id INTEGER REFERENCES Orders(order_id)
);

CREATE TABLE IF NOT EXISTS App_Order_Status_History (
    status_history_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES Orders(order_id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    actor TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS App_Order_Item_Allocations (
    order_item_id INTEGER PRIMARY KEY REFERENCES Order_Items(order_item_id) ON DELETE CASCADE,
    location_id INTEGER NOT NULL REFERENCES Locations(location_id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    allocated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS App_Order_Exchanges (
    exchange_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES Orders(order_id),
    status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    received_at TEXT,
    inspected_at TEXT,
    inspection_result TEXT NOT NULL DEFAULT '',
    replacement_order_id INTEGER REFERENCES Orders(order_id),
    UNIQUE (replacement_order_id)
);

CREATE TABLE IF NOT EXISTS App_Order_Exchange_Items (
    exchange_id INTEGER NOT NULL REFERENCES App_Order_Exchanges(exchange_id) ON DELETE CASCADE,
    order_item_id INTEGER NOT NULL REFERENCES Order_Items(order_item_id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (exchange_id, order_item_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_product_variants_sku ON Product_Variants(sku);
CREATE INDEX IF NOT EXISTS idx_product_variants_product_status ON Product_Variants(product_id, variant_status);
CREATE INDEX IF NOT EXISTS idx_inventory_balances_location ON Inventory_Balances(location_id, variant_id);
CREATE INDEX IF NOT EXISTS idx_orders_created_payment ON Orders(created_at, payment_status);
CREATE INDEX IF NOT EXISTS idx_customers_email ON Customers(email COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_checkout_sessions_status ON Checkout_Sessions(status, created_at);
CREATE INDEX IF NOT EXISTS idx_order_status_history_order ON App_Order_Status_History(order_id, status_history_id);
CREATE INDEX IF NOT EXISTS idx_order_exchanges_order ON App_Order_Exchanges(order_id, exchange_id);
