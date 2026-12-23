#!/usr/bin/env python3
"""Small, dependency-free REST API for local commerce development."""

from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import shutil
import tempfile
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse


ROOT = Path(__file__).resolve().parents[1]
MODULE_SETTINGS = {
    "razorpay": {
        "RAZORPAY_KEY_ID",
        "RAZORPAY_KEY_SECRET",
    },
    "delhivery": {
        "DELHIVERY_API_TOKEN",
        "DELHIVERY_PICKUP_NAME",
        "DELHIVERY_API_URL",
        "DELHIVERY_LABEL_API_URL",
    },
}
MODULE_PUBLIC_SETTINGS = {
    "razorpay": {"RAZORPAY_KEY_ID"},
    "delhivery": {"DELHIVERY_PICKUP_NAME", "DELHIVERY_API_URL"},
}
MODULE_CONFIG_LOCK = threading.Lock()
MODULE_ENV_OVERRIDE_KEYS = {
    key for keys in MODULE_SETTINGS.values() for key in keys if key in os.environ
}
MODULE_CONFIG_PATH = Path(
    os.environ.get(
        "DASATA_MODULE_CONFIG_PATH",
        Path.home() / ".config" / "dasata" / "module-settings.json",
    )
).expanduser()


def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


load_dotenv(ROOT / ".env")
DB_PATH = Path(os.environ.get("DASATA_DB_PATH", ROOT / "data" / "fashion_ecommerce.sqlite3"))
SCHEMA_PATH = Path(__file__).with_name("target_schema.sql")
ADMIN_TOKEN = os.environ.get("DASATA_ADMIN_TOKEN", "")
ALLOWED_ORIGINS = {
    origin.strip()
    for origin in os.environ.get(
        "DASATA_ALLOWED_ORIGINS",
        "http://localhost:8000,http://127.0.0.1:8000",
    ).split(",")
    if origin.strip()
}
FREE_SHIPPING_PAISE = 100_000
SHIPPING_FEE_PAISE = 8_000
MAX_REQUEST_BYTES = 6_000_000

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("dasata.api")


def load_module_config() -> None:
    if MODULE_CONFIG_PATH.is_symlink():
        raise RuntimeError("Module settings file must not be a symbolic link.")
    if not MODULE_CONFIG_PATH.exists():
        return
    if MODULE_CONFIG_PATH.parent.stat().st_mode & 0o077:
        raise RuntimeError("Module settings directory must be accessible only to its owner.")
    if MODULE_CONFIG_PATH.stat().st_mode & 0o077:
        MODULE_CONFIG_PATH.chmod(0o600)
    try:
        settings = json.loads(MODULE_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError("Could not load module settings file.") from error
    if not isinstance(settings, dict):
        raise RuntimeError("Module settings file must contain a JSON object.")
    allowed = set().union(*MODULE_SETTINGS.values())
    if any(key not in allowed or not isinstance(value, str) for key, value in settings.items()):
        raise RuntimeError("Module settings file contains unsupported settings.")
    for key, value in settings.items():
        if key not in MODULE_ENV_OVERRIDE_KEYS:
            os.environ[key] = value


load_module_config()


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=10)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 10000")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def initialize_database() -> None:
    default_db = ROOT / "data" / "fashion_ecommerce.sqlite3"
    if DB_PATH.resolve() != default_db.resolve() and not DB_PATH.exists():
        if not default_db.is_file():
            raise FileNotFoundError(f"Fashion Ecommerce database template not found: {default_db}")
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(default_db, DB_PATH)
    with connect() as db:
        db.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _ensure_column(db, "Products", "additional_information", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(db, "Products", "badge", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(db, "Products", "rating", "REAL NOT NULL DEFAULT 0")
        _ensure_column(db, "Products", "reviews", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(db, "Locations", "address", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(db, "Orders", "shipping_address", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(db, "Orders", "shipping_postal_code", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(db, "Orders", "shipping_state", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(db, "Orders", "fulfillment_location_id", "INTEGER REFERENCES Locations(location_id)")
        _ensure_column(db, "Checkout_Sessions", "shipping_state", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(db, "Payments", "provider_order_id", "TEXT")
        _ensure_column(db, "Support_Tickets", "subject", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(db, "Support_Tickets", "message", "TEXT NOT NULL DEFAULT ''")
        module_columns = {row["name"] for row in db.execute("PRAGMA table_info(App_Modules)")}
        if "module_key" in module_columns:
            modules = [
                ("catalog", "Product catalog", "Products, categories, descriptions, and INR pricing.", "core", 1),
                ("inventory", "Inventory management", "Stock levels, audited movements, and location tracking.", "core", 1),
                ("orders", "Orders & customers", "Customer records, order history, and fulfilment status.", "core", 1),
                ("customer-service", "Customer service", "Support cases and resolution tracking.", "core", 1),
                ("analytics", "Sales analytics", "Paid-order reporting and live operations overview.", "core", 1),
                ("razorpay", "Razorpay payments", "Razorpay checkout and server-side payment verification.", "integration", 0),
                ("delhivery", "Delhivery shipping", "Delhivery shipment booking and tracking.", "integration", 0),
            ]
            db.executemany(
                """INSERT OR IGNORE INTO App_Modules (module_key,module_name,description,kind,installed)
                   VALUES (?,?,?,?,?)""",
                modules,
            )
        else:
            modules = [
                ("catalog", "Product catalog", "Products, categories, descriptions, and INR pricing.", "core", 1),
                ("inventory", "Inventory management", "Stock levels, audited movements, and location tracking.", "core", 1),
                ("orders", "Orders & customers", "Customer records, order history, and fulfilment status.", "core", 1),
                ("customer-service", "Customer service", "Support cases and resolution tracking.", "core", 1),
                ("analytics", "Sales analytics", "Paid-order reporting and live operations overview.", "core", 1),
                ("razorpay", "Razorpay payments", "Razorpay checkout and server-side payment verification.", "integration", 0),
                ("delhivery", "Delhivery shipping", "Delhivery shipment booking and tracking.", "integration", 0),
            ]
            db.executemany(
                """INSERT OR IGNORE INTO App_Modules (module_id,module_name,description,kind,installed)
                   VALUES (?,?,?,?,?)""",
                modules,
            )
        genre_columns = {row["name"] for row in db.execute("PRAGMA table_info(App_Catalog_Genres)")}
        if "genre_slug" in genre_columns:
            db.execute(
                "INSERT OR IGNORE INTO App_Catalog_Genres (genre_slug,genre_name) VALUES ('unassigned','Unassigned')"
            )
        else:
            db.execute(
                "INSERT OR IGNORE INTO App_Catalog_Genres (genre_id,genre_name) VALUES ('unassigned','Unassigned')"
            )
        _migrate_legacy_database(db)
        _migrate_order_lifecycle(db)
    _migrate_numeric_entity_ids()


def _quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _migrate_numeric_entity_ids() -> None:
    marker = "numeric_entity_ids_v1"
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA busy_timeout = 10000")
        if db.execute(
            "SELECT 1 FROM App_Metadata WHERE key=?", (marker,)
        ).fetchone():
            return

        table_names = [
            row["name"]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        table_set = set(table_names)
        primary_id_columns: dict[str, str] = {}
        table_columns: dict[str, list[sqlite3.Row]] = {}
        for table in table_names:
            columns = db.execute(f"PRAGMA table_info({_quote_identifier(table)})").fetchall()
            table_columns[table] = columns
            primary_keys = [column for column in columns if column["pk"]]
            if (
                len(primary_keys) == 1
                and primary_keys[0]["name"].endswith("_id")
                and "INT" not in primary_keys[0]["type"].upper()
            ):
                primary_id_columns[table] = primary_keys[0]["name"]

        if not primary_id_columns:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO App_Metadata(key,value) VALUES(?,?)", (marker, "complete"))
            db.commit()
            return

        id_maps: dict[str, dict[str, int]] = {}
        for table, column in primary_id_columns.items():
            quoted_table = _quote_identifier(table)
            quoted_column = _quote_identifier(column)
            values = db.execute(
                f"SELECT {quoted_column} FROM {quoted_table} ORDER BY {quoted_column}"
            ).fetchall()
            id_maps[table] = {
                str(row[0]): index for index, row in enumerate(values, start=1)
            }

        backup_path = DB_PATH.with_name(DB_PATH.name + ".pre-numeric-ids.bak")
        if not backup_path.exists():
            descriptor, temporary_backup = tempfile.mkstemp(
                prefix=".numeric-id-backup.", dir=DB_PATH.parent
            )
            os.close(descriptor)
            try:
                backup_db = sqlite3.connect(temporary_backup)
                try:
                    db.backup(backup_db)
                finally:
                    backup_db.close()
                os.replace(temporary_backup, backup_path)
            except Exception:
                Path(temporary_backup).unlink(missing_ok=True)
                raise

        changed_columns: dict[str, set[str]] = {
            table: {column} for table, column in primary_id_columns.items()
        }
        foreign_keys: dict[str, list[sqlite3.Row]] = {}
        rebuild_tables = set(primary_id_columns)
        for table in table_names:
            refs = db.execute(f"PRAGMA foreign_key_list({_quote_identifier(table)})").fetchall()
            foreign_keys[table] = refs
            for ref in refs:
                parent = ref["table"]
                parent_column = ref["to"]
                if parent in id_maps and (
                    parent_column == primary_id_columns[parent]
                    or parent_column is None
                ):
                    changed_columns.setdefault(table, set()).add(ref["from"])
                    rebuild_tables.add(table)

        genre_ids = id_maps.get("App_Catalog_Genres", {})
        genre_values: dict[str, int] = dict(genre_ids)
        if "App_Catalog_Genres" in table_set:
            genre_columns = {column["name"] for column in table_columns["App_Catalog_Genres"]}
            if "genre_slug" in genre_columns:
                genre_values.update({
                    str(row["genre_slug"]): genre_ids.get(
                        str(row["genre_id"]), row["genre_id"]
                    )
                    for row in db.execute(
                        "SELECT genre_id,genre_slug FROM App_Catalog_Genres"
                    )
                })
            genre_values.update({
                str(row["genre_id"]): genre_ids.get(
                    str(row["genre_id"]), row["genre_id"]
                )
                for row in db.execute("SELECT genre_id FROM App_Catalog_Genres")
            })
        product_audience = next(
            (column for column in table_columns.get("Products", []) if column["name"] == "audience"),
            None,
        )
        if product_audience and "INT" not in product_audience["type"].upper():
            changed_columns.setdefault("Products", set()).add("audience")
            rebuild_tables.add("Products")
        for table, column in (("App_Modules", "module_key"), ("App_Catalog_Genres", "genre_slug")):
            if table in table_set and column not in {item["name"] for item in table_columns[table]}:
                rebuild_tables.add(table)

        row_counts = {
            table: db.execute(f"SELECT COUNT(*) FROM {_quote_identifier(table)}").fetchone()[0]
            for table in rebuild_tables
        }
        saved_objects = {
            table: [
                row["sql"]
                for row in db.execute(
                    """SELECT sql FROM sqlite_master
                       WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL""",
                    (table,),
                )
            ]
            for table in rebuild_tables
        }
        saved_views = [
            row["sql"]
            for row in db.execute(
                "SELECT sql FROM sqlite_master WHERE type='view' AND sql IS NOT NULL"
            )
        ]

        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("BEGIN IMMEDIATE")
        try:
            for view in db.execute(
                "SELECT name FROM sqlite_master WHERE type='view'"
            ).fetchall():
                db.execute(f"DROP VIEW {_quote_identifier(view['name'])}")
            for table in sorted(rebuild_tables):
                old_columns = table_columns[table]
                names = [column["name"] for column in old_columns]
                added_columns = []
                if table == "App_Modules" and "module_key" not in names:
                    added_columns.append("module_key")
                if table == "App_Catalog_Genres" and "genre_slug" not in names:
                    added_columns.append("genre_slug")
                temp_table = f"__numeric_entity_ids_{table}"
                ddl_row = db.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if not ddl_row or not ddl_row["sql"]:
                    raise RuntimeError(f"Could not read the schema for {table}.")
                ddl = ddl_row["sql"]
                ddl = re.sub(
                    r"(?i)(CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+)(?:\"[^\"]+\"|`[^`]+`|\[[^\]]+\]|\S+)",
                    lambda match: match.group(1) + _quote_identifier(temp_table),
                    ddl,
                    count=1,
                )
                for column in changed_columns.get(table, set()):
                    ddl = re.sub(
                        rf"(^\s*(?:{re.escape(_quote_identifier(column))}|{re.escape(column)})\s+)[A-Za-z][A-Za-z0-9_]*(?=\s|,|$)",
                        rf"\1INTEGER",
                        ddl,
                        count=1,
                        flags=re.MULTILINE,
                    )
                if added_columns:
                    additions = []
                    if "module_key" in added_columns:
                        additions.append('"module_key" TEXT NOT NULL DEFAULT \'\'')
                    if "genre_slug" in added_columns:
                        additions.append('"genre_slug" TEXT NOT NULL DEFAULT \'\'')
                    closing = ddl.rfind(")")
                    if closing < 0:
                        raise RuntimeError(f"Could not extend the schema for {table}.")
                    ddl = ddl[:closing].rstrip() + ", " + ", ".join(additions) + ddl[closing:]
                db.execute(ddl)

                new_names = names + added_columns
                quoted_names = ", ".join(_quote_identifier(name) for name in new_names)
                placeholders = ", ".join("?" for _ in new_names)
                source_rows = db.execute(
                    f"SELECT * FROM {_quote_identifier(table)}"
                ).fetchall()
                for source_row in source_rows:
                    values = dict(source_row)
                    for column in changed_columns.get(table, set()):
                        value = values.get(column)
                        if value is None:
                            continue
                        if column == "audience" and table == "Products":
                            values[column] = genre_values.get(str(value), value)
                            continue
                        for ref in foreign_keys.get(table, []):
                            if ref["from"] == column and ref["table"] in id_maps:
                                values[column] = id_maps[ref["table"]].get(str(value), value)
                                break
                    if table in primary_id_columns:
                        id_column = primary_id_columns[table]
                        old_id = str(values[id_column])
                        values[id_column] = id_maps[table][old_id]
                        if table == "App_Modules" and "module_key" in added_columns:
                            values["module_key"] = old_id
                        if table == "App_Catalog_Genres" and "genre_slug" in added_columns:
                            values["genre_slug"] = old_id
                    db.execute(
                        f"INSERT INTO {_quote_identifier(temp_table)} ({quoted_names}) VALUES ({placeholders})",
                        [values.get(name) for name in new_names],
                    )

            if "App_Audit_Log" in table_set:
                entity_tables = {
                    "product": "Products",
                    "order": "Orders",
                    "module": "App_Modules",
                    "genre": "App_Catalog_Genres",
                    "category": "Categories",
                    "warehouse": "Locations",
                    "support_case": "Support_Tickets",
                }
                for entity_type, table in entity_tables.items():
                    if table not in id_maps:
                        continue
                    for old_id, numeric_id in id_maps[table].items():
                        db.execute(
                            """UPDATE App_Audit_Log SET entity_id=?
                               WHERE entity_type=? AND entity_id=?""",
                            (str(numeric_id), entity_type, old_id),
                        )

            for table in sorted(rebuild_tables):
                db.execute(f"DROP TABLE {_quote_identifier(table)}")
            for table in sorted(rebuild_tables):
                db.execute(
                    f"ALTER TABLE {_quote_identifier(f'__numeric_entity_ids_{table}')} "
                    f"RENAME TO {_quote_identifier(table)}"
                )
            for table in sorted(rebuild_tables):
                for statement in saved_objects[table]:
                    db.execute(statement)
            for statement in saved_views:
                db.execute(statement)
            if "App_Catalog_Genres" in table_set:
                db.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_numeric_genre_slug "
                    "ON App_Catalog_Genres(genre_slug)"
                )
            if "App_Modules" in table_set:
                db.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_numeric_module_key "
                    "ON App_Modules(module_key)"
                )

            for table, expected_count in row_counts.items():
                actual_count = db.execute(
                    f"SELECT COUNT(*) FROM {_quote_identifier(table)}"
                ).fetchone()[0]
                if actual_count != expected_count:
                    raise RuntimeError(f"Numeric ID migration changed the row count in {table}.")
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise RuntimeError(f"SQLite integrity check failed after ID migration: {integrity}")
            violations = db.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Numeric ID migration caused foreign key violations: {violations[:5]}")
            db.execute("INSERT INTO App_Metadata(key,value) VALUES(?,?)", (marker, "complete"))
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.execute("PRAGMA foreign_keys = ON")
    finally:
        db.close()


def _ensure_column(db: sqlite3.Connection, table: str, column: str, declaration: str) -> None:
    columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def _migrate_order_lifecycle(db: sqlite3.Connection) -> None:
    marker = "order_lifecycle_v1"
    if db.execute("SELECT 1 FROM App_Metadata WHERE key=?", (marker,)).fetchone():
        return
    status_map = {
        "pending": "new",
        "pending_payment": "new",
        "paid": "new",
        "preparing": "processing",
        "prepared": "ready_for_pickup",
    }
    orders = db.execute(
        """SELECT o.order_id,o.order_status,
                  EXISTS(SELECT 1 FROM Shipments s WHERE s.order_id=o.order_id
                         AND COALESCE(s.tracking_number,'')<>'') AS has_shipment
           FROM Orders o"""
    ).fetchall()
    for order in orders:
        status = str(order["order_status"] or "").strip().lower()
        migrated = status_map.get(status, status or "new")
        if order["has_shipment"] and migrated == "ready_for_pickup":
            migrated = "pickup_scheduled"
        db.execute(
            "UPDATE Orders SET order_status=? WHERE order_id=?",
            (migrated, order["order_id"]),
        )
        db.execute(
            """INSERT INTO App_Order_Status_History(order_id,status,actor,note)
               VALUES(?,?,?,?)""",
            (order["order_id"], migrated, "migration", "Initial lifecycle history entry."),
        )
    db.execute(
        "INSERT INTO App_Metadata(key,value) VALUES(?,?)",
        (marker, "complete"),
    )


def _legacy_id(value: object) -> str:
    return str(value)


def _slug(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-") or "uncategorized"


def _numeric_id(value: object, field: str) -> int:
    identifier = str(value).strip()
    if not re.fullmatch(r"[1-9][0-9]*", identifier):
        raise ApiError(400, "invalid_id", f"{field} must be a positive numeric ID.")
    return int(identifier)


def _get_or_create_catalog_category(
    db: sqlite3.Connection, name: str, genre_id: int
) -> int:
    parent = db.execute(
        """SELECT category_id FROM Categories
           WHERE category_name=? AND parent_category_id IS NULL
           ORDER BY category_id LIMIT 1""",
        (name,),
    ).fetchone()
    if parent:
        parent_id = parent["category_id"]
    else:
        result = db.execute(
            """INSERT INTO Categories(category_name,parent_category_id,display_order,is_active)
               VALUES(?,NULL,0,1)""",
            (name,),
        )
        parent_id = result.lastrowid

    category = db.execute(
        """SELECT c.category_id FROM Categories c
           JOIN App_Catalog_Category_Audiences m ON m.category_id=c.category_id
           WHERE c.parent_category_id=? AND c.category_name=? AND m.genre_id=?
           ORDER BY c.category_id LIMIT 1""",
        (parent_id, name, genre_id),
    ).fetchone()
    if category:
        return category["category_id"]

    result = db.execute(
        """INSERT INTO Categories(category_name,parent_category_id,display_order,is_active)
           VALUES(?,?,0,1)""",
        (name, parent_id),
    )
    category_id = result.lastrowid
    db.execute(
        "INSERT INTO App_Catalog_Category_Audiences(category_id,genre_id) VALUES(?,?)",
        (category_id, genre_id),
    )
    return category_id


def _legacy_money(paise: object | None) -> float:
    return round(int(paise or 0) / 100, 2)


def _migrate_legacy_database(db: sqlite3.Connection) -> None:
    marker = db.execute(
        "SELECT value FROM App_Metadata WHERE key='legacy_commerce_migrated'"
    ).fetchone()
    legacy_path = ROOT / "data" / "commerce.sqlite3"
    if marker or not legacy_path.is_file() or legacy_path.resolve() == DB_PATH.resolve():
        return

    source = sqlite3.connect(f"file:{legacy_path}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    try:
        genre_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(App_Catalog_Genres)")
        }
        genre_ids: dict[str, int | str] = {}
        legacy_genres = source.execute("SELECT id,name FROM catalog_genres").fetchall()
        for genre in legacy_genres:
            if "genre_slug" in genre_columns:
                db.execute(
                    "INSERT OR IGNORE INTO App_Catalog_Genres(genre_slug,genre_name) VALUES(?,?)",
                    (genre["id"], genre["name"]),
                )
                local_genre = db.execute(
                    "SELECT genre_id FROM App_Catalog_Genres WHERE genre_slug=?",
                    (genre["id"],),
                ).fetchone()
                genre_ids[str(genre["id"])] = local_genre["genre_id"]
            else:
                db.execute(
                    "INSERT OR IGNORE INTO App_Catalog_Genres(genre_id,genre_name) VALUES(?,?)",
                    (genre["id"], genre["name"]),
                )
                genre_ids[str(genre["id"])] = genre["id"]

        category_ids: dict[str, str] = {}
        base_category_ids: dict[str, str] = {}
        for category in source.execute("SELECT id,name FROM categories"):
            category_id = _slug(category["id"])
            category_ids[category["id"]] = category_id
            base_category_ids[category["name"].casefold()] = category_id
            db.execute(
                """INSERT OR IGNORE INTO Categories(category_id,category_name,parent_category_id,display_order,is_active)
                   VALUES(?,?,NULL,0,1)""",
                (category_id, category["name"]),
            )
        for category in source.execute("SELECT id,genre_id,name FROM catalog_categories"):
            category_id = f"{category['genre_id']}-{_slug(category['name'])}"
            category_ids[category["id"]] = category_id
            db.execute(
                """INSERT OR IGNORE INTO Categories(category_id,category_name,parent_category_id,display_order,is_active)
                   VALUES(?,?,?,?,1)""",
                (category_id, category["name"], base_category_ids.get(category["name"].casefold()), 0),
            )
            db.execute(
                "INSERT OR IGNORE INTO App_Catalog_Category_Audiences(category_id,genre_id) VALUES(?,?)",
                (category_id, genre_ids.get(str(category["genre_id"]), category["genre_id"])),
            )

        legacy_products = source.execute(
            """SELECT p.*,c.name AS base_category FROM products p
               LEFT JOIN categories c ON c.id=p.category_id"""
        ).fetchall()
        demo_product_categories = {
            "linen-shirt": "Shirt",
            "straight-trouser": "Pants",
            "everyday-knit": "Tops",
        }
        for product in legacy_products:
            base_category_name = product["base_category"] or "Uncategorized"
            category_name = base_category_name
            source_genre_id = product["genre_id"] or "unassigned"
            catalog_category_id = product["catalog_category_id"]
            if catalog_category_id:
                cat = source.execute(
                    "SELECT genre_id,name FROM catalog_categories WHERE id=?",
                    (catalog_category_id,),
                ).fetchone()
                if cat:
                    source_genre_id = cat["genre_id"]
                    category_name = cat["name"]
            category_name = demo_product_categories.get(product["id"], category_name)
            category_id = f"{source_genre_id}-{_slug(category_name)}"
            parent_category_id = category_ids.get(
                product["category_id"], _slug(base_category_name)
            )
            db.execute(
                """INSERT OR IGNORE INTO Categories(category_id,category_name,parent_category_id,display_order,is_active)
                   VALUES(?,?,NULL,0,1)""",
                (parent_category_id, base_category_name),
            )
            db.execute(
                """INSERT OR IGNORE INTO Categories(category_id,category_name,parent_category_id,display_order,is_active)
                   VALUES(?,?,?,0,1)""",
                (category_id, category_name, parent_category_id),
            )
            db.execute(
                "UPDATE Categories SET parent_category_id=? WHERE category_id=?",
                (parent_category_id, category_id),
            )
            genre_name = source.execute(
                "SELECT name FROM catalog_genres WHERE id=?", (source_genre_id,)
            ).fetchone()
            genre_id = genre_ids.get(str(source_genre_id), source_genre_id)
            if genre_name:
                db.execute(
                    "INSERT OR IGNORE INTO App_Catalog_Category_Audiences(category_id,genre_id) VALUES(?,?)",
                    (category_id, genre_id),
                )
            product_id = str(product["id"])
            created = product["created_at"] or datetime.now().isoformat(timespec="seconds")
            db.execute(
                """INSERT OR IGNORE INTO Products(
                       product_id,product_name,slug,category_id,audience,product_type,description,
                       product_status,is_featured,created_at,updated_at,additional_information,badge,rating,reviews)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (product_id, product["name"], _slug(product_id), category_id,
                 genre_id if genre_name else None, "Apparel", product["description"] or "",
                 "Active" if product["active"] else "Inactive", 0, created,
                 product["updated_at"] or created, product["additional_information"] or "",
                 product["badge"] or "", product["rating"] or 0, product["reviews"] or 0),
            )
            variants = source.execute(
                "SELECT * FROM product_variants WHERE product_id=?",
                (product_id,),
            ).fetchall()
            if not variants:
                variants = [{
                    "sku": f"LEGACY-{_slug(product_id).upper()}",
                    "size": "", "colour": product["color"] or "",
                    "cost_paise": product["cost_paise"], "mrp_paise": product["mrp_paise"] or product["price_paise"],
                    "price_paise": product["price_paise"], "active": product["active"],
                }]
            for variant in variants:
                sku = str(variant["sku"])
                db.execute(
                    """INSERT OR IGNORE INTO Product_Variants(
                           variant_id,product_id,sku,size_name,colour_name,cost_price,mrp,selling_price,variant_status)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (sku, product_id, sku, variant["size"] or "", variant["colour"] or "",
                     _legacy_money(variant["cost_paise"]), _legacy_money(variant["mrp_paise"]),
                     _legacy_money(variant["price_paise"]),
                     "Active" if variant["active"] else "Inactive"),
                )
            for image in source.execute(
                "SELECT position,url,alt_text FROM product_images WHERE product_id=? ORDER BY position",
                (product_id,),
            ):
                image_columns = {
                    row["name"]: row
                    for row in db.execute("PRAGMA table_info(Product_Images)")
                }
                if "INT" in image_columns["product_image_id"]["type"].upper():
                    db.execute(
                        """INSERT OR IGNORE INTO Product_Images(
                               product_id,position,image_url,alt_text,is_primary)
                           VALUES(?,?,?,?,?)""",
                        (product_id, image["position"], image["url"], image["alt_text"] or "",
                         int(image["position"] == 0)),
                    )
                else:
                    image_id = f"{product_id}-image-{image['position']}"
                    db.execute(
                        """INSERT OR IGNORE INTO Product_Images(
                               product_image_id,product_id,position,image_url,alt_text,is_primary)
                           VALUES(?,?,?,?,?,?)""",
                        (image_id, product_id, image["position"], image["url"], image["alt_text"] or "",
                         int(image["position"] == 0)),
                    )

        for location in source.execute("SELECT * FROM warehouses"):
            db.execute(
                """INSERT OR IGNORE INTO Locations(location_id,location_name,location_type,city,is_active,address)
                   VALUES(?,?,?,?,?,?)""",
                (location["id"], location["name"], location["location_type"] or "Warehouse",
                 "", location["active"], location["address"] or ""),
            )
        if not db.execute("SELECT 1 FROM Locations LIMIT 1").fetchone():
            db.execute(
                """INSERT INTO Locations(location_id,location_name,location_type,city,is_active,address)
                   VALUES('main','Main warehouse','Warehouse','',1,'')"""
            )
        for stock in source.execute("SELECT * FROM variant_inventory"):
            variant_row = db.execute(
                "SELECT variant_id FROM Product_Variants WHERE sku=?", (stock["sku"],)
            ).fetchone()
            if not variant_row:
                continue
            db.execute(
                """INSERT OR IGNORE INTO Inventory_Balances(
                       variant_id,location_id,on_hand_qty,reserved_qty,safety_stock_qty,
                       reorder_point_qty,incoming_qty,last_counted_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (variant_row["variant_id"], stock["warehouse_id"], stock["quantity"], stock["reserved_quantity"] or 0,
                 0, stock["reorder_level"] or 0, stock["incoming_quantity"] or 0,
                 stock["last_stock_count"], stock["last_updated"] or datetime.now().isoformat(timespec="seconds")),
            )

        for stock in source.execute(
            """SELECT i.product_id,i.warehouse_id,i.quantity FROM inventory i
               WHERE NOT EXISTS(SELECT 1 FROM variant_inventory vi
                                JOIN product_variants v ON v.sku=vi.sku
                                WHERE v.product_id=i.product_id
                                AND vi.warehouse_id=i.warehouse_id)"""
        ):
            variant = db.execute(
                "SELECT variant_id FROM Product_Variants WHERE product_id=? ORDER BY variant_id LIMIT 1",
                (stock["product_id"],),
            ).fetchone()
            if variant:
                db.execute(
                    """INSERT OR IGNORE INTO Inventory_Balances(
                           variant_id,location_id,on_hand_qty,reserved_qty,safety_stock_qty,
                           reorder_point_qty,incoming_qty,updated_at)
                       VALUES(?,?,?,0,0,0,0,CURRENT_TIMESTAMP)""",
                    (variant["variant_id"], stock["warehouse_id"], stock["quantity"]),
                )

        customer_ids: dict[str, str] = {}
        for customer in source.execute("SELECT * FROM customers"):
            customer_id = _legacy_id(customer["id"])
            customer_ids[customer_id] = customer_id
            first, _, last = (customer["name"] or "").partition(" ")
            db.execute(
                """INSERT OR IGNORE INTO Customers(customer_id,created_at,first_name,last_name,email,phone,
                       marketing_consent_email,marketing_consent_sms,customer_status)
                   VALUES(?,?,?,?,?,?,0,0,'active')""",
                (customer_id, customer["created_at"] or datetime.now().isoformat(timespec="seconds"),
                 first, last, customer["email"], customer["phone"] or ""),
            )
        for order in source.execute("SELECT * FROM orders"):
            order_id = _legacy_id(order["id"])
            customer_id = customer_ids.get(_legacy_id(order["customer_id"]))
            db.execute(
                """INSERT OR IGNORE INTO Orders(order_id,order_number,created_at,customer_id,sales_channel,
                       order_status,payment_status,fulfilment_status,currency,subtotal,discount_amount,
                       shipping_amount,tax_amount,grand_total,shipping_city,shipping_address,shipping_postal_code)
                   VALUES(?,?,?,?,'online',?,?,?,'INR',?,0,?,0,?,?,?,?)""",
                (order_id, order_id.upper(), order["created_at"], customer_id,
                 order["status"], order["payment_status"], order["shipment_status"],
                 _legacy_money(order["subtotal_paise"]), _legacy_money(order["shipping_paise"]),
                 _legacy_money(order["total_paise"]), order["shipping_city"], order["shipping_address"],
                 order["shipping_postal_code"]),
            )
        for item in source.execute("SELECT * FROM order_items"):
            sku = item["sku"] if "sku" in item.keys() else ""
            variant = db.execute(
                """SELECT variant_id,size_name,colour_name FROM Product_Variants
                   WHERE product_id=? AND sku=? ORDER BY variant_id LIMIT 1""",
                (item["product_id"], sku or ""),
            ).fetchone()
            if not variant:
                variant = db.execute(
                    """SELECT variant_id,size_name,colour_name FROM Product_Variants
                       WHERE product_id=? ORDER BY variant_id LIMIT 1""",
                    (item["product_id"],),
                ).fetchone()
            if not variant:
                continue
            unit_price = _legacy_money(item["unit_price_paise"])
            db.execute(
                """INSERT OR IGNORE INTO Order_Items(order_item_id,order_id,product_id,variant_id,
                       sku_snapshot,product_name_snapshot,size_snapshot,colour_snapshot,quantity,unit_mrp,
                       unit_selling_price,line_discount,tax_amount,line_total)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,0,0,?)""",
                (f"{item['order_id']}-{item['product_id']}-{variant['variant_id']}", item["order_id"],
                 item["product_id"], variant["variant_id"], sku or variant["variant_id"],
                 item["product_name"], variant["size_name"], variant["colour_name"], item["quantity"],
                 unit_price, unit_price, unit_price * item["quantity"]),
            )
        for payment in source.execute("SELECT * FROM payments"):
            db.execute(
                """INSERT OR IGNORE INTO Payments(payment_id,order_id,provider,provider_payment_id,
                       transaction_type,status,amount,currency,created_at,provider_order_id)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (_legacy_id(payment["id"]), payment["order_id"], payment["provider"],
                 payment["provider_payment_id"], "capture", payment["status"],
                 _legacy_money(payment["amount_paise"]), "INR", payment["created_at"],
                 payment["provider_order_id"]),
            )
        for shipment in source.execute("SELECT * FROM shipments"):
            db.execute(
                """INSERT OR IGNORE INTO Shipments(shipment_id,order_id,carrier,tracking_number,shipment_status)
                   VALUES(?,?,?,?,?)""",
                (_legacy_id(shipment["id"]), shipment["order_id"], shipment["provider"],
                 shipment["tracking_number"], shipment["status"]),
            )
        for case in source.execute("SELECT * FROM support_cases"):
            db.execute(
                """INSERT OR IGNORE INTO Support_Tickets(ticket_id,customer_id,order_id,channel,issue_category,
                       priority,status,created_at,subject,message)
                   VALUES(?,?,?,'web','general','normal',?,?,?,?)""",
                (_legacy_id(case["id"]), customer_ids.get(_legacy_id(case["customer_id"])),
                 case["order_id"], case["status"], case["created_at"], case["subject"], case["message"]),
            )
        for movement in source.execute("SELECT * FROM stock_movements"):
            variant = db.execute(
                """SELECT variant_id FROM Product_Variants WHERE product_id=?
                   AND (? IS NULL OR sku=?) ORDER BY variant_id LIMIT 1""",
                (movement["product_id"], movement["sku"], movement["sku"]),
            ).fetchone()
            if variant:
                db.execute(
                    """INSERT OR IGNORE INTO Inventory_Movements(movement_id,occurred_at,variant_id,
                           quantity,movement_type,from_location_id,to_location_id,recorded_by,notes)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (_legacy_id(movement["id"]), movement["created_at"], variant["variant_id"],
                     movement["quantity_delta"], movement["reason"], movement["warehouse_id"],
                     movement["warehouse_id"], "legacy-import", movement["note"]),
                )
        module_columns = {row["name"] for row in db.execute("PRAGMA table_info(App_Modules)")}
        module_id_column = "module_key" if "module_key" in module_columns else "module_id"
        for module in source.execute("SELECT id,installed FROM modules"):
            db.execute(
                f"UPDATE App_Modules SET installed=? WHERE {module_id_column}=?",
                (int(bool(module["installed"])), module["id"]),
            )
        for entry in source.execute("SELECT * FROM audit_log"):
            db.execute(
                """INSERT INTO App_Audit_Log(actor,action,entity_type,entity_id,details,created_at)
                   VALUES(?,?,?,?,?,?)""",
                (entry["actor"], entry["action"], entry["entity_type"], entry["entity_id"],
                 entry["details"], entry["created_at"]),
            )

        db.execute(
            "INSERT OR REPLACE INTO App_Metadata(key,value) VALUES('legacy_commerce_migrated',?)",
            (datetime.now().isoformat(timespec="seconds"),),
        )
    finally:
        source.close()


def inr(paise: int) -> str:
    return f"{paise // 100}.{paise % 100:02d}"


def _money_paise(value: object, field: str) -> int:
    try:
        amount = (Decimal(str(value)) * 100).quantize(Decimal("1"))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} must be a valid non-negative INR amount.")
    if amount < 0:
        raise ValueError(f"{field} must be a valid non-negative INR amount.")
    return int(amount)


def catalog_product_rows(
    db: sqlite3.Connection,
    active_only: bool = False,
    category_id: str = "",
    search: str = "",
) -> list[sqlite3.Row]:
    sql = """SELECT p.product_id AS id,p.slug,p.product_name AS name,
                    COALESCE(parent.category_name,c.category_name) AS category,
                    COALESCE(parent.category_id,c.category_id) AS category_id,
                    COALESCE(p.audience,(SELECT genre_id FROM App_Catalog_Genres WHERE genre_slug='unassigned')) AS genre_id,
                    g.genre_name AS genre,
                    c.category_id AS catalog_category_id,
                    c.category_name AS catalog_category,p.description,
                    p.additional_information,
                    COALESCE((SELECT image_url FROM Product_Images i
                              WHERE i.product_id=p.product_id ORDER BY position LIMIT 1),'') AS image,
                    CAST(ROUND(COALESCE(v.selling_price,0)*100) AS INTEGER) AS price_paise,
                    CAST(ROUND(COALESCE(v.cost_price,0)*100) AS INTEGER) AS cost_paise,
                    CAST(ROUND(COALESCE(v.mrp,0)*100) AS INTEGER) AS mrp_paise,
                    CASE WHEN v.mrp>v.selling_price THEN CAST(ROUND(v.mrp*100) AS INTEGER) END AS old_price_paise,
                    p.badge,p.rating,p.reviews,
                    COALESCE((SELECT SUM(MAX(b.on_hand_qty-b.reserved_qty,0)) FROM Inventory_Balances b
                              JOIN Product_Variants sv ON sv.variant_id=b.variant_id
                              WHERE sv.product_id=p.product_id),0) AS stock,
                    p.product_status AS product_status
             FROM Products p JOIN Categories c ON c.category_id=p.category_id
             LEFT JOIN Categories parent ON parent.category_id=c.parent_category_id
             LEFT JOIN App_Catalog_Genres g ON g.genre_id=p.audience
             LEFT JOIN Product_Variants v ON v.product_id=p.product_id
                AND v.variant_status='Active'
                AND v.variant_id=(SELECT MIN(v2.variant_id) FROM Product_Variants v2
                                  WHERE v2.product_id=p.product_id AND v2.variant_status='Active')
             WHERE 1=1"""
    params: list[object] = []
    if active_only:
        sql += " AND p.product_status='Active'"
    if category_id:
        sql += " AND COALESCE(parent.category_id,c.category_id)=?"
        params.append(category_id)
    if search:
        sql += " AND (p.product_name LIKE ? OR c.category_name LIKE ? OR EXISTS(SELECT 1 FROM Product_Variants sv WHERE sv.product_id=p.product_id AND sv.colour_name LIKE ?))"
        params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])
    sql += " ORDER BY p.created_at,p.product_name"
    return db.execute(sql, params).fetchall()


def product_json(row: sqlite3.Row, db: sqlite3.Connection) -> dict:
    images = [
        image["image_url"]
        for image in db.execute(
            "SELECT image_url FROM Product_Images WHERE product_id=? ORDER BY position",
            (row["id"],),
        ).fetchall()
    ]
    variants = [
        {
            "sku": variant["sku"],
            "size": variant["size_name"],
            "color": variant["colour_name"],
            "cost": float(variant["cost_price"] or 0),
            "mrp": float(variant["mrp"]),
            "price": float(variant["selling_price"]),
            "stock": variant["stock"],
        }
        for variant in db.execute(
            """SELECT v.sku,v.size_name,v.colour_name,v.cost_price,v.mrp,v.selling_price,
                      COALESCE(SUM(MAX(i.on_hand_qty-i.reserved_qty,0)),0) AS stock
               FROM Product_Variants v LEFT JOIN Inventory_Balances i ON i.variant_id=v.variant_id
               WHERE v.product_id=? AND v.variant_status='Active'
               GROUP BY v.variant_id ORDER BY v.size_name,v.colour_name,v.sku""",
            (row["id"],),
        ).fetchall()
    ]
    if not images and row["image"]:
        images = [row["image"]]
    return {
        "id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "category": row["category"],
        "categoryId": row["category_id"],
        "genreId": row["genre_id"],
        "genre": row["genre"],
        "catalogCategoryId": row["catalog_category_id"],
        "catalogCategory": row["catalog_category"],
        "description": row["description"],
        "additionalInformation": row["additional_information"],
        "color": variants[0]["color"] if variants else "",
        "image": row["image"],
        "images": images,
        "price": float(Decimal(row["price_paise"]) / 100),
        "cost": float(Decimal(row["cost_paise"]) / 100),
        "mrp": float(Decimal(row["mrp_paise"]) / 100),
        "oldPrice": float(Decimal(row["old_price_paise"]) / 100) if row["old_price_paise"] is not None else None,
        "badge": row["badge"],
        "rating": f'{row["rating"]:.1f}',
        "reviews": row["reviews"],
        "stock": row["stock"],
        "variants": variants,
    }


def audit(db: sqlite3.Connection, actor: str, action: str, entity_type: str, entity_id: str, details: dict) -> None:
    db.execute(
        "INSERT INTO App_Audit_Log (actor, action, entity_type, entity_id, details) VALUES (?, ?, ?, ?, ?)",
        (actor, action, entity_type, entity_id, json.dumps(details, separators=(",", ":"))),
    )


def _find_fulfillment_location(db: sqlite3.Connection, order_id: int) -> int | None:
    items = db.execute(
        "SELECT variant_id,quantity FROM Order_Items WHERE order_id=? ORDER BY order_item_id",
        (order_id,),
    ).fetchall()
    if not items:
        return None
    locations = db.execute(
        "SELECT location_id FROM Locations WHERE is_active=1 ORDER BY location_id"
    ).fetchall()
    for location in locations:
        available_for_all = True
        for item in items:
            stock = db.execute(
                """SELECT on_hand_qty-reserved_qty AS available
                   FROM Inventory_Balances WHERE location_id=? AND variant_id=?""",
                (location["location_id"], item["variant_id"]),
            ).fetchone()
            if not stock or stock["available"] < item["quantity"]:
                available_for_all = False
                break
        if available_for_all:
            return location["location_id"]
    return None


def _allocate_order_stock(db: sqlite3.Connection, actor: str, order_id: int) -> int | None:
    existing = db.execute(
        """SELECT o.fulfillment_location_id,COUNT(a.order_item_id) AS allocation_count,
                  (SELECT COUNT(*) FROM Order_Items i WHERE i.order_id=o.order_id) AS item_count
           FROM Orders o LEFT JOIN Order_Items oi ON oi.order_id=o.order_id
           LEFT JOIN App_Order_Item_Allocations a ON a.order_item_id=oi.order_item_id
           WHERE o.order_id=? GROUP BY o.order_id""",
        (order_id,),
    ).fetchone()
    if not existing:
        raise ApiError(404, "order_not_found", f"Order {order_id} was not found.")
    if existing["fulfillment_location_id"] and existing["allocation_count"] == existing["item_count"]:
        return existing["fulfillment_location_id"]
    location_id = _find_fulfillment_location(db, order_id)
    if location_id is None:
        return None
    items = db.execute(
        """SELECT order_item_id,variant_id,quantity FROM Order_Items
           WHERE order_id=? ORDER BY order_item_id""",
        (order_id,),
    ).fetchall()
    for item in items:
        changed = db.execute(
            """UPDATE Inventory_Balances SET on_hand_qty=on_hand_qty-?,updated_at=CURRENT_TIMESTAMP
               WHERE variant_id=? AND location_id=? AND on_hand_qty-reserved_qty>=?""",
            (item["quantity"], item["variant_id"], location_id, item["quantity"]),
        ).rowcount
        if changed != 1:
            raise ApiError(409, "insufficient_stock", "Available stock changed while the order was being allocated.")
        db.execute(
            """INSERT INTO App_Order_Item_Allocations(order_item_id,location_id,quantity)
               VALUES(?,?,?)""",
            (item["order_item_id"], location_id, item["quantity"]),
        )
        db.execute(
            """INSERT INTO Inventory_Movements(occurred_at,variant_id,quantity,
                   movement_type,from_location_id,order_id,recorded_by,notes)
               VALUES(CURRENT_TIMESTAMP,?,?,'sale',?,?,?,?)""",
            (item["variant_id"], -item["quantity"], location_id, order_id, actor, order_id),
        )
    db.execute(
        "UPDATE Orders SET fulfillment_location_id=? WHERE order_id=?",
        (location_id, order_id),
    )
    return location_id


def _restock_order_items(
    db: sqlite3.Connection,
    actor: str,
    order_id: int,
    quantities: dict[int, int] | None = None,
    release_allocations: bool = False,
) -> None:
    if quantities is None:
        rows = db.execute(
            """SELECT i.order_item_id,i.variant_id,i.quantity,a.location_id
               FROM Order_Items i JOIN App_Order_Item_Allocations a
                 ON a.order_item_id=i.order_item_id WHERE i.order_id=?""",
            (order_id,),
        ).fetchall()
    else:
        rows = []
        for item_id, quantity in quantities.items():
            row = db.execute(
                """SELECT i.order_item_id,i.variant_id,a.location_id
                   FROM Order_Items i JOIN App_Order_Item_Allocations a
                     ON a.order_item_id=i.order_item_id
                   WHERE i.order_id=? AND i.order_item_id=?""",
                (order_id, item_id),
            ).fetchone()
            if not row:
                raise ApiError(409, "return_location_missing", "The returned item has no recorded warehouse allocation.")
            rows.append(dict(row) | {"quantity": quantity})
    for row in rows:
        if quantities is None:
            quantity = row["quantity"]
        else:
            quantity = row["quantity"]
        db.execute(
            """UPDATE Inventory_Balances SET on_hand_qty=on_hand_qty+?,updated_at=CURRENT_TIMESTAMP
               WHERE variant_id=? AND location_id=?""",
            (quantity, row["variant_id"], row["location_id"]),
        )
        db.execute(
            """INSERT INTO Inventory_Movements(occurred_at,variant_id,quantity,
                   movement_type,to_location_id,order_id,recorded_by,notes)
               VALUES(CURRENT_TIMESTAMP,? ,?,'return',?,?,?,?)""",
            (row["variant_id"], quantity, row["location_id"], order_id, actor, order_id),
        )
        if release_allocations:
            db.execute(
                "DELETE FROM App_Order_Item_Allocations WHERE order_item_id=?",
                (row["order_item_id"],),
            )


def save_module_settings(module_id: str, settings: dict, clear: list) -> list[str]:
    allowed = MODULE_SETTINGS[module_id]
    if not isinstance(settings, dict) or not isinstance(clear, list):
        raise ApiError(400, "invalid_module_settings", "Module settings must be an object and clear must be a list.")
    if any(not isinstance(key, str) or key not in allowed for key in settings):
        raise ApiError(400, "invalid_module_setting", "One or more settings are not supported for this module.")
    if any(not isinstance(key, str) or key not in allowed for key in clear) or len(clear) != len(set(clear)):
        raise ApiError(400, "invalid_module_setting", "One or more settings selected for clearing are invalid.")
    if set(settings).intersection(clear):
        raise ApiError(400, "invalid_module_setting", "A setting cannot be updated and cleared at the same time.")

    updated = {}
    for key, raw_value in settings.items():
        if not isinstance(raw_value, str):
            raise ApiError(400, "invalid_module_setting", f"{key} must be a text value.")
        value = raw_value.strip()
        if not value:
            continue
        if len(value) > 2048 or any(character in value for character in ("\r", "\n", "\0")):
            raise ApiError(400, "invalid_module_setting", f"{key} is too long or contains invalid characters.")
        if key == "DELHIVERY_API_URL":
            parsed = urlparse(value)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ApiError(400, "invalid_module_setting", "Delhivery API URL must be a valid HTTPS URL.")
        updated[key] = value

    if not updated and not clear:
        raise ApiError(400, "empty_module_settings", "Enter a setting to update or select a saved value to clear.")

    if set(updated).union(clear).intersection(MODULE_ENV_OVERRIDE_KEYS):
        raise ApiError(
            409,
            "module_setting_environment_managed",
            "One or more settings are managed by the API server environment and cannot be changed here.",
        )

    with MODULE_CONFIG_LOCK:
        config_path = MODULE_CONFIG_PATH
        if config_path.is_symlink():
            raise ApiError(500, "module_config_unavailable", "The server configuration file cannot be updated safely.")
        try:
            saved = json.loads(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
            allowed = set().union(*MODULE_SETTINGS.values())
            if not isinstance(saved, dict) or any(
                key not in allowed or not isinstance(value, str) for key, value in saved.items()
            ):
                raise ApiError(500, "module_config_unavailable", "The saved module configuration is invalid.")
            saved.update(updated)
            for key in clear:
                saved.pop(key, None)

            config_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if config_path.parent.is_symlink():
                raise ApiError(500, "module_config_unavailable", "The server configuration directory cannot be updated safely.")
            os.chmod(config_path.parent, 0o700)
            descriptor, temporary_path = tempfile.mkstemp(prefix=".module-settings.", dir=config_path.parent)
            try:
                os.fchmod(descriptor, 0o600)
                with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
                    json.dump(saved, temporary_file, ensure_ascii=True, indent=2, sort_keys=True)
                    temporary_file.write("\n")
                    temporary_file.flush()
                    os.fsync(temporary_file.fileno())
                os.replace(temporary_path, config_path)
            except Exception:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
                try:
                    os.unlink(temporary_path)
                except FileNotFoundError:
                    pass
                raise
        except ApiError:
            raise
        except (OSError, json.JSONDecodeError) as error:
            logger.exception("Could not save module configuration")
            raise ApiError(500, "module_config_save_failed", "The module configuration could not be saved.") from error

        for key, value in updated.items():
            os.environ[key] = value
        for key in clear:
            os.environ.pop(key, None)

    return sorted(set(updated) | set(clear))


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Handler(SimpleHTTPRequestHandler):
    server_version = "DasataAPI/1.0"
    public_static_roots = {"index.html", "styles.css", "app.js", "config.js", "assets", "admin"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def translate_path(self, path: str) -> str:
        resolved = Path(super().translate_path(path)).resolve()
        if resolved == ROOT.resolve():
            resolved = ROOT / "index.html"
        try:
            relative = resolved.relative_to(ROOT.resolve())
        except ValueError:
            return str(ROOT / "__not_public_static_path__")
        if not relative.parts or relative.parts[0] not in self.public_static_roots:
            return str(ROOT / "__not_public_static_path__")
        return str(resolved)

    def log_message(self, fmt: str, *args: object) -> None:
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _send(self, status: int, payload: dict | list, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self._cors_headers()
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, OPTIONS")

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ApiError(400, "invalid_content_length", "Invalid request length.") from error
        if length < 0 or length > MAX_REQUEST_BYTES:
            raise ApiError(413, "request_too_large", "Request body exceeds the 1 MB limit.")
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ApiError(400, "invalid_json", "Request body must be valid JSON.") from error
        if not isinstance(payload, dict):
            raise ApiError(400, "invalid_body", "Request body must be a JSON object.")
        return payload

    def _admin(self) -> str:
        if not ADMIN_TOKEN:
            raise ApiError(503, "admin_not_configured", "Set DASATA_ADMIN_TOKEN before using admin APIs.")
        supplied = self.headers.get("Authorization", "")
        if not supplied.startswith("Bearer ") or not hmac.compare_digest(supplied[7:], ADMIN_TOKEN):
            raise ApiError(401, "unauthorized", "A valid admin bearer token is required.")
        return "admin"

    def _dispatch(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        if path == "/openapi.json" and self.command == "GET":
            self._send(200, json.loads((Path(__file__).with_name("openapi.json")).read_text(encoding="utf-8")))
            return
        if path == "/healthz" and self.command == "GET":
            self._send(200, {"status": "ok"})
            return
        if path == "/api/v1/categories" and self.command == "GET":
            with connect() as db:
                rows = db.execute(
                    """SELECT parent.category_id AS id,parent.category_name AS name,
                              COUNT(DISTINCT p.product_id) AS productCount
                       FROM Categories parent LEFT JOIN Categories child
                         ON child.parent_category_id=parent.category_id
                       LEFT JOIN Products p ON p.category_id IN (parent.category_id,child.category_id)
                         AND p.product_status='Active'
                       WHERE parent.is_active=1 AND parent.parent_category_id IS NULL
                       GROUP BY parent.category_id ORDER BY parent.category_name"""
                ).fetchall()
            self._send(200, [dict(row) for row in rows])
            return
        if path == "/api/v1/products" and self.command == "GET":
            category = query.get("category", [""])[0]
            search = query.get("q", [""])[0].strip()
            with connect() as db:
                rows = catalog_product_rows(db, True, category, search)
                products = [product_json(row, db) for row in rows]
            self._send(200, products)
            return

        if path.startswith("/api/v1/admin/") or path.startswith("/api/v1/shipments/"):
            actor = self._admin()
        else:
            actor = "storefront"
        if path == "/api/v1/admin/products" and self.command == "GET":
            with connect() as db:
                rows = catalog_product_rows(db)
                products = [product_json(row, db) | {"active": row["product_status"] == "Active"} for row in rows]
            self._send(200, products)
            return
        if path == "/api/v1/admin/catalog/taxonomy" and self.command == "GET":
            with connect() as db:
                genres = db.execute(
                    """SELECT g.genre_id AS id,g.genre_slug AS slug,g.genre_name AS name,
                              COUNT(DISTINCT p.product_id) AS productCount
                       FROM App_Catalog_Genres g LEFT JOIN Products p
                         ON p.audience=g.genre_id AND p.product_status='Active'
                       GROUP BY g.genre_id ORDER BY g.genre_name"""
                ).fetchall()
                categories = db.execute(
                    """SELECT c.category_id AS id,m.genre_id AS genreId,c.category_name AS name,
                              COUNT(DISTINCT p.product_id) AS productCount
                       FROM Categories c JOIN App_Catalog_Category_Audiences m ON m.category_id=c.category_id
                       LEFT JOIN Products p ON p.category_id=c.category_id AND p.audience=m.genre_id
                         AND p.product_status='Active'
                       GROUP BY c.category_id,m.genre_id ORDER BY m.genre_id,c.category_name"""
                ).fetchall()
            self._send(200, {"genres": [dict(row) for row in genres], "categories": [dict(row) for row in categories]})
            return
        if path == "/api/v1/admin/catalog/genres" and self.command == "POST":
            payload = self._body()
            name = str(payload.get("name", "")).strip()
            genre_slug = _slug(name)
            if not name or len(name) > 80:
                raise ApiError(400, "invalid_genre", "Enter a valid genre name.")
            with connect() as db:
                try:
                    result = db.execute(
                        "INSERT INTO App_Catalog_Genres (genre_slug,genre_name) VALUES (?,?)",
                        (genre_slug, name),
                    )
                    genre_id = result.lastrowid
                    audit(db, actor, "genre.created", "genre", genre_id, {})
                except sqlite3.IntegrityError as error:
                    raise ApiError(409, "genre_conflict", "That genre already exists.") from error
            self._send(201, {"id": genre_id, "name": name})
            return
        if path == "/api/v1/admin/catalog/categories" and self.command == "POST":
            payload = self._body()
            genre_id = _numeric_id(payload.get("genreId", ""), "Genre ID")
            name = str(payload.get("name", "")).strip()
            if not name or len(name) > 100:
                raise ApiError(400, "invalid_category", "Enter a valid category name.")
            with connect() as db:
                if not db.execute("SELECT 1 FROM App_Catalog_Genres WHERE genre_id=?", (genre_id,)).fetchone():
                    raise ApiError(400, "invalid_genre", "Select a valid genre for this category.")
                try:
                    category_id = _get_or_create_catalog_category(db, name, genre_id)
                    audit(db, actor, "category.created", "category", category_id, {"genreId": genre_id})
                except sqlite3.IntegrityError as error:
                    raise ApiError(409, "category_conflict", "That category already exists for this genre.") from error
            self._send(201, {"id": category_id, "genreId": genre_id, "name": name})
            return
        if path == "/api/v1/admin/media" and self.command == "POST":
            self._upload_media(actor)
            return
            return
        if path == "/api/v1/admin/overview" and self.command == "GET":
            with connect() as db:
                summary = db.execute(
                    """SELECT
                       (SELECT COUNT(*) FROM Orders WHERE date(created_at)=date('now','localtime')) AS ordersToday,
                       (SELECT CAST(ROUND(COALESCE(SUM(grand_total),0)*100) AS INTEGER) FROM Orders
                        WHERE payment_status='Paid' AND date(created_at)=date('now','localtime')) AS revenueTodayPaise,
                       (SELECT COUNT(*) FROM Orders WHERE payment_status IN ('pending','unpaid')) AS pendingPayments,
                       (SELECT COUNT(*) FROM Customers) AS customerCount,
                       (SELECT COUNT(*) FROM Support_Tickets WHERE status NOT IN ('Resolved','Closed')) AS openCases,
                       (SELECT COALESCE(SUM(on_hand_qty),0) FROM Inventory_Balances) AS unitsInStock,
                       (SELECT COUNT(*) FROM Products WHERE product_status='Active') AS activeProducts"""
                ).fetchone()
                low_stock = db.execute(
                    """SELECT p.product_id AS id,p.product_name AS name,
                              COALESCE(SUM(b.on_hand_qty),0) AS quantity
                       FROM Products p JOIN Product_Variants v ON v.product_id=p.product_id
                       LEFT JOIN Inventory_Balances b ON b.variant_id=v.variant_id
                       WHERE p.product_status='Active' AND v.variant_status='Active'
                       GROUP BY p.product_id HAVING quantity < 10
                       ORDER BY quantity,p.product_name LIMIT 10"""
                ).fetchall()
                recent_orders = db.execute(
                    """SELECT o.order_id AS id,o.order_status AS status,o.payment_status,
                              CAST(ROUND(o.grand_total*100) AS INTEGER) AS total_paise,o.created_at,
                              TRIM(COALESCE(c.first_name,'')||' '||COALESCE(c.last_name,'')) AS name,c.email
                       FROM Orders o LEFT JOIN Customers c ON c.customer_id=o.customer_id
                       ORDER BY o.created_at DESC LIMIT 6"""
                ).fetchall()
            self._send(200, {
                "currency": "INR",
                "updatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                "ordersToday": summary["ordersToday"],
                "revenueToday": inr(summary["revenueTodayPaise"]),
                "pendingPayments": summary["pendingPayments"],
                "customerCount": summary["customerCount"],
                "openCases": summary["openCases"],
                "unitsInStock": summary["unitsInStock"],
                "activeProducts": summary["activeProducts"],
                "lowStock": [dict(row) for row in low_stock],
                "recentOrders": [dict(row) | {"total": inr(row["total_paise"])} for row in recent_orders],
            })
            return
        if path == "/api/v1/admin/modules" and self.command == "GET":
            with connect() as db:
                rows = db.execute(
                    """SELECT module_id AS id,module_key AS key,module_name AS name,description,kind,installed
                       FROM App_Modules ORDER BY kind,module_name"""
                ).fetchall()
            module_list = []
            for row in rows:
                module = dict(row) | {"installed": bool(row["installed"])}
                module_keys = MODULE_SETTINGS.get(row["key"], set())
                module["settings"] = {
                    key: os.environ[key]
                    for key in MODULE_PUBLIC_SETTINGS.get(row["key"], set())
                    if os.environ.get(key)
                }
                module["configuredSettings"] = sorted(
                    key for key in module_keys if os.environ.get(key)
                )
                if row["key"] == "razorpay":
                    module["configured"] = bool(os.environ.get("RAZORPAY_KEY_ID") and os.environ.get("RAZORPAY_KEY_SECRET"))
                elif row["key"] == "delhivery":
                    module["configured"] = bool(os.environ.get("DELHIVERY_API_TOKEN"))
                else:
                    module["configured"] = True
                module_list.append(module)
            self._send(200, module_list)
            return
        if path == "/api/v1/admin/modules/configure" and self.command == "POST":
            payload = self._body()
            module_id = _numeric_id(payload.get("id", ""), "Module ID")
            settings = payload.get("settings", {})
            clear = payload.get("clear", [])
            with connect() as db:
                module = db.execute(
                    "SELECT module_id,module_key,kind,installed FROM App_Modules WHERE module_id=?",
                    (module_id,),
                ).fetchone()
                if not module or module["kind"] != "integration":
                    raise ApiError(404, "module_not_found", "That integration module is not available.")
                if module["module_key"] not in MODULE_SETTINGS:
                    raise ApiError(400, "module_not_configurable", "That module does not have editable settings.")
                if not module["installed"]:
                    raise ApiError(409, "module_not_installed", "Install the module before editing its settings.")
                changed_keys = save_module_settings(module["module_key"], settings, clear)
                audit(db, actor, "module.settings_updated", "module", module_id, {"keys": changed_keys})
            configured = (
                bool(os.environ.get("RAZORPAY_KEY_ID") and os.environ.get("RAZORPAY_KEY_SECRET"))
                if module["module_key"] == "razorpay"
                else bool(os.environ.get("DELHIVERY_API_TOKEN"))
            )
            self._send(200, {"id": module_id, "configured": configured, "updatedKeys": changed_keys})
            return
        if path == "/api/v1/admin/modules/install" and self.command == "POST":
            payload = self._body()
            module_id = _numeric_id(payload.get("id", ""), "Module ID")
            with connect() as db:
                module = db.execute("SELECT module_id,kind FROM App_Modules WHERE module_id=?", (module_id,)).fetchone()
                if not module:
                    raise ApiError(404, "module_not_found", "That module is not in the available module registry.")
                db.execute("UPDATE App_Modules SET installed=1 WHERE module_id=?", (module_id,))
                audit(db, actor, "module.installed", "module", module_id, {})
            self._send(200, {"id": module_id, "installed": True, "message": "Module enabled. Provider credentials may still be required."})
            return
        if path == "/api/v1/admin/modules/uninstall" and self.command == "POST":
            payload = self._body()
            module_id = _numeric_id(payload.get("id", ""), "Module ID")
            with connect() as db:
                module = db.execute("SELECT module_id,kind FROM App_Modules WHERE module_id=?", (module_id,)).fetchone()
                if not module:
                    raise ApiError(404, "module_not_found", "That module is not in the available module registry.")
                if module["kind"] == "core":
                    raise ApiError(409, "core_module_required", "Core commerce modules cannot be disabled.")
                db.execute("UPDATE App_Modules SET installed=0 WHERE module_id=?", (module_id,))
                audit(db, actor, "module.uninstalled", "module", module_id, {})
            self._send(200, {"id": module_id, "installed": False})
            return
        if path == "/api/v1/admin/products" and self.command == "POST":
            self._create_product(actor)
            return
        match = re.fullmatch(r"/api/v1/admin/products/([1-9][0-9]*)", path)
        if match and self.command == "PATCH":
            self._update_product(actor, match.group(1))
            return
        if path == "/api/v1/admin/inventory" and self.command == "GET":
            with connect() as db:
                rows = db.execute(
                    """SELECT p.product_id AS productId,p.product_name AS product,v.sku,
                       v.size_name AS size,v.colour_name AS color,
                       l.location_id AS warehouseId,l.location_name AS warehouse,l.location_type AS locationType,
                       b.on_hand_qty AS onHandQuantity,b.reserved_qty AS reservedQuantity,
                       MAX(b.on_hand_qty-b.reserved_qty,0) AS availableQuantity,
                       b.incoming_qty AS incomingQuantity,b.reorder_point_qty AS reorderLevel,
                       b.updated_at AS lastUpdated,b.last_counted_at AS lastStockCount
                       FROM Inventory_Balances b JOIN Product_Variants v ON v.variant_id=b.variant_id
                       JOIN Products p ON p.product_id=v.product_id
                       JOIN Locations l ON l.location_id=b.location_id
                       WHERE v.variant_status='Active' ORDER BY p.product_name,v.size_name,v.colour_name,l.location_name"""
                ).fetchall()
            self._send(200, [dict(row) for row in rows])
            return
        if path == "/api/v1/admin/inventory/adjust" and self.command == "POST":
            self._adjust_inventory(actor)
            return
        if path == "/api/v1/admin/warehouses" and self.command == "GET":
            with connect() as db:
                rows = db.execute(
                    """SELECT location_id AS id,location_name AS name,location_type,address,
                              is_active AS active
                       FROM Locations ORDER BY location_name"""
                ).fetchall()
            self._send(200, [dict(row) | {"active": bool(row["active"])} for row in rows])
            return
        if path == "/api/v1/admin/warehouses" and self.command == "POST":
            self._create_warehouse(actor)
            return
        if path == "/api/v1/admin/customers" and self.command == "GET":
            with connect() as db:
                rows = db.execute(
                    """SELECT c.customer_id AS id,c.email,
                       TRIM(COALESCE(c.first_name,'')||' '||COALESCE(c.last_name,'')) AS name,
                       c.phone,c.created_at,COUNT(o.order_id) AS orderCount,
                       CAST(ROUND(COALESCE(SUM(CASE WHEN o.payment_status='Paid' THEN o.grand_total ELSE 0 END),0)*100) AS INTEGER) AS paidTotalPaise
                       FROM Customers c LEFT JOIN Orders o ON o.customer_id=c.customer_id
                       GROUP BY c.customer_id ORDER BY c.created_at DESC LIMIT 500"""
                ).fetchall()
            self._send(200, [dict(row) | {"paidTotal": inr(row["paidTotalPaise"])} for row in rows])
            return
        if path == "/api/v1/admin/orders/export.csv" and self.command == "GET":
            self._export_orders_csv(query)
            return
        if path == "/api/v1/admin/orders/labels.pdf" and self.command == "GET":
            self._export_order_labels(query)
            return
        if path == "/api/v1/admin/orders" and self.command == "GET":
            self._send(200, self._admin_order_rows(limit=500))
            return
        if path == "/api/v1/admin/orders" and self.command == "PATCH":
            self._update_orders_status(actor)
            return
        match = re.fullmatch(r"/api/v1/admin/orders/([1-9][0-9]*)", path)
        if match and self.command == "GET":
            self._get_admin_order(match.group(1))
            return
        if match and self.command == "PATCH":
            self._update_order_status(actor, match.group(1))
            return
        match = re.fullmatch(r"/api/v1/admin/orders/([1-9][0-9]*)/recheck", path)
        if match and self.command == "POST":
            self._recheck_order_shipability(actor, match.group(1))
            return
        match = re.fullmatch(r"/api/v1/admin/orders/([1-9][0-9]*)/exchanges", path)
        if match and self.command == "POST":
            self._create_order_exchange(actor, match.group(1))
            return
        match = re.fullmatch(r"/api/v1/admin/exchanges/([1-9][0-9]*)", path)
        if match and self.command == "PATCH":
            self._update_order_exchange(actor, match.group(1))
            return
        if path == "/api/v1/admin/cases" and self.command == "GET":
            with connect() as db:
                rows = db.execute(
                    """SELECT s.ticket_id AS id,s.customer_id,s.order_id,s.subject,s.message,
                              s.status,s.created_at,s.resolved_at AS updated_at,s.issue_category,
                              s.priority,c.email,
                              TRIM(COALESCE(c.first_name,'')||' '||COALESCE(c.last_name,'')) AS name,
                              o.order_number AS orderNumber
                       FROM Support_Tickets s LEFT JOIN Customers c ON c.customer_id=s.customer_id
                       LEFT JOIN Orders o ON o.order_id=s.order_id
                       ORDER BY s.created_at DESC LIMIT 500"""
                ).fetchall()
            self._send(200, [dict(row) for row in rows])
            return
        if path == "/api/v1/admin/cases" and self.command == "POST":
            self._create_case(actor)
            return
        match = re.fullmatch(r"/api/v1/admin/cases/([1-9][0-9]*)", path)
        if match and self.command == "PATCH":
            self._update_case(actor, match.group(1))
            return
        if path == "/api/v1/admin/reports/sales" and self.command == "GET":
            self._sales_report(query)
            return
        if path == "/api/v1/orders" and self.command == "POST":
            self._create_order()
            return
        if path == "/api/v1/payments/razorpay/order" and self.command == "POST":
            self._create_razorpay_order(actor)
            return
        if path == "/api/v1/payments/razorpay/verify" and self.command == "POST":
            self._verify_razorpay_payment(actor)
            return
        if path == "/api/v1/shipments/delhivery" and self.command == "POST":
            self._create_delhivery_shipment(actor)
            return
        raise ApiError(404, "not_found", "No API route matches this request.")

    def _create_product(self, actor: str) -> None:
        payload = self._body()
        slug = str(payload.get("slug", payload.get("id", ""))).strip().lower()
        name = str(payload.get("name", "")).strip()
        category = str(payload.get("category", "")).strip()
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise ApiError(400, "invalid_product_slug", "Product URL slug must be lowercase and URL-safe.")
        if not name or len(name) > 160 or not category:
            raise ApiError(400, "invalid_product", "Product name and category are required.")

        genre_id = _numeric_id(payload.get("genreId", ""), "Genre ID")

        images = payload.get("images", [])
        if not isinstance(images, list) or len(images) > 10:
            raise ApiError(400, "invalid_images", "Provide up to 10 product image URLs.")
        for image in images:
            if not isinstance(image, str) or len(image) > 1000 or not (
                image.startswith("https://") or image.startswith("http://") or image.startswith("/assets/")
                or re.fullmatch(r"photo-[A-Za-z0-9-]+", image)
            ):
                raise ApiError(400, "invalid_images", "Images must use HTTPS/HTTP URLs, /assets/ paths, or Unsplash photo IDs.")
        images = list(dict.fromkeys(image.strip() for image in images if image.strip()))

        variants = payload.get("variants")
        if variants is None:
            variants = [{
                "sku": f"LEGACY-{slug.upper()}",
                "size": payload.get("size", ""),
                "color": payload.get("color", ""),
                "cost": payload.get("cost", 0),
                "mrp": payload.get("mrp", payload.get("price", 0)),
                "price": payload.get("price", payload.get("mrp", 0)),
                "stockByWarehouse": payload.get("stockByWarehouse", {}),
            }]
        if not isinstance(variants, list) or not variants or len(variants) > 200:
            raise ApiError(400, "invalid_variants", "Add between 1 and 200 product variants.")

        normalized_variants = []
        seen_skus = set()
        for variant in variants:
            if not isinstance(variant, dict):
                raise ApiError(400, "invalid_variant", "Each variant must be an object.")
            sku = str(variant.get("sku", "")).strip().upper()
            if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,63}", sku) or sku in seen_skus:
                raise ApiError(400, "invalid_sku", "Each variant needs a unique SKU (2–64 letters, digits, hyphens, or underscores).")
            seen_skus.add(sku)
            try:
                cost_paise = _money_paise(variant.get("cost", 0), "cost")
                mrp_paise = _money_paise(variant.get("mrp"), "MRP")
                price_paise = _money_paise(variant.get("price", variant.get("mrp")), "selling price")
            except ValueError as error:
                raise ApiError(400, "invalid_price", str(error)) from error
            if mrp_paise < price_paise:
                raise ApiError(400, "invalid_mrp", "MRP cannot be less than the selling price.")
            size = str(variant.get("size", "")).strip()
            colour = str(variant.get("color", variant.get("colour", ""))).strip()
            if len(size) > 80 or not colour or len(colour) > 100:
                raise ApiError(400, "invalid_variant", "Provide a valid size and colour for every SKU.")
            stock_by_warehouse = variant.get("stockByWarehouse", {})
            if not isinstance(stock_by_warehouse, dict):
                raise ApiError(400, "invalid_stock", "Stock must be supplied by warehouse ID.")
            normalized_stock = {}
            for warehouse_id, raw_quantity in stock_by_warehouse.items():
                try:
                    warehouse_id = _numeric_id(warehouse_id, "Location ID")
                    quantity = int(raw_quantity)
                except (TypeError, ValueError):
                    raise ApiError(400, "invalid_stock", "Warehouse stock values must be non-negative integers.")
                if quantity < 0 or quantity > 1_000_000:
                    raise ApiError(400, "invalid_stock", "Warehouse stock must be between zero and 1,000,000.")
                normalized_stock[warehouse_id] = quantity
            normalized_variants.append({
                "sku": sku, "size": size, "color": colour, "cost": cost_paise,
                "mrp": mrp_paise, "price": price_paise, "stock": normalized_stock,
            })
        first_variant = normalized_variants[0]
        with connect() as db:
            try:
                genre = db.execute("SELECT genre_id FROM App_Catalog_Genres WHERE genre_id=?", (genre_id,)).fetchone()
                if not genre:
                    raise ApiError(400, "invalid_genre", "Select a genre from the catalog taxonomy.")
                catalog_category_id = _get_or_create_catalog_category(db, category, genre_id)
                for variant in normalized_variants:
                    warehouse_ids = db.execute("SELECT location_id FROM Locations WHERE is_active=1").fetchall()
                    active_warehouse_ids = {row["location_id"] for row in warehouse_ids}
                    if set(variant["stock"]) - active_warehouse_ids:
                        raise ApiError(400, "invalid_warehouse", "Stock references a warehouse that does not exist or is inactive.")
                    variant["stock"] = {**{warehouse_id: 0 for warehouse_id in active_warehouse_ids}, **variant["stock"]}
                db.execute(
                    """INSERT INTO Products(product_name,slug,category_id,audience,product_type,
                       description,product_status,is_featured,created_at,updated_at,additional_information,badge)
                       VALUES(?,?,?,?,?,?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,?,?)""",
                    (name, slug, catalog_category_id, genre_id, "Apparel",
                     str(payload.get("description", ""))[:5000], "Active",
                     str(payload.get("additionalInformation", ""))[:5000],
                     str(payload.get("badge", ""))[:100]),
                )
                product_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                db.executemany(
                    """INSERT INTO Product_Images(product_id,position,image_url,alt_text,is_primary)
                       VALUES(?,?,?,?,?)""",
                    [(product_id, index, image, name, int(index == 0))
                     for index, image in enumerate(images)],
                )
                for variant in normalized_variants:
                    db.execute(
                        """INSERT INTO Product_Variants(
                               product_id,sku,size_name,colour_name,cost_price,mrp,selling_price,variant_status)
                           VALUES(?,?,?,?,?,?,?, 'Active')""",
                        (product_id, variant["sku"], variant["size"], variant["color"],
                         _legacy_money(variant["cost"]), _legacy_money(variant["mrp"]),
                         _legacy_money(variant["price"])),
                    )
                    variant_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                    for warehouse_id, quantity in variant["stock"].items():
                        db.execute(
                            """INSERT INTO Inventory_Balances(
                                   variant_id,location_id,on_hand_qty,reserved_qty,safety_stock_qty,
                                   reorder_point_qty,incoming_qty,updated_at)
                               VALUES(?,?,?,0,0,0,0,CURRENT_TIMESTAMP)""",
                            (variant_id, warehouse_id, quantity),
                        )
                audit(db, actor, "product.created", "product", product_id, {
                    "genre": genre_id, "category": catalog_category_id,
                    "variants": [variant["sku"] for variant in normalized_variants],
                    "imageCount": len(images),
                })
            except sqlite3.IntegrityError as error:
                raise ApiError(409, "product_conflict", "That product slug, SKU, or catalog category already exists.") from error
        self._send(201, {"id": product_id, "slug": slug, "skus": [variant["sku"] for variant in normalized_variants], "message": "Product catalog entry created."})

    def _upload_media(self, actor: str) -> None:
        payload = self._body()
        content_type = str(payload.get("contentType", "")).lower()
        extensions = {
            "image/jpeg": ("jpg", lambda data: data.startswith(b"\xff\xd8\xff")),
            "image/png": ("png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
            "image/gif": ("gif", lambda data: data.startswith((b"GIF87a", b"GIF89a"))),
            "image/webp": ("webp", lambda data: data.startswith(b"RIFF") and data[8:12] == b"WEBP"),
        }
        if content_type not in extensions:
            raise ApiError(400, "invalid_image_type", "Upload a JPG, PNG, GIF, or WebP image.")
        try:
            image_data = base64.b64decode(str(payload.get("data", "")), validate=True)
        except (binascii.Error, ValueError) as error:
            raise ApiError(400, "invalid_image", "Image data must be valid base64.") from error
        extension, validate_signature = extensions[content_type]
        if not image_data or len(image_data) > 4_000_000 or not validate_signature(image_data):
            raise ApiError(400, "invalid_image", "Image must be valid and no larger than 4 MB.")
        filename = f"{secrets.token_hex(16)}.{extension}"
        upload_dir = ROOT / "assets" / "uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        (upload_dir / filename).write_bytes(image_data)
        with connect() as db:
            audit(db, actor, "media.uploaded", "media", filename, {"contentType": content_type, "bytes": len(image_data)})
        self._send(201, {"url": f"/assets/uploads/{filename}"})

    def _update_product(self, actor: str, product_id: str) -> None:
        product_id = _numeric_id(product_id, "Product ID")
        payload = self._body()
        allowed = {"name", "category", "description", "additionalInformation", "color", "image", "price", "cost", "mrp", "badge", "active"}
        if not payload or set(payload) - allowed:
            raise ApiError(400, "invalid_fields", "Provide one or more supported product fields only.")
        with connect() as db:
            current = db.execute(
                """SELECT p.*,p.product_name AS name,c.category_name FROM Products p
                   JOIN Categories c ON c.category_id=p.category_id WHERE p.product_id=?""",
                (product_id,),
            ).fetchone()
            if not current:
                raise ApiError(404, "product_not_found", "Product not found.")
            name = str(payload.get("name", current["name"])).strip()
            category = str(payload.get("category", "")).strip() if "category" in payload else None
            if not name or len(name) > 160 or (category is not None and not category):
                raise ApiError(400, "invalid_product", "Product name and category must not be empty.")
            variant = db.execute(
                """SELECT * FROM Product_Variants WHERE product_id=? AND variant_status='Active'
                   ORDER BY variant_id LIMIT 1""", (product_id,)
            ).fetchone()
            price_paise = int(round((variant["selling_price"] or 0) * 100)) if variant else 0
            cost_paise = int(round((variant["cost_price"] or 0) * 100)) if variant else 0
            mrp_paise = int(round((variant["mrp"] or 0) * 100)) if variant else 0
            for key, label in (
                ("price", "Selling price"),
                ("cost", "Cost"),
                ("mrp", "MRP"),
            ):
                if key in payload:
                    try:
                        new_value = _money_paise(payload[key], label)
                    except ValueError as error:
                        raise ApiError(400, "invalid_price", str(error)) from error
                    if key == "price": price_paise = new_value
                    elif key == "cost": cost_paise = new_value
                    else: mrp_paise = new_value
            if mrp_paise < price_paise:
                raise ApiError(400, "invalid_mrp", "MRP cannot be less than the selling price.")
            category_id = current["category_id"]
            if category is not None:
                genre = current["audience"]
                if genre is None:
                    genre_row = db.execute(
                        "SELECT genre_id FROM App_Catalog_Genres WHERE genre_slug='unassigned'"
                    ).fetchone()
                    genre = genre_row["genre_id"] if genre_row else None
                if genre is None:
                    raise ApiError(409, "product_genre_missing", "The product cannot be assigned to a category because its genre is missing.")
                category_id = _get_or_create_catalog_category(db, category, genre)
            status = "Active" if bool(payload.get("active", current["product_status"] == "Active")) else "Inactive"
            db.execute(
                """UPDATE Products SET product_name=?,category_id=?,description=?,additional_information=?,
                   product_status=?,badge=?,updated_at=CURRENT_TIMESTAMP WHERE product_id=?""",
                (name, category_id, str(payload.get("description", current["description"]))[:5000],
                 str(payload.get("additionalInformation", current["additional_information"]))[:5000],
                 status, str(payload.get("badge", current["badge"]))[:100], product_id),
            )
            if any(key in payload for key in ("price", "cost", "mrp")):
                db.execute(
                    """UPDATE Product_Variants SET selling_price=?,cost_price=?,mrp=?
                       WHERE product_id=? AND variant_status='Active'""",
                    (_legacy_money(price_paise), _legacy_money(cost_paise), _legacy_money(mrp_paise), product_id),
                )
            if "color" in payload and variant:
                db.execute(
                    "UPDATE Product_Variants SET colour_name=? WHERE product_id=? AND variant_status='Active'",
                    (str(payload["color"])[:100], product_id),
                )
            if "image" in payload:
                image_url = str(payload["image"])[:1000]
                db.execute(
                    """INSERT INTO Product_Images(product_id,position,image_url,alt_text,is_primary)
                       VALUES(?,0,?,?,1)
                       ON CONFLICT(product_id,position) DO UPDATE SET image_url=excluded.image_url,is_primary=1""",
                    (product_id, image_url, name),
                )
            audit(db, actor, "product.updated", "product", product_id, {"fields": sorted(payload)})
        self._send(200, {"id": product_id, "message": "Product updated."})

    def _adjust_inventory(self, actor: str) -> None:
        payload = self._body()
        raw_product_id = str(payload.get("productId", "")).strip()
        product_id = _numeric_id(raw_product_id, "Product ID") if raw_product_id else None
        sku = str(payload.get("sku", "")).strip().upper()
        warehouse_id = _numeric_id(payload.get("warehouseId", ""), "Location ID")
        try:
            delta = int(payload.get("quantityDelta"))
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_quantity", "Quantity adjustment must be a non-zero integer.")
        reason = str(payload.get("reason", "")).strip()
        if not delta or abs(delta) > 100_000 or not reason or len(reason) > 100:
            raise ApiError(400, "invalid_adjustment", "A reason and a non-zero adjustment within 100,000 units are required.")
        with connect() as db:
            if not sku:
                active_variants = db.execute(
                    """SELECT sku FROM Product_Variants
                       WHERE product_id=? AND variant_status='Active'""",
                    (product_id,),
                ).fetchall()
                if len(active_variants) == 1:
                    sku = active_variants[0]["sku"]
                elif len(active_variants) > 1:
                    raise ApiError(400, "sku_required", "Choose a specific SKU when adjusting stock for a product with multiple variants.")
            variant = db.execute(
                """SELECT variant_id,product_id FROM Product_Variants
                   WHERE sku=? AND variant_status='Active'""", (sku,)
            ).fetchone()
            if not variant or (product_id is not None and variant["product_id"] != product_id):
                raise ApiError(404, "variant_not_found", "The selected SKU was not found for this product.")
            product_id = variant["product_id"]
            current = db.execute(
                """SELECT on_hand_qty,reserved_qty FROM Inventory_Balances
                   WHERE variant_id=? AND location_id=?""",
                (variant["variant_id"], warehouse_id),
            ).fetchone()
            if not current:
                raise ApiError(404, "inventory_not_found", "Product or warehouse stock record not found.")
            quantity = current["on_hand_qty"] + delta
            if quantity < 0:
                raise ApiError(409, "insufficient_stock", "Adjustment would make stock negative.")
            reserved_quantity = current["reserved_qty"]
            db.execute(
                """UPDATE Inventory_Balances SET on_hand_qty=?,updated_at=CURRENT_TIMESTAMP
                   WHERE variant_id=? AND location_id=?""",
                (quantity, variant["variant_id"], warehouse_id),
            )
            db.execute(
                """INSERT INTO Inventory_Movements(
                       occurred_at,variant_id,quantity,movement_type,
                       from_location_id,to_location_id,recorded_by,notes)
                   VALUES(CURRENT_TIMESTAMP,?,?,'adjustment',?,?,?,?)""",
                (variant["variant_id"], delta,
                 warehouse_id if delta < 0 else None, warehouse_id if delta > 0 else None,
                 actor, f"{reason}: {str(payload.get('note', ''))[:450]}"),
            )
            audit(db, actor, "inventory.adjusted", "product", product_id, {"sku": sku, "warehouseId": warehouse_id, "delta": delta, "reason": reason})
        self._send(200, {"productId": product_id, "sku": sku or None, "warehouseId": warehouse_id, "quantity": quantity})

    def _create_warehouse(self, actor: str) -> None:
        payload = self._body()
        name = str(payload.get("name", "")).strip()
        location_type = str(payload.get("locationType", "Warehouse")).strip()
        if not name or len(name) > 120:
            raise ApiError(400, "invalid_warehouse", "Provide a location name.")
        if location_type not in {"Warehouse", "Store"}:
            raise ApiError(400, "invalid_location_type", "Location type must be Warehouse or Store.")
        with connect() as db:
            result = db.execute(
                """INSERT INTO Locations(location_name,location_type,city,is_active,address)
                   VALUES(?,?,'',1,?)""",
                (name, location_type, str(payload.get("address", ""))[:500]),
            )
            warehouse_id = result.lastrowid
            db.execute(
                """INSERT INTO Inventory_Balances(
                       variant_id,location_id,on_hand_qty,reserved_qty,safety_stock_qty,
                       reorder_point_qty,incoming_qty,updated_at)
                   SELECT variant_id,?,0,0,0,0,0,CURRENT_TIMESTAMP FROM Product_Variants
                   WHERE variant_status='Active'""",
                (warehouse_id,),
            )
            audit(db, actor, "warehouse.created", "warehouse", warehouse_id, {})
        self._send(201, {"id": warehouse_id, "name": name, "locationType": location_type})

    def _create_case(self, actor: str) -> None:
        payload = self._body()
        subject = str(payload.get("subject", "")).strip()
        message = str(payload.get("message", "")).strip()
        email = str(payload.get("email", "")).strip().lower()
        if not subject or not message or not email or len(subject) > 200 or len(message) > 5000 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise ApiError(400, "invalid_case", "A valid customer email, subject, and message are required.")
        with connect() as db:
            customer = db.execute("SELECT customer_id FROM Customers WHERE email=? COLLATE NOCASE", (email,)).fetchone()
            if not customer:
                first, _, last = str(payload.get("name", "")).strip()[:160].partition(" ")
                result = db.execute(
                    """INSERT INTO Customers(created_at,first_name,last_name,email,
                       marketing_consent_email,marketing_consent_sms,customer_status)
                       VALUES(?,?,?, ?,0,0,'active')""",
                    (datetime.now().isoformat(timespec="seconds"), first, last, email),
                )
                customer_id = result.lastrowid
            else:
                customer_id = customer["customer_id"]
            raw_order_id = str(payload.get("orderId", "")).strip()
            order_id = _numeric_id(raw_order_id, "Order ID") if raw_order_id else None
            if order_id and not db.execute("SELECT order_id FROM Orders WHERE order_id=? AND customer_id=?", (order_id, customer_id)).fetchone():
                raise ApiError(400, "invalid_order", "The order was not found for this customer.")
            result = db.execute(
                """INSERT INTO Support_Tickets(customer_id,order_id,channel,issue_category,
                       priority,status,created_at,subject,message)
                   VALUES(?,?,'web','general','normal','open',?,?,?)""",
                (customer_id, order_id, datetime.now().isoformat(timespec="seconds"), subject, message),
            )
            case_id = result.lastrowid
            audit(db, actor, "case.created", "support_case", case_id, {})
        self._send(201, {"id": case_id, "status": "open"})

    def _update_case(self, actor: str, case_id: str) -> None:
        case_id = _numeric_id(case_id, "Case ID")
        status = str(self._body().get("status", ""))
        if status not in {"open", "in_progress", "resolved"}:
            raise ApiError(400, "invalid_status", "Status must be open, in_progress, or resolved.")
        stored_status = {"open": "open", "in_progress": "in_progress", "resolved": "resolved"}[status]
        with connect() as db:
            result = db.execute(
                """UPDATE Support_Tickets SET status=?,
                   resolved_at=CASE WHEN ?='resolved' THEN CURRENT_TIMESTAMP ELSE NULL END WHERE ticket_id=?""",
                (stored_status, status, case_id),
            )
            if not result.rowcount:
                raise ApiError(404, "case_not_found", "Customer-service case not found.")
            audit(db, actor, "case.status_changed", "support_case", str(case_id), {"status": status})
        self._send(200, {"id": case_id, "status": status})

    def _sales_report(self, query: dict[str, list[str]]) -> None:
        start = query.get("from", [date.today().replace(day=1).isoformat()])[0]
        end = query.get("to", [date.today().isoformat()])[0]
        try:
            date.fromisoformat(start)
            date.fromisoformat(end)
        except ValueError as error:
            raise ApiError(400, "invalid_date", "Report dates must use YYYY-MM-DD format.") from error
        if start > end:
            raise ApiError(400, "invalid_date_range", "The start date must not be after the end date.")
        with connect() as db:
            summary = db.execute(
                """SELECT COUNT(*) AS orderCount,CAST(ROUND(COALESCE(SUM(grand_total),0)*100) AS INTEGER) AS revenuePaise,
                   CAST(ROUND(COALESCE(SUM(subtotal),0)*100) AS INTEGER) AS subtotalPaise
                   FROM Orders WHERE payment_status='paid' AND date(created_at) BETWEEN ? AND ?""",
                (start, end),
            ).fetchone()
            daily = db.execute(
                """SELECT date(created_at) AS day,COUNT(*) AS orderCount,
                   CAST(ROUND(SUM(grand_total)*100) AS INTEGER) AS revenuePaise
                   FROM Orders WHERE payment_status='paid' AND date(created_at) BETWEEN ? AND ?
                   GROUP BY date(created_at) ORDER BY day""",
                (start, end),
            ).fetchall()
            top_products = db.execute(
                """SELECT i.product_name_snapshot AS name,SUM(i.quantity) AS units,
                   CAST(ROUND(SUM(i.line_total)*100) AS INTEGER) AS revenuePaise FROM Order_Items i
                   JOIN Orders o ON o.order_id=i.order_id WHERE o.payment_status='paid'
                   AND date(o.created_at) BETWEEN ? AND ? GROUP BY i.product_id
                   ORDER BY units DESC LIMIT 10""",
                (start, end),
            ).fetchall()
        self._send(200, {
            "from": start, "to": end, "currency": "INR",
            "orderCount": summary["orderCount"], "revenue": inr(summary["revenuePaise"]),
            "subtotal": inr(summary["subtotalPaise"]),
            "daily": [dict(row) | {"revenue": inr(row["revenuePaise"])} for row in daily],
            "topProducts": [dict(row) | {"revenue": inr(row["revenuePaise"])} for row in top_products],
        })

    def _admin_order_rows(
        self, limit: int | None = None, order_ids: list[int] | None = None
    ) -> list[dict]:
        sql = """SELECT o.order_id AS id,o.order_number,o.order_status AS status,
                        o.payment_status,o.created_at,o.shipping_state,
                        CAST(ROUND(o.subtotal*100) AS INTEGER) AS subtotal_paise,
                        CAST(ROUND(o.shipping_amount*100) AS INTEGER) AS shipping_paise,
                        CAST(ROUND(o.grand_total*100) AS INTEGER) AS total_paise,
                        o.shipping_address,o.shipping_city,o.shipping_postal_code,
                        o.fulfillment_location_id,l.location_name AS warehouse,
                        (SELECT COUNT(*) FROM Order_Items i
                         JOIN App_Order_Item_Allocations a ON a.order_item_id=i.order_item_id
                         WHERE i.order_id=o.order_id) AS allocation_count,
                        (SELECT COUNT(*) FROM Order_Items i WHERE i.order_id=o.order_id) AS item_count,
                        c.email,TRIM(COALESCE(c.first_name,'')||' '||COALESCE(c.last_name,'')) AS name,c.phone,
                        (SELECT e.status FROM App_Order_Exchanges e
                         WHERE e.order_id=o.order_id
                         ORDER BY e.exchange_id DESC LIMIT 1) AS exchange_status,
                        COALESCE((SELECT shipment_status FROM Shipments s
                                  WHERE s.order_id=o.order_id ORDER BY s.shipment_id DESC LIMIT 1),
                                 o.fulfilment_status) AS shipment_status,
                        (SELECT tracking_number FROM Shipments s
                         WHERE s.order_id=o.order_id ORDER BY s.shipment_id DESC LIMIT 1) AS tracking_number
                 FROM Orders o LEFT JOIN Customers c ON c.customer_id=o.customer_id
                 LEFT JOIN Locations l ON l.location_id=o.fulfillment_location_id
                 """
        parameters: list = []
        if order_ids is not None:
            if not order_ids:
                return []
            placeholders = ",".join("?" for _ in order_ids)
            sql += f" WHERE o.order_id IN ({placeholders})"
            parameters.extend(order_ids)
        sql += " ORDER BY o.created_at DESC,o.order_id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            parameters.append(limit)
        with connect() as db:
            rows = db.execute(sql, parameters).fetchall()
            orders = [dict(row) | {
                "subtotal": inr(row["subtotal_paise"]),
                "shipping": inr(row["shipping_paise"]),
                "total": inr(row["total_paise"]),
                "items": [],
            } for row in rows]
            if not orders:
                return orders
        orders_by_id = {order["id"]: order for order in orders}
        order_ids = list(orders_by_id)
        with connect() as db:
            for start in range(0, len(order_ids), 500):
                order_batch = order_ids[start:start + 500]
                placeholders = ",".join("?" for _ in order_batch)
                items = db.execute(
                    f"""SELECT order_id,order_item_id,variant_id AS variantId,
                               sku_snapshot AS sku,product_name_snapshot AS name,
                               size_snapshot AS size,colour_snapshot AS colour,quantity,
                               CAST(ROUND(unit_selling_price*100) AS INTEGER) AS unit_price_paise,
                               CAST(ROUND(line_total*100) AS INTEGER) AS line_total_paise
                        FROM Order_Items WHERE order_id IN ({placeholders})
                        ORDER BY order_id,order_item_id""",
                    tuple(order_batch),
                ).fetchall()
                for item in items:
                    orders_by_id[item["order_id"]]["items"].append(
                        dict(item) | {
                            "unitPrice": inr(item["unit_price_paise"]),
                            "lineTotal": inr(item["line_total_paise"]),
                        }
                    )
        with connect() as db:
            for order in orders:
                location_id = order["fulfillment_location_id"]
                location_name = order["warehouse"]
                reasons = []
                if str(order["payment_status"] or "").lower() != "paid":
                    reasons.append("Payment is not confirmed.")
                for field, label in (
                    ("shipping_address", "street address"),
                    ("shipping_state", "state"),
                    ("shipping_city", "city"),
                    ("shipping_postal_code", "PIN code"),
                ):
                    if not order[field]:
                        reasons.append(f"Missing shipping {label}.")
                if not location_id or order["allocation_count"] != order["item_count"]:
                    candidate = _find_fulfillment_location(db, order["id"])
                    if candidate:
                        location_id = candidate
                        location = db.execute(
                            "SELECT location_name FROM Locations WHERE location_id=? AND is_active=1",
                            (candidate,),
                        ).fetchone()
                        location_name = location["location_name"] if location else ""
                    else:
                        reasons.append("No single active warehouse has enough available stock for every item.")
                elif not location_name:
                    reasons.append("The assigned warehouse is inactive or unavailable.")
                order["warehouseId"] = location_id
                order["warehouse"] = location_name or ""
                order["canShip"] = not reasons
                order["shipabilityReasons"] = reasons
                if order["exchange_status"]:
                    order["displayStatus"] = order["exchange_status"]
                else:
                    order["displayStatus"] = order["status"]
        return orders

    def _export_order_labels(self, query: dict[str, list[str]]) -> None:
        token = os.environ.get("DELHIVERY_API_TOKEN", "")
        if not token:
            raise ApiError(503, "delhivery_not_configured", "Configure Delhivery credentials in Admin → Modules first.")
        raw_ids = query.get("ids", [])
        if not raw_ids:
            raise ApiError(400, "invalid_order_selection", "Select one or more booked orders for label printing.")
        values = raw_ids[0].split(",")
        if not all(values) or len(values) > 100:
            raise ApiError(400, "invalid_order_selection", "Select between 1 and 100 orders for label printing.")
        order_ids = list(dict.fromkeys(_numeric_id(value, "Order ID") for value in values))
        placeholders = ",".join("?" for _ in order_ids)
        with connect() as db:
            shipments = db.execute(
                f"""SELECT o.order_id,s.tracking_number FROM Orders o
                    JOIN Shipments s ON s.order_id=o.order_id
                    WHERE o.order_id IN ({placeholders}) AND COALESCE(s.tracking_number,'')<>''
                    AND s.shipment_id=(SELECT MAX(s2.shipment_id) FROM Shipments s2 WHERE s2.order_id=o.order_id)
                    ORDER BY o.order_id""",
                tuple(order_ids),
            ).fetchall()
        if len(shipments) != len(order_ids):
            raise ApiError(409, "labels_unavailable", "Every selected order must have a booked shipment with a tracking number.")
        waybills = [str(row["tracking_number"]) for row in shipments]
        endpoint = os.environ.get(
            "DELHIVERY_LABEL_API_URL",
            "https://track.delhivery.com/api/p/packing_slip",
        )
        parsed = urlparse(endpoint)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ApiError(503, "invalid_label_endpoint", "Delhivery label endpoint must use HTTPS.")
        query_string = urlencode({"wbns": ",".join(waybills), "pdf": "true"})
        url = endpoint + ("&" if parsed.query else "?") + query_string
        request = urllib.request.Request(
            url,
            headers={"Authorization": "Token " + token},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                body = response.read(12_000_001)
                content_type = response.headers.get_content_type()
        except urllib.error.HTTPError as error:
            logger.error("Delhivery label request rejected with HTTP %s", error.code)
            raise ApiError(502, "label_request_failed", f"Delhivery rejected the label request (HTTP {error.code}).") from error
        except (urllib.error.URLError, TimeoutError) as error:
            logger.error("Delhivery label request failed: %s", type(error).__name__)
            raise ApiError(502, "provider_unavailable", "Delhivery could not be reached to retrieve the shipping label.") from error
        if len(body) > 12_000_000 or content_type != "application/pdf" or not body.startswith(b"%PDF-"):
            raise ApiError(502, "provider_invalid_response", "Delhivery did not return a valid PDF shipping label.")
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", 'inline; filename="shipping-labels.pdf"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _get_admin_order(self, raw_order_id: str) -> None:
        order_id = _numeric_id(raw_order_id, "Order ID")
        rows = self._admin_order_rows(order_ids=[order_id])
        if not rows:
            raise ApiError(404, "order_not_found", f"Order {order_id} was not found.")
        with connect() as db:
            history = db.execute(
                """SELECT status,actor,note,created_at FROM App_Order_Status_History
                   WHERE order_id=? ORDER BY status_history_id""",
                (order_id,),
            ).fetchall()
            exchanges = db.execute(
                """SELECT exchange_id AS id,status,reason,requested_at,received_at,
                          inspected_at,inspection_result,replacement_order_id
                   FROM App_Order_Exchanges WHERE order_id=? ORDER BY exchange_id DESC""",
                (order_id,),
            ).fetchall()
            exchange_details = []
            for exchange in exchanges:
                details = dict(exchange)
                details["items"] = [
                    dict(item) for item in db.execute(
                        """SELECT ei.order_item_id AS orderItemId,ei.quantity,
                                  i.product_name_snapshot AS name,i.sku_snapshot AS sku
                           FROM App_Order_Exchange_Items ei
                           JOIN Order_Items i ON i.order_item_id=ei.order_item_id
                           WHERE ei.exchange_id=? ORDER BY ei.order_item_id""",
                        (exchange["id"],),
                    ).fetchall()
                ]
                exchange_details.append(details)
        order = rows[0]
        order["statusHistory"] = [dict(row) for row in history]
        order["exchanges"] = exchange_details
        self._send(200, order)

    def _recheck_order_shipability(self, actor: str, raw_order_id: str) -> None:
        order_id = _numeric_id(raw_order_id, "Order ID")
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            order = db.execute(
                "SELECT payment_status FROM Orders WHERE order_id=?",
                (order_id,),
            ).fetchone()
            if not order:
                raise ApiError(404, "order_not_found", f"Order {order_id} was not found.")
            if str(order["payment_status"]).lower() != "paid":
                raise ApiError(409, "order_not_paid", "Only paid orders can be checked for fulfillment.")
            previous = db.execute(
                "SELECT fulfillment_location_id FROM Orders WHERE order_id=?",
                (order_id,),
            ).fetchone()["fulfillment_location_id"]
            location_id = _allocate_order_stock(db, actor, order_id)
            if location_id and not previous:
                audit(db, actor, "order.stock_allocated", "order", order_id, {"locationId": location_id})
        rows = self._admin_order_rows(order_ids=[order_id])
        self._send(200, {
            "id": order_id,
            "canShip": rows[0]["canShip"],
            "warehouse": rows[0]["warehouse"],
            "shipabilityReasons": rows[0]["shipabilityReasons"],
        })

    def _create_order_exchange(self, actor: str, raw_order_id: str) -> None:
        order_id = _numeric_id(raw_order_id, "Order ID")
        payload = self._body()
        reason = str(payload.get("reason", "")).strip()
        items = payload.get("items")
        if not reason or len(reason) > 500:
            raise ApiError(400, "invalid_exchange_reason", "Provide an exchange reason of up to 500 characters.")
        if not isinstance(items, list) or not items or len(items) > 50:
            raise ApiError(400, "invalid_exchange_items", "Select between 1 and 50 order items for exchange.")
        normalized: dict[int, int] = {}
        for item in items:
            if not isinstance(item, dict):
                raise ApiError(400, "invalid_exchange_items", "Each exchange item must specify an order item and quantity.")
            item_id = _numeric_id(item.get("orderItemId", ""), "Order item ID")
            try:
                quantity = int(item.get("quantity"))
            except (TypeError, ValueError):
                raise ApiError(400, "invalid_exchange_quantity", "Exchange quantities must be positive whole numbers.")
            if quantity < 1:
                raise ApiError(400, "invalid_exchange_quantity", "Exchange quantities must be positive whole numbers.")
            normalized[item_id] = normalized.get(item_id, 0) + quantity
        with connect() as db:
            order = db.execute(
                "SELECT order_status FROM Orders WHERE order_id=?",
                (order_id,),
            ).fetchone()
            if not order:
                raise ApiError(404, "order_not_found", f"Order {order_id} was not found.")
            if str(order["order_status"]).lower() != "delivered":
                raise ApiError(409, "exchange_not_available", "An exchange can be requested only for a delivered order.")
            if db.execute(
                """SELECT 1 FROM App_Order_Exchanges
                   WHERE order_id=? AND status<>'exchange_rejected' LIMIT 1""",
                (order_id,),
            ).fetchone():
                raise ApiError(409, "exchange_already_requested", "An active exchange already exists for this order.")
            for item_id, quantity in normalized.items():
                item = db.execute(
                    "SELECT quantity FROM Order_Items WHERE order_item_id=? AND order_id=?",
                    (item_id, order_id),
                ).fetchone()
                if not item or quantity > item["quantity"]:
                    raise ApiError(400, "invalid_exchange_quantity", "Exchange quantity exceeds the delivered order quantity.")
            cursor = db.execute(
                """INSERT INTO App_Order_Exchanges(order_id,status,reason)
                   VALUES(?,'exchange_requested',?)""",
                (order_id, reason),
            )
            exchange_id = cursor.lastrowid
            db.executemany(
                """INSERT INTO App_Order_Exchange_Items(exchange_id,order_item_id,quantity)
                   VALUES(?,?,?)""",
                [(exchange_id, item_id, quantity) for item_id, quantity in normalized.items()],
            )
            audit(db, actor, "order.exchange_requested", "exchange", exchange_id, {"orderId": order_id})
        self._send(201, {"id": exchange_id, "orderId": order_id, "status": "exchange_requested"})

    def _update_order_exchange(self, actor: str, raw_exchange_id: str) -> None:
        exchange_id = _numeric_id(raw_exchange_id, "Exchange ID")
        payload = self._body()
        target = str(payload.get("status", "")).strip().lower()
        transitions = {
            "exchange_requested": {"exchange_approved", "exchange_rejected"},
            "exchange_approved": {"scheduled_for_pickup"},
            "scheduled_for_pickup": {"pickup_rescheduled", "picked_up_returning_to_origin"},
            "pickup_rescheduled": {"scheduled_for_pickup", "picked_up_returning_to_origin"},
            "picked_up_returning_to_origin": {"reached_origin"},
            "reached_origin": {"inspect"},
            "inspect": {"damaged", "refurbish", "restock"},
        }
        if target not in {status for states in transitions.values() for status in states}:
            raise ApiError(400, "invalid_exchange_status", "The requested exchange status is not supported.")
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            exchange = db.execute(
                "SELECT * FROM App_Order_Exchanges WHERE exchange_id=?",
                (exchange_id,),
            ).fetchone()
            if not exchange:
                raise ApiError(404, "exchange_not_found", f"Exchange {exchange_id} was not found.")
            current = exchange["status"]
            if target not in transitions.get(current, set()):
                raise ApiError(409, "invalid_exchange_transition", f"Exchange cannot move from {current.replace('_', ' ')} to {target.replace('_', ' ')}.")
            if target in {"damaged", "refurbish", "restock"}:
                if not exchange["received_at"]:
                    raise ApiError(409, "exchange_item_not_received", "Receive the returned item before inspection.")
                if target == "restock":
                    quantities = {
                        row["order_item_id"]: row["quantity"]
                        for row in db.execute(
                            """SELECT order_item_id,quantity FROM App_Order_Exchange_Items
                               WHERE exchange_id=?""",
                            (exchange_id,),
                        ).fetchall()
                    }
                    _restock_order_items(db, actor, exchange["order_id"], quantities)
                if not exchange["replacement_order_id"]:
                    replacement_id = self._create_exchange_replacement(db, actor, exchange_id)
                else:
                    replacement_id = exchange["replacement_order_id"]
                db.execute(
                    """UPDATE App_Order_Exchanges SET status=?,inspected_at=CURRENT_TIMESTAMP,
                              inspection_result=?,replacement_order_id=? WHERE exchange_id=?""",
                    (target, target, replacement_id, exchange_id),
                )
            elif target == "reached_origin":
                db.execute(
                    """UPDATE App_Order_Exchanges SET status=?,received_at=CURRENT_TIMESTAMP
                       WHERE exchange_id=?""",
                    (target, exchange_id),
                )
            else:
                db.execute(
                    "UPDATE App_Order_Exchanges SET status=? WHERE exchange_id=?",
                    (target, exchange_id),
                )
            audit(db, actor, "exchange.status_changed", "exchange", exchange_id, {"from": current, "status": target})
        self._send(200, {"id": exchange_id, "status": target, "replacementOrderId": replacement_id if target in {"damaged", "refurbish", "restock"} else exchange["replacement_order_id"]})

    @staticmethod
    def _create_exchange_replacement(
        db: sqlite3.Connection, actor: str, exchange_id: int
    ) -> int:
        source = db.execute(
            """SELECT o.* FROM App_Order_Exchanges e
               JOIN Orders o ON o.order_id=e.order_id WHERE e.exchange_id=?""",
            (exchange_id,),
        ).fetchone()
        if not source:
            raise ApiError(404, "exchange_not_found", f"Exchange {exchange_id} was not found.")
        cursor = db.execute(
            """INSERT INTO Orders(order_number,created_at,customer_id,sales_channel,order_status,
                   payment_status,fulfilment_status,currency,subtotal,discount_amount,shipping_amount,
                   tax_amount,grand_total,shipping_city,shipping_state,shipping_address,shipping_postal_code)
               VALUES(?,?,?,'exchange','new','paid','unfulfilled','INR',0,0,0,0,0,?,?,?,?)""",
            (f"exchange-{exchange_id}-{secrets.token_hex(4)}",
             datetime.now().isoformat(timespec="seconds"), source["customer_id"],
             source["shipping_city"], source["shipping_state"], source["shipping_address"],
             source["shipping_postal_code"]),
        )
        order_id = cursor.lastrowid
        db.execute("UPDATE Orders SET order_number=? WHERE order_id=?", (str(order_id), order_id))
        items = db.execute(
            """SELECT i.* ,ei.quantity AS exchange_quantity
               FROM App_Order_Exchange_Items ei JOIN Order_Items i
                 ON i.order_item_id=ei.order_item_id WHERE ei.exchange_id=?""",
            (exchange_id,),
        ).fetchall()
        for item in items:
            db.execute(
                """INSERT INTO Order_Items(order_id,product_id,variant_id,sku_snapshot,
                       product_name_snapshot,size_snapshot,colour_snapshot,quantity,unit_mrp,
                       unit_selling_price,line_discount,tax_amount,unit_cost_snapshot,line_total)
                   VALUES(?,?,?,?,?,?,?,?,0,0,0,0,0,0)""",
                (order_id, item["product_id"], item["variant_id"], item["sku_snapshot"],
                 item["product_name_snapshot"], item["size_snapshot"], item["colour_snapshot"],
                 item["exchange_quantity"]),
            )
        location_id = _allocate_order_stock(db, actor, order_id)
        db.execute(
            """INSERT INTO App_Order_Status_History(order_id,status,actor,note)
               VALUES(?,?,?,?)""",
            (order_id, "new", actor, f"Replacement for exchange {exchange_id}."),
        )
        db.execute(
            "UPDATE App_Order_Exchanges SET replacement_order_id=? WHERE exchange_id=?",
            (order_id, exchange_id),
        )
        audit(db, actor, "exchange.replacement_order_created", "order", order_id, {"exchangeId": exchange_id, "warehouseId": location_id})
        return order_id

    def _export_orders_csv(self, query: dict[str, list[str]]) -> None:
        raw_ids = query.get("ids", [])
        if raw_ids:
            values = raw_ids[0].split(",")
            if not all(values) or len(values) > 500:
                raise ApiError(400, "invalid_order_selection", "Select between 1 and 500 orders to export.")
            order_ids = list(dict.fromkeys(_numeric_id(value, "Order ID") for value in values))
            orders = self._admin_order_rows(order_ids=order_ids)
        else:
            orders = self._admin_order_rows()
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow([
            "Order ID", "Order status", "Payment status", "Pickup status", "Tracking number",
            "Created", "Customer", "Email", "Phone", "Shipping address", "State", "City",
            "Postal code", "Warehouse", "Shippable", "Shippability reasons", "Items",
            "Subtotal INR", "Shipping INR", "Total INR",
        ])

        def describe_item(item: dict) -> str:
            options = " · ".join(value for value in (item["size"], item["colour"]) if value)
            variation = f" · {options}" if options else ""
            return (
                f'{item["name"]} [{item["sku"]}]{variation} × {item["quantity"]}'
                f' @ {item["unitPrice"]} = {item["lineTotal"]}'
            )

        for order in orders:
            items = " | ".join(describe_item(item) for item in order["items"])
            values = [
                order["id"], order["displayStatus"], order["payment_status"], order["shipment_status"],
                order["tracking_number"], order["created_at"], order["name"], order["email"],
                order["phone"], order["shipping_address"], order["shipping_state"], order["shipping_city"],
                order["shipping_postal_code"], order["warehouse"], order["canShip"],
                " | ".join(order["shipabilityReasons"]), items, order["subtotal"], order["shipping"], order["total"],
            ]
            writer.writerow([
                f"'{value}" if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
                for value in values
            ])
        body = ("\ufeff" + output.getvalue()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", 'attachment; filename="orders.csv"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _transition_order_status(
        db: sqlite3.Connection,
        actor: str,
        order_id: int,
        target: str,
        note: str = "",
        provider_transition: bool = False,
    ) -> None:
        target = target.strip().lower()
        transitions = {
            "new": {"processing", "rejected"},
            "processing": {"ready_for_pickup"},
            "ready_for_pickup": {"pickup_scheduled"},
            "pickup_scheduled": {"picked_up"},
            "picked_up": {"shipping_in_transit"},
            "shipping_in_transit": {"reached_destination"},
            "reached_destination": {"out_for_delivery"},
            "out_for_delivery": {"delivered", "delivery_rescheduled", "delivery_failed"},
            "delivery_rescheduled": {"out_for_delivery", "delivery_failed"},
            "delivery_failed": {"delivery_rescheduled", "returning_to_origin"},
            "returning_to_origin": {"return_in_transit"},
            "return_in_transit": {"reached_origin_hub"},
            "reached_origin_hub": {"returned"},
            "returned": {"inspect"},
            "inspect": {"damaged", "refurbish", "restock"},
            "damaged": {"refurbish", "restock"},
            "refurbish": {"restock"},
        }
        all_statuses = set(transitions) | {status for values in transitions.values() for status in values}
        if target not in all_statuses:
            raise ApiError(400, "invalid_order_status", "The requested order status is not supported.")
        order = db.execute(
            "SELECT order_status,payment_status,fulfillment_location_id,shipping_address,shipping_city,shipping_state,shipping_postal_code FROM Orders WHERE order_id=?",
            (order_id,),
        ).fetchone()
        if not order:
            raise ApiError(404, "order_not_found", f"Order {order_id} was not found.")
        if order["payment_status"].lower() != "paid":
            raise ApiError(409, "order_not_paid", f"Order {order_id} is unpaid and cannot enter fulfillment.")
        current = order["order_status"].lower()
        if current == target:
            return
        if target not in transitions.get(current, set()):
            raise ApiError(
                409,
                "invalid_order_transition",
                f"Order {order_id} cannot move from {current.replace('_', ' ')} to {target.replace('_', ' ')}.",
            )
        if current == "ready_for_pickup" and target == "pickup_scheduled" and not provider_transition:
            raise ApiError(409, "shipment_booking_required", "Book the carrier pickup to schedule shipment.")
        if target == "ready_for_pickup":
            location_id = _allocate_order_stock(db, actor, order_id)
            if not location_id:
                raise ApiError(409, "order_not_shippable", "No single active warehouse has enough available stock for every item.")
            if not all(order[key] for key in ("shipping_address", "shipping_state", "shipping_city", "shipping_postal_code")):
                raise ApiError(409, "order_address_incomplete", "Complete the shipping address before preparing pickup.")
        if current not in {"new", "processing"} and not provider_transition:
            shipment = db.execute(
                "SELECT 1 FROM Shipments WHERE order_id=? AND COALESCE(tracking_number,'')<>'' LIMIT 1",
                (order_id,),
            ).fetchone()
            if not shipment:
                raise ApiError(409, "shipment_not_booked", "A carrier shipment must be booked before advancing delivery status.")
        if target == "rejected":
            _restock_order_items(db, actor, order_id, release_allocations=True)
            if not note.strip():
                note = "Fulfillment rejected; any captured payment requires separate manual refund processing."
        elif target == "restock":
            _restock_order_items(db, actor, order_id)
        db.execute("UPDATE Orders SET order_status=? WHERE order_id=?", (target, order_id))
        audit(db, actor, "order.status_changed", "order", order_id, {"status": target})
        db.execute(
            """INSERT INTO App_Order_Status_History(order_id,status,actor,note)
               VALUES(?,?,?,?)""",
            (order_id, target, actor, note.strip()[:500]),
        )

    def _update_order_status(self, actor: str, order_id: str) -> None:
        order_id = _numeric_id(order_id, "Order ID")
        payload = self._body()
        target = str(payload.get("status", "")).strip()
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._transition_order_status(db, actor, order_id, target, str(payload.get("note", "")))
        self._send(200, {"id": order_id, "status": target})

    def _update_orders_status(self, actor: str) -> None:
        payload = self._body()
        order_ids = payload.get("orderIds")
        if not isinstance(order_ids, list) or not order_ids or len(order_ids) > 500:
            raise ApiError(400, "invalid_order_selection", "Select between 1 and 500 orders to update.")
        if any(isinstance(value, bool) for value in order_ids):
            raise ApiError(400, "invalid_order_selection", "Order IDs must be positive numeric IDs.")
        normalized_ids = list(dict.fromkeys(
            _numeric_id(value, "Order ID") for value in order_ids
        ))
        target = str(payload.get("status", "")).strip()
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for order_id in normalized_ids:
                self._transition_order_status(db, actor, order_id, target)
        self._send(200, {"updatedCount": len(normalized_ids), "status": target})

    def _prepare_checkout(self, payload: dict) -> dict:
        email = str(payload.get("email", "")).strip().lower()
        name = str(payload.get("name", "")).strip()
        phone = str(payload.get("phone", "")).strip()
        address = str(payload.get("address", "")).strip()
        state = str(payload.get("state", "")).strip()
        city = str(payload.get("city", "")).strip()
        postal = str(payload.get("postalCode", "")).strip()
        items = payload.get("items")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or not name or not phone or not address or not state or not city or not postal:
            raise ApiError(400, "invalid_order", "Valid customer and shipping details are required.")
        if not isinstance(items, list) or not items or len(items) > 50:
            raise ApiError(400, "invalid_items", "An order must contain between 1 and 50 line items.")
        normalized: dict[tuple[int, str], int] = {}
        for item in items:
            if not isinstance(item, dict):
                raise ApiError(400, "invalid_items", "Each order item must contain a product ID and quantity.")
            product_id = _numeric_id(item.get("id", ""), "Product ID")
            sku = str(item.get("sku", "")).strip().upper()
            if sku and not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,63}", sku):
                raise ApiError(400, "invalid_sku", "A cart SKU is invalid.")
            try:
                quantity = int(item.get("quantity"))
            except (TypeError, ValueError):
                raise ApiError(400, "invalid_quantity", "Item quantities must be whole numbers from 1 to 10.")
            if not 1 <= quantity <= 10:
                raise ApiError(400, "invalid_quantity", "Item quantities must be whole numbers from 1 to 10.")
            key = (product_id, sku)
            normalized[key] = normalized.get(key, 0) + quantity
        if any(quantity > 10 for quantity in normalized.values()):
            raise ApiError(400, "invalid_quantity", "A product quantity may not exceed 10 per order.")

        with connect() as db:
            by_item = {}
            resolved: dict[tuple[int, str], int] = {}
            for (product_id, sku), quantity in normalized.items():
                if not sku:
                    first_variant = db.execute(
                        """SELECT sku FROM Product_Variants WHERE product_id=?
                           AND variant_status='Active' ORDER BY variant_id LIMIT 1""",
                        (product_id,),
                    ).fetchone()
                    sku = first_variant["sku"] if first_variant else ""
                key = (product_id, sku)
                resolved[key] = resolved.get(key, 0) + quantity
            if any(quantity > 10 for quantity in resolved.values()):
                raise ApiError(400, "invalid_quantity", "A product quantity may not exceed 10 per order.")
            normalized = resolved
            for (product_id, sku), quantity in normalized.items():
                row = db.execute(
                    """SELECT p.product_id AS id,p.product_name AS name,v.variant_id,v.sku,
                              CAST(ROUND(v.selling_price*100) AS INTEGER) AS price_paise,
                              COALESCE(SUM(b.on_hand_qty-b.reserved_qty),0) AS stock,
                              v.size_name,v.colour_name,
                              CAST(ROUND(v.mrp*100) AS INTEGER) AS mrp_paise,
                              CAST(ROUND(COALESCE(v.cost_price,0)*100) AS INTEGER) AS cost_paise
                       FROM Products p JOIN Product_Variants v ON v.product_id=p.product_id
                       LEFT JOIN Inventory_Balances b ON b.variant_id=v.variant_id
                       WHERE p.product_id=? AND v.sku=? AND p.product_status='Active'
                             AND v.variant_status='Active'
                       GROUP BY v.variant_id""",
                    (product_id, sku),
                ).fetchone()
                if not row:
                    raise ApiError(400, "product_unavailable", "One or more products or SKUs are no longer available.")
                if row["stock"] < quantity:
                    raise ApiError(409, "insufficient_stock", "One or more products do not have enough stock.")
                by_item[(product_id, sku)] = row
            subtotal = sum(by_item[key]["price_paise"] * quantity for key, quantity in normalized.items())
            shipping = 0 if subtotal == 0 or subtotal >= FREE_SHIPPING_PAISE else SHIPPING_FEE_PAISE
            item_snapshots = [
                {
                    "productId": product_id,
                    "variantId": product["variant_id"],
                    "sku": sku,
                    "name": product["name"],
                    "size": product["size_name"],
                    "colour": product["colour_name"],
                    "mrpPaise": product["mrp_paise"],
                    "pricePaise": product["price_paise"],
                    "costPaise": product["cost_paise"],
                    "quantity": quantity,
                }
                for (product_id, sku), quantity in normalized.items()
                for product in (by_item[(product_id, sku)],)
            ]
        return {
            "name": name[:160],
            "email": email,
            "phone": phone[:40],
            "address": address[:500],
            "state": state[:120],
            "city": city[:120],
            "postalCode": postal[:30],
            "items": item_snapshots,
            "subtotalPaise": subtotal,
            "shippingPaise": shipping,
            "totalPaise": subtotal + shipping,
        }

    def _create_order(self) -> None:
        raise ApiError(410, "payment_required", "Orders are created only after payment succeeds. Start checkout through Razorpay.")

    def _provider_request(self, url: str, payload: dict | None, authorization: str, method: str = "POST") -> dict:
        hostname = (urlparse(url).hostname or "").lower()
        provider = "Razorpay" if hostname == "api.razorpay.com" else "Delhivery"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            headers={"Authorization": authorization, "Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                result = json.loads(response.read(1_000_000))
            if not isinstance(result, dict):
                raise ApiError(502, "provider_invalid_response", "Payment/shipping provider returned an invalid response.")
            return result
        except urllib.error.HTTPError as error:
            logger.error("%s request rejected with HTTP %s", provider, error.code)
            guidance = ""
            if provider == "Razorpay" and error.code in (401, 403):
                guidance = " Check that the key ID and secret belong to the same Razorpay mode (test or live)."
            elif provider == "Delhivery" and error.code in (401, 403):
                guidance = " Check the Delhivery API token and account permissions."
            raise ApiError(
                502,
                "provider_request_failed",
                f"{provider} rejected the request (HTTP {error.code}).{guidance}",
            ) from error
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            logger.error("Provider request failed: %s", type(error).__name__)
            raise ApiError(502, "provider_unavailable", "Payment/shipping provider could not be reached.") from error

    def _create_razorpay_order(self, actor: str) -> None:
        payload = self._body()
        key_id = os.environ.get("RAZORPAY_KEY_ID", "")
        key_secret = os.environ.get("RAZORPAY_KEY_SECRET", "")
        if not key_id or not key_secret:
            raise ApiError(503, "razorpay_not_configured", "Configure Razorpay credentials in Admin → Modules first.")
        with connect() as db:
            module = db.execute(
                "SELECT installed FROM App_Modules WHERE module_key='razorpay'"
            ).fetchone()
            if not module or not module["installed"]:
                raise ApiError(409, "razorpay_module_disabled", "Enable the Razorpay module in Admin → Modules before accepting payments.")
        checkout = self._prepare_checkout(payload)
        with connect() as db:
            cursor = db.execute(
                """INSERT INTO Checkout_Sessions(
                       created_at,customer_name,customer_email,customer_phone,shipping_address,
                       shipping_state,shipping_city,shipping_postal_code,items_json,subtotal,shipping_amount,
                       grand_total,status)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'creating')""",
                (datetime.now().isoformat(timespec="seconds"), checkout["name"], checkout["email"],
                 checkout["phone"], checkout["address"], checkout["state"], checkout["city"], checkout["postalCode"],
                 json.dumps(checkout["items"]), _legacy_money(checkout["subtotalPaise"]),
                 _legacy_money(checkout["shippingPaise"]), _legacy_money(checkout["totalPaise"])),
            )
            checkout_id = cursor.lastrowid
        try:
            result = self._provider_request(
                "https://api.razorpay.com/v1/orders",
                {"amount": checkout["totalPaise"], "currency": "INR", "receipt": f"checkout-{checkout_id}"},
                "Basic " + base64.b64encode(f"{key_id}:{key_secret}".encode()).decode(),
            )
            provider_order_id = result.get("id")
            if not isinstance(provider_order_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", provider_order_id):
                raise ApiError(502, "provider_invalid_response", "Razorpay returned an invalid order ID.")
            if result.get("amount") != checkout["totalPaise"] or result.get("currency") != "INR":
                raise ApiError(502, "provider_amount_mismatch", "Razorpay returned an amount that does not match the order.")
        except ApiError:
            with connect() as db:
                db.execute("UPDATE Checkout_Sessions SET status='failed' WHERE checkout_id=?", (checkout_id,))
            raise
        with connect() as db:
            db.execute(
                "UPDATE Checkout_Sessions SET status='created',provider_order_id=? WHERE checkout_id=?",
                (provider_order_id, checkout_id),
            )
            audit(db, actor, "checkout.payment_created", "checkout", checkout_id, {"provider": "razorpay"})
        self._send(201, {
            "checkoutId": checkout_id,
            "provider": "razorpay",
            "providerOrderId": provider_order_id,
            "keyId": key_id,
            "amount": checkout["totalPaise"],
            "currency": "INR",
        })

    @staticmethod
    def _razorpay_payment_matches(
        provider_payment: dict,
        payment_id: str,
        provider_order_id: str,
        amount_paise: int,
    ) -> bool:
        return (
            provider_payment.get("id") == payment_id
            and provider_payment.get("order_id") == provider_order_id
            and provider_payment.get("amount") == amount_paise
            and provider_payment.get("currency") == "INR"
        )

    def _verify_razorpay_payment(self, actor: str) -> None:
        payload = self._body()
        checkout_id = _numeric_id(payload.get("checkoutId", ""), "Checkout ID")
        payment_id = str(payload.get("paymentId", ""))
        signature = str(payload.get("signature", ""))
        provider_order_id = str(payload.get("providerOrderId", ""))
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", payment_id):
            raise ApiError(400, "invalid_payment_id", "Razorpay returned an invalid payment ID.")
        secret = os.environ.get("RAZORPAY_KEY_SECRET", "")
        key_id = os.environ.get("RAZORPAY_KEY_ID", "")
        if not secret or not key_id:
            raise ApiError(503, "razorpay_not_configured", "Configure Razorpay credentials in Admin → Modules first.")
        with connect() as db:
            checkout = db.execute(
                "SELECT * FROM Checkout_Sessions WHERE checkout_id=?", (checkout_id,)
            ).fetchone()
            if not checkout or checkout["status"] not in {"created", "paid"}:
                raise ApiError(404, "checkout_not_found", "No active Razorpay checkout exists.")
            stored_provider_order_id = checkout["provider_order_id"]
            if (
                not provider_order_id
                or not stored_provider_order_id
                or not hmac.compare_digest(stored_provider_order_id, provider_order_id)
            ):
                raise ApiError(400, "invalid_payment_order", "Razorpay payment does not match the active checkout.")
            expected = hmac.new(secret.encode(), f"{stored_provider_order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, signature):
                audit(db, actor, "payment.signature_rejected", "checkout", checkout_id, {})
                db.commit()
                raise ApiError(400, "invalid_payment_signature", "Razorpay payment signature could not be verified.")
            if checkout["status"] == "paid":
                if checkout["provider_payment_id"] != payment_id:
                    raise ApiError(409, "checkout_already_paid", "This checkout has already been paid with a different payment.")
                self._send(200, {"orderId": checkout["order_id"], "paymentStatus": "paid"})
                return
            amount_paise = int(round(float(checkout["grand_total"]) * 100))

        authorization = "Basic " + base64.b64encode(f"{key_id}:{secret}".encode()).decode()
        payment_url = f"https://api.razorpay.com/v1/payments/{quote(payment_id, safe='')}"
        provider_payment = self._provider_request(payment_url, None, authorization, method="GET")
        if not self._razorpay_payment_matches(
            provider_payment, payment_id, stored_provider_order_id, amount_paise
        ):
            raise ApiError(409, "payment_details_mismatch", "Razorpay payment details do not match this checkout.")
        if provider_payment.get("status") == "authorized":
            provider_payment = self._provider_request(
                f"{payment_url}/capture",
                {"amount": amount_paise},
                authorization,
            )
            if not self._razorpay_payment_matches(
                provider_payment, payment_id, stored_provider_order_id, amount_paise
            ):
                raise ApiError(409, "payment_details_mismatch", "Razorpay payment details do not match this checkout.")
        if provider_payment.get("status") != "captured":
            raise ApiError(409, "payment_not_captured", "Razorpay has not captured this payment yet.")

        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            checkout = db.execute(
                "SELECT * FROM Checkout_Sessions WHERE checkout_id=?", (checkout_id,)
            ).fetchone()
            if not checkout or checkout["provider_order_id"] != provider_order_id:
                raise ApiError(409, "payment_attempt_changed", "The active payment attempt changed; please retry checkout.")
            if checkout["status"] == "paid":
                if checkout["provider_payment_id"] != payment_id:
                    raise ApiError(409, "checkout_already_paid", "This checkout has already been paid with a different payment.")
                self._send(200, {"orderId": checkout["order_id"], "paymentStatus": "paid"})
                return
            if checkout["status"] != "created":
                raise ApiError(409, "payment_attempt_changed", "The checkout is no longer active; please retry checkout.")
            items = json.loads(checkout["items_json"])
            first, _, last = checkout["customer_name"].partition(" ")
            customer = db.execute(
                "SELECT customer_id FROM Customers WHERE email=? COLLATE NOCASE",
                (checkout["customer_email"],),
            ).fetchone()
            if customer:
                customer_id = customer["customer_id"]
                db.execute(
                    """UPDATE Customers SET first_name=?,last_name=?,phone=?,city=?,postal_code=?
                       WHERE customer_id=?""",
                    (first, last, checkout["customer_phone"], checkout["shipping_city"],
                     checkout["shipping_postal_code"], customer_id),
                )
            else:
                result = db.execute(
                    """INSERT INTO Customers(created_at,first_name,last_name,email,phone,city,postal_code,
                       marketing_consent_email,marketing_consent_sms,customer_status)
                       VALUES(?,?,?,?,?,?,?,0,0,'active')""",
                    (datetime.now().isoformat(timespec="seconds"), first, last,
                     checkout["customer_email"], checkout["customer_phone"], checkout["shipping_city"],
                     checkout["shipping_postal_code"]),
                )
                customer_id = result.lastrowid
            db.execute(
                """INSERT INTO Orders(order_number,created_at,customer_id,sales_channel,order_status,
                       payment_status,fulfilment_status,currency,subtotal,discount_amount,shipping_amount,
                       tax_amount,grand_total,shipping_city,shipping_state,shipping_address,shipping_postal_code)
                   VALUES(?,?,?,'online','new','paid','unfulfilled','INR',?,0,?,0,?,?,?,?,?)""",
                (f"pending-{secrets.token_hex(8)}", datetime.now().isoformat(timespec="seconds"),
                 customer_id, checkout["subtotal"], checkout["shipping_amount"], checkout["grand_total"],
                 checkout["shipping_city"], checkout["shipping_state"], checkout["shipping_address"],
                 checkout["shipping_postal_code"]),
            )
            order_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute("UPDATE Orders SET order_number=? WHERE order_id=?", (str(order_id), order_id))
            for item in items:
                db.execute(
                    """INSERT INTO Order_Items(order_id,product_id,variant_id,sku_snapshot,
                           product_name_snapshot,size_snapshot,colour_snapshot,quantity,unit_mrp,
                           unit_selling_price,line_discount,tax_amount,unit_cost_snapshot,line_total)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (order_id, item["productId"], item["variantId"], item["sku"], item["name"],
                     item["size"], item["colour"], item["quantity"], _legacy_money(item["mrpPaise"]),
                     _legacy_money(item["pricePaise"]), 0, 0, _legacy_money(item["costPaise"]),
                     _legacy_money(item["pricePaise"] * item["quantity"])),
                )
            _allocate_order_stock(db, actor, order_id)
            db.execute(
                """INSERT INTO Payments(order_id,provider,provider_payment_id,payment_method,
                       transaction_type,status,amount,currency,created_at,settled_at,provider_order_id)
                   VALUES(?,'razorpay',?,'razorpay','capture','paid',?,'INR',CURRENT_TIMESTAMP,
                          CURRENT_TIMESTAMP,?)""",
                (order_id, payment_id, _legacy_money(amount_paise), provider_order_id),
            )
            db.execute(
                """UPDATE Checkout_Sessions SET status='paid',provider_payment_id=?,order_id=?
                   WHERE checkout_id=?""",
                (payment_id, order_id, checkout_id),
            )
            audit(db, actor, "order.created", "order", order_id, {"itemCount": len(items)})
            audit(db, actor, "payment.verified", "order", order_id, {"provider": "razorpay"})
            db.execute(
                """INSERT INTO App_Order_Status_History(order_id,status,actor,note)
                   VALUES(?,?,?,?)""",
                (order_id, "new", actor, "Payment verified; order created."),
            )
        self._send(200, {"orderId": order_id, "paymentStatus": "paid"})

    def _create_delhivery_shipment(self, actor: str) -> None:
        payload = self._body()
        token = os.environ.get("DELHIVERY_API_TOKEN", "")
        if not token:
            raise ApiError(503, "delhivery_not_configured", "Configure Delhivery credentials in Admin → Modules first.")
        order_id = _numeric_id(payload.get("orderId", ""), "Order ID")
        with connect() as db:
            order = db.execute(
                """SELECT o.*,c.first_name,c.last_name,c.phone,c.email,
                          CAST(ROUND(o.grand_total*100) AS INTEGER) AS total_paise
                   FROM Orders o LEFT JOIN Customers c ON c.customer_id=o.customer_id
                   WHERE o.order_id=?""",
                (order_id,),
            ).fetchone()
            if not order or order["payment_status"] != "paid":
                raise ApiError(409, "order_not_shippable", "Only paid orders can be handed to Delhivery.")
            if order["order_status"].lower() != "ready_for_pickup":
                raise ApiError(409, "order_not_prepared", "Move the shippable paid order to Ready for pickup before booking pickup.")
            if not all(order[key] for key in ("shipping_address", "shipping_state", "shipping_city", "shipping_postal_code")):
                raise ApiError(409, "order_address_incomplete", "Complete the shipping address before booking pickup.")
            location_id = order["fulfillment_location_id"]
            allocated_count = db.execute(
                """SELECT COUNT(*) FROM Order_Items i
                   JOIN App_Order_Item_Allocations a ON a.order_item_id=i.order_item_id
                   WHERE i.order_id=? AND a.location_id=?""",
                (order_id, location_id),
            ).fetchone()[0] if location_id else 0
            item_count = db.execute(
                "SELECT COUNT(*) FROM Order_Items WHERE order_id=?",
                (order_id,),
            ).fetchone()[0]
            if not location_id or allocated_count != item_count:
                raise ApiError(409, "order_not_shippable", "Allocate all order items to an active warehouse before booking pickup.")
            if db.execute("SELECT shipment_id FROM Shipments WHERE order_id=? AND carrier='delhivery'", (order_id,)).fetchone():
                raise ApiError(409, "shipment_exists", "A Delhivery shipment already exists for this order.")
        endpoint = os.environ.get("DELHIVERY_API_URL", "https://track.delhivery.com/api/cmu/create.json")
        result = self._provider_request(endpoint, {
            "format": "json",
            "data": {
                "shipments": [{
                    "name": f'{order["first_name"] or ""} {order["last_name"] or ""}'.strip(),
                    "add": order["shipping_address"], "state": order["shipping_state"], "city": order["shipping_city"],
                    "pin": order["shipping_postal_code"], "phone": order["phone"], "order": str(order_id),
                    "payment_mode": "Pre-paid", "total_amount": inr(order["total_paise"]),
                }],
                "pickup_location": {"name": os.environ.get("DELHIVERY_PICKUP_NAME", "Main warehouse")},
            },
        }, "Token " + token)
        tracking = str(result.get("waybill", ""))
        if not tracking:
            raise ApiError(502, "provider_invalid_response", "Delhivery did not return a tracking number.")
        with connect() as db:
            db.execute(
                """INSERT INTO Shipments(order_id,location_id,carrier,tracking_number,shipment_status)
                   VALUES(?,?,'delhivery',?,'created')""",
                (order_id, location_id, tracking),
            )
            db.execute("UPDATE Orders SET fulfilment_status='created' WHERE order_id=?", (order_id,))
            self._transition_order_status(
                db, actor, order_id, "pickup_scheduled",
                "Carrier pickup booked through Delhivery.", provider_transition=True,
            )
            audit(db, actor, "shipment.created", "order", order_id, {"provider": "delhivery"})
        self._send(201, {"orderId": order_id, "provider": "delhivery", "trackingNumber": tracking})

    def _handle(self) -> None:
        try:
            self._dispatch()
        except ApiError as error:
            self._send(error.status, {"error": {"code": error.code, "message": error.message}})
        except sqlite3.Error:
            logger.exception("Database request failed")
            self._send(500, {"error": {"code": "database_error", "message": "The request could not be completed due to a database error."}})
        except Exception:
            logger.exception("Unhandled API request failure")
            self._send(500, {"error": {"code": "internal_error", "message": "The request could not be completed."}})

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path.startswith("/api/") or path in {"/healthz", "/openapi.json"}:
            self._handle()
        else:
            super().do_GET()

    def do_POST(self) -> None:
        self._handle()

    def do_PATCH(self) -> None:
        self._handle()

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()


def main() -> None:
    initialize_database()
    host = os.environ.get("DASATA_API_HOST", "0.0.0.0")
    port = int(os.environ.get("DASATA_API_PORT", "8000"))
    if host not in {"127.0.0.1", "localhost"} and not ADMIN_TOKEN:
        raise SystemExit("Set DASATA_ADMIN_TOKEN before binding the API to a non-localhost address.")
    server = ThreadingHTTPServer((host, port), Handler)
    logger.info("DASATA storefront and API listening at http://%s:%s; database=%s", host, port, DB_PATH)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down DASATA API")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
