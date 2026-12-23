import base64
from email.message import Message
import hashlib
import hmac
import http.client
import json
import os
import sqlite3
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from api import server


class CommerceApiTests(unittest.TestCase):
    def test_fulfillment_location_must_cover_every_order_item(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.executescript(
            """CREATE TABLE Locations(location_id INTEGER PRIMARY KEY,is_active INTEGER);
               CREATE TABLE Order_Items(order_item_id INTEGER PRIMARY KEY,order_id INTEGER,
                                        variant_id INTEGER,quantity INTEGER);
               CREATE TABLE Inventory_Balances(location_id INTEGER,variant_id INTEGER,
                                                on_hand_qty INTEGER,reserved_qty INTEGER);"""
        )
        db.executemany("INSERT INTO Locations VALUES(?,1)", [(1,), (2,)])
        db.executemany(
            "INSERT INTO Order_Items VALUES(?,?,?,?)",
            [(1, 25, 100, 2), (2, 25, 200, 1)],
        )
        db.executemany(
            "INSERT INTO Inventory_Balances VALUES(?,?,?,?)",
            [(1, 100, 5, 0), (2, 200, 3, 0)],
        )
        self.assertIsNone(server._find_fulfillment_location(db, 25))
        db.execute("INSERT INTO Inventory_Balances VALUES(1,200,1,0)")
        self.assertEqual(server._find_fulfillment_location(db, 25), 1)
        db.close()

    def test_dotenv_loads_values_without_overriding_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            dotenv = Path(directory) / ".env"
            key = "DASATA_TEST_DOTENV_VALUE"
            previous = os.environ.get(key)
            try:
                os.environ[key] = "environment-value"
                dotenv.write_text(f'{key}=file-value\nDASATA_TEST_QUOTED="quoted value"\n', encoding="utf-8")
                server.load_dotenv(dotenv)
                self.assertEqual(os.environ[key], "environment-value")
                self.assertEqual(os.environ["DASATA_TEST_QUOTED"], "quoted value")
            finally:
                os.environ.pop("DASATA_TEST_QUOTED", None)
                if previous is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = previous

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        server.DB_PATH = Path(cls.temp_dir.name) / "commerce.sqlite3"
        shutil.copy2(server.ROOT / "data" / "fashion_ecommerce.sqlite3", server.DB_PATH)
        server.ADMIN_TOKEN = "local-test-admin-token"
        server.initialize_database()
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.httpd.server_address[1]
        cls.previous_razorpay_id = os.environ.pop("RAZORPAY_KEY_ID", None)
        cls.previous_razorpay_secret = os.environ.pop("RAZORPAY_KEY_SECRET", None)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=2)
        cls.temp_dir.cleanup()
        if cls.previous_razorpay_id is not None:
            os.environ["RAZORPAY_KEY_ID"] = cls.previous_razorpay_id
        if cls.previous_razorpay_secret is not None:
            os.environ["RAZORPAY_KEY_SECRET"] = cls.previous_razorpay_secret

    def request(self, method, path, body=None, admin=False):
        connection = http.client.HTTPConnection("127.0.0.1", self.port)
        headers = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if admin:
            headers["Authorization"] = f"Bearer {server.ADMIN_TOKEN}"
        connection.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
        return response.status, payload

    def request_raw(self, method, path, admin=False):
        connection = http.client.HTTPConnection("127.0.0.1", self.port)
        headers = {"Authorization": f"Bearer {server.ADMIN_TOKEN}"} if admin else {}
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        payload = response.read()
        status = response.status
        connection.close()
        return status, response.getheaders(), payload

    def checkout_payload(self, items=None):
        shirt_id = self.product_id("linen-shirt")
        return {
            "name": "Test Customer",
            "email": "test@example.in",
            "phone": "9876543210",
            "address": "1 Test Street",
            "state": "Karnataka",
            "city": "Bengaluru",
            "postalCode": "560001",
            "items": items or [{"id": shirt_id, "quantity": 2}],
        }

    def product_id(self, slug):
        status, products = self.request("GET", "/api/v1/admin/products", admin=True)
        self.assertEqual(status, 200)
        return next(product["id"] for product in products if product["slug"] == slug)

    def location_id(self, name="Main warehouse"):
        status, locations = self.request("GET", "/api/v1/admin/warehouses", admin=True)
        self.assertEqual(status, 200)
        return next(location["id"] for location in locations if location["name"] == name)

    def genre_id(self, slug):
        status, taxonomy = self.request("GET", "/api/v1/admin/catalog/taxonomy", admin=True)
        self.assertEqual(status, 200)
        return next(genre["id"] for genre in taxonomy["genres"] if genre["slug"] == slug)

    def module_id(self, key):
        status, modules = self.request("GET", "/api/v1/admin/modules", admin=True)
        self.assertEqual(status, 200)
        return next(module["id"] for module in modules if module["key"] == key)

    def test_catalog_is_public_and_uses_inr(self):
        status, products = self.request("GET", "/api/v1/products")
        self.assertEqual(status, 200)
        shirt = next(product for product in products if product["slug"] == "linen-shirt")
        self.assertEqual(shirt["price"], 799)
        self.assertIsInstance(shirt["id"], int)
        self.assertIsInstance(shirt["categoryId"], int)
        self.assertIsInstance(shirt["genreId"], int)
        self.assertGreater(shirt["stock"], 0)

    def test_admin_api_requires_bearer_token(self):
        status, error = self.request("GET", "/api/v1/admin/products")
        self.assertEqual(status, 401)
        self.assertEqual(error["error"]["code"], "unauthorized")
        status, products = self.request("GET", "/api/v1/admin/products", admin=True)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(products), 8)

    def test_demo_products_are_assigned_to_visible_women_categories(self):
        status, products = self.request("GET", "/api/v1/admin/products", admin=True)
        self.assertEqual(status, 200)
        assigned = {product["slug"]: (product["genre"], product["catalogCategory"]) for product in products}
        self.assertEqual(assigned["tailored-blazer"], ("Women", "Clothing"))
        self.assertEqual(assigned["linen-shirt"], ("Women", "Shirt"))
        self.assertEqual(assigned["straight-trouser"], ("Women", "Pants"))
        self.assertEqual(assigned["everyday-knit"], ("Women", "Tops"))
        women_id = self.genre_id("women")
        status, taxonomy = self.request("GET", "/api/v1/admin/catalog/taxonomy", admin=True)
        self.assertEqual(status, 200)
        women_categories = {
            category["name"]
            for category in taxonomy["categories"]
            if category["genreId"] == women_id
        }
        self.assertTrue({"Clothing", "Shirt", "Pants", "Tops", "Dresses", "Accessories"} <= women_categories)

    def test_inventory_adjustment_is_audited_and_prevents_negative_stock(self):
        product_id = self.product_id("linen-shirt")
        warehouse_id = self.location_id()
        body = {"productId": product_id, "warehouseId": warehouse_id, "quantityDelta": -100, "reason": "damaged"}
        status, error = self.request("POST", "/api/v1/admin/inventory/adjust", body, admin=True)
        self.assertEqual(status, 409)
        self.assertEqual(error["error"]["code"], "insufficient_stock")
        status, result = self.request(
            "POST",
            "/api/v1/admin/inventory/adjust",
            {"productId": product_id, "warehouseId": warehouse_id, "quantityDelta": 3, "reason": "restock"},
            admin=True,
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["quantity"], 27)

    def test_product_and_second_warehouse_creation(self):
        status, product = self.request(
            "POST",
            "/api/v1/admin/products",
            {
                "slug": "test-scarf",
                "name": "Test Scarf",
                "genreId": self.genre_id("men"),
                "category": "Shirt",
                "description": "A test product.",
                "additionalInformation": "Wash cold.",
                "images": ["https://example.test/scarf.jpg"],
                "variants": [{
                    "sku": "SCARF-RED-S",
                    "size": "S",
                    "color": "Red",
                    "cost": "20.00",
                    "mrp": "42.50",
                    "price": "35.00",
                    "stockByWarehouse": {str(self.location_id()): 6},
                }],
            },
            admin=True,
        )
        self.assertEqual(status, 201)
        self.assertIsInstance(product["id"], int)
        self.assertEqual(product["skus"], ["SCARF-RED-S"])
        status, warehouse = self.request(
            "POST",
            "/api/v1/admin/warehouses",
            {"name": "North Hub", "address": "Delhi", "locationType": "Store"},
            admin=True,
        )
        self.assertEqual(status, 201)
        self.assertEqual(warehouse["locationType"], "Store")
        status, inventory = self.request("GET", "/api/v1/admin/inventory", admin=True)
        self.assertEqual(status, 200)
        stock_row = next(row for row in inventory if row["warehouseId"] == warehouse["id"] and row["productId"] == product["id"] and row["sku"] == "SCARF-RED-S")
        self.assertEqual(stock_row["locationType"], "Store")
        self.assertEqual(stock_row["onHandQuantity"], 0)
        self.assertEqual(stock_row["reservedQuantity"], 0)
        self.assertEqual(stock_row["availableQuantity"], 0)
        self.assertEqual(stock_row["incomingQuantity"], 0)
        self.assertEqual(stock_row["reorderLevel"], 0)
        self.assertIn("lastUpdated", stock_row)
        status, locations = self.request("GET", "/api/v1/admin/warehouses", admin=True)
        self.assertEqual(status, 200)
        self.assertEqual(next(row for row in locations if row["id"] == warehouse["id"])["location_type"], "Store")
        status, catalog = self.request("GET", "/api/v1/products")
        scarf = next(row for row in catalog if row["slug"] == "test-scarf")
        self.assertEqual(scarf["genre"], "Men")
        self.assertEqual(scarf["catalogCategory"], "Shirt")
        self.assertEqual(scarf["additionalInformation"], "Wash cold.")
        self.assertEqual(scarf["images"], ["https://example.test/scarf.jpg"])
        self.assertEqual(scarf["variants"][0]["sku"], "SCARF-RED-S")
        self.assertEqual(scarf["variants"][0]["cost"], 20.0)
        self.assertEqual(scarf["variants"][0]["mrp"], 42.5)
        main_location_id = self.location_id()
        with server.connect() as db:
            db.execute(
                """UPDATE Inventory_Balances SET reserved_qty=2
                   WHERE variant_id=(SELECT variant_id FROM Product_Variants WHERE sku='SCARF-RED-S')
                     AND location_id=?""",
                (main_location_id,),
            )
        status, catalog = self.request("GET", "/api/v1/products")
        scarf = next(row for row in catalog if row["slug"] == "test-scarf")
        self.assertEqual(scarf["stock"], 4)
        self.assertEqual(scarf["variants"][0]["stock"], 4)
        status, _ = self.request(
            "PATCH",
            f"/api/v1/admin/products/{product['id']}",
            {"name": "Updated Test Scarf", "price": 36, "color": "Blue", "image": "/assets/scarf.png"},
            admin=True,
        )
        self.assertEqual(status, 200)
        status, catalog = self.request("GET", "/api/v1/products")
        updated = next(row for row in catalog if row["slug"] == "test-scarf")
        self.assertEqual(updated["name"], "Updated Test Scarf")
        self.assertEqual(updated["price"], 36)
        self.assertEqual(updated["color"], "Blue")
        self.assertEqual(updated["image"], "/assets/scarf.png")

    def test_checkout_uses_selected_variant_sku_price_and_stock(self):
        status, created = self.request("POST", "/api/v1/admin/products", {
            "slug": "variant-tee",
            "name": "Variant Tee",
            "genreId": self.genre_id("women"),
            "category": "T-shirt",
            "images": [],
            "variants": [
                {"sku": "TEE-WHITE-S", "size": "S", "color": "White", "cost": 100, "mrp": 500, "price": 300, "stockByWarehouse": {str(self.location_id()): 3}},
                {"sku": "TEE-WHITE-M", "size": "M", "color": "White", "cost": 100, "mrp": 500, "price": 350, "stockByWarehouse": {str(self.location_id()): 2}},
            ],
        }, admin=True)
        self.assertEqual(status, 201)
        payload = self.checkout_payload([{"id": created["id"], "sku": "TEE-WHITE-M", "quantity": 1}])
        razorpay_id = self.module_id("razorpay")
        previous_credentials = {
            key: os.environ.get(key) for key in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET")
        }
        try:
            os.environ["RAZORPAY_KEY_ID"] = "rzp_test_id"
            os.environ["RAZORPAY_KEY_SECRET"] = "test-secret"
            self.request("POST", "/api/v1/admin/modules/install", {"id": razorpay_id}, admin=True)

            def provider_request(_handler, _url, body, _authorization, method="POST"):
                return {"id": "order_variant_test", "amount": body["amount"], "currency": "INR"}

            with patch.object(server.Handler, "_provider_request", autospec=True, side_effect=provider_request):
                status, checkout = self.request("POST", "/api/v1/payments/razorpay/order", payload)
            self.assertEqual(status, 201)
        finally:
            self.request("POST", "/api/v1/admin/modules/uninstall", {"id": razorpay_id}, admin=True)
            for key, value in previous_credentials.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        with server.connect() as db:
            row = db.execute(
                "SELECT items_json,subtotal FROM Checkout_Sessions WHERE checkout_id=?",
                (checkout["checkoutId"],),
            ).fetchone()
            self.assertEqual(json.loads(row["items_json"])[0]["sku"], "TEE-WHITE-M")
            self.assertEqual(row["subtotal"], 350)
            self.assertIsNone(db.execute(
                "SELECT order_id FROM Checkout_Sessions WHERE checkout_id=?",
                (checkout["checkoutId"],),
            ).fetchone()["order_id"])

    def test_genre_categories_and_local_product_picture_upload(self):
        status, genre = self.request("POST", "/api/v1/admin/catalog/genres", {"name": "School"}, admin=True)
        self.assertEqual(status, 201)
        status, category = self.request("POST", "/api/v1/admin/catalog/categories", {
            "genreId": genre["id"],
            "name": "Uniform",
        }, admin=True)
        self.assertEqual(status, 201)
        self.assertIsInstance(category["id"], int)
        status, taxonomy = self.request("GET", "/api/v1/admin/catalog/taxonomy", admin=True)
        self.assertEqual(status, 200)
        self.assertTrue(any(item["id"] == genre["id"] and item["slug"] == "school" for item in taxonomy["genres"]))
        self.assertTrue(any(item["id"] == category["id"] and item["name"] == "Uniform" for item in taxonomy["categories"]))

        previous_root = server.ROOT
        with tempfile.TemporaryDirectory() as directory:
            server.ROOT = Path(directory)
            try:
                status, media = self.request("POST", "/api/v1/admin/media", {
                    "contentType": "image/png",
                    "data": base64.b64encode(b"\x89PNG\r\n\x1a\nsmall-test-image").decode("ascii"),
                }, admin=True)
                self.assertEqual(status, 201)
                self.assertTrue((Path(directory) / media["url"].lstrip("/")).is_file())
                status, error = self.request("POST", "/api/v1/admin/media", {
                    "contentType": "image/svg+xml",
                    "data": base64.b64encode(b"<svg/>").decode("ascii"),
                }, admin=True)
                self.assertEqual(status, 400)
                self.assertEqual(error["error"]["code"], "invalid_image_type")
            finally:
                server.ROOT = previous_root

    def test_existing_product_catalog_and_stock_migrate_to_target_schema(self):
        previous_db_path = server.DB_PATH
        previous_root = server.ROOT
        with tempfile.TemporaryDirectory() as directory:
            server.ROOT = Path(directory)
            data_dir = server.ROOT / "data"
            data_dir.mkdir()
            legacy_path = data_dir / "commerce.sqlite3"
            legacy = sqlite3.connect(legacy_path)
            legacy.executescript((previous_root / "api" / "schema.sql").read_text(encoding="utf-8"))
            for column, declaration in (
                ("reserved_quantity", "INTEGER NOT NULL DEFAULT 0"),
                ("incoming_quantity", "INTEGER NOT NULL DEFAULT 0"),
                ("reorder_level", "INTEGER NOT NULL DEFAULT 0"),
                ("last_stock_count", "TEXT"),
                ("last_updated", "TEXT"),
            ):
                legacy.execute(f"ALTER TABLE variant_inventory ADD COLUMN {column} {declaration}")
            legacy.execute("INSERT INTO categories(id,name) VALUES('tops','Tops')")
            legacy.execute("INSERT INTO catalog_genres(id,name) VALUES('women','Women')")
            legacy.execute(
                "INSERT INTO catalog_categories(id,genre_id,name) VALUES('women-shirt','women','Shirt')"
            )
            legacy.execute(
                """INSERT INTO products(id,name,category_id,genre_id,catalog_category_id,description,
                       color,price_paise,cost_paise,mrp_paise)
                   VALUES('linen-shirt','Sunday Linen Shirt','tops','women','women-shirt',
                          'A lightweight shirt.','Blue',79900,25000,99900)"""
            )
            legacy.execute(
                "INSERT INTO product_images(product_id,position,url,alt_text) VALUES('linen-shirt',0,'linen-shirt.jpg','Linen shirt')"
            )
            legacy.execute("INSERT INTO warehouses(id,name) VALUES('main','Main warehouse')")
            sku = legacy.execute(
                """INSERT INTO product_variants(sku,product_id,size,colour,cost_paise,mrp_paise,price_paise)
                   VALUES('LINEN-SHIRT-M','linen-shirt','M','Blue',25000,99900,79900)
                   RETURNING sku"""
            ).fetchone()[0]
            legacy.execute(
                "INSERT INTO variant_inventory(sku,warehouse_id,quantity) VALUES(?,?,24)",
                (sku, "main"),
            )
            legacy.execute(
                "INSERT INTO customers(email,name,phone) VALUES('migration@example.test','Migration Customer','123')"
            )
            customer_id = legacy.execute("SELECT last_insert_rowid()").fetchone()[0]
            legacy.execute(
                """INSERT INTO orders(id,customer_id,status,payment_status,shipment_status,subtotal_paise,
                   shipping_paise,total_paise,shipping_address,shipping_city,shipping_postal_code)
                   VALUES('migration-order',?,'processing','paid','created',79900,0,79900,'Road','City','12345')""",
                (customer_id,),
            )
            legacy.execute(
                """INSERT INTO order_items(order_id,product_id,sku,product_name,quantity,unit_price_paise)
                   VALUES('migration-order','linen-shirt',?,'Sunday Linen Shirt',1,79900)""",
                (sku,),
            )
            legacy.execute(
                """INSERT INTO payments(order_id,provider,provider_order_id,provider_payment_id,status,amount_paise)
                   VALUES('migration-order','razorpay','provider-order','provider-payment','paid',79900)"""
            )
            legacy.execute(
                "INSERT INTO shipments(order_id,provider,tracking_number,status) VALUES('migration-order','delhivery','track-1','created')"
            )
            legacy.execute(
                """INSERT INTO support_cases(customer_id,order_id,subject,message,status)
                   VALUES(?,'migration-order','Migration help','Message','open')""",
                (customer_id,),
            )
            legacy.commit()
            legacy.close()
            server.DB_PATH = data_dir / "fashion_ecommerce.sqlite3"
            shutil.copy2(previous_root / "data" / "fashion_ecommerce.sqlite3", server.DB_PATH)
            migration_template = previous_root / "data" / (
                "fashion_ecommerce.sqlite3.pre-numeric-ids.bak"
            )
            if migration_template.is_file():
                shutil.copy2(migration_template, server.DB_PATH)
            target = sqlite3.connect(server.DB_PATH)
            for table in (
                "Inventory_Movements", "Shipments", "Support_Tickets", "Payments", "Order_Items",
                "Orders", "Customers", "Inventory_Balances", "Product_Images", "Product_Variants",
                "Products", "App_Catalog_Category_Audiences", "Categories", "Locations",
                "App_Catalog_Genres", "App_Modules", "App_Audit_Log", "App_Metadata",
            ):
                target.execute(f"DELETE FROM {table}")
            target.commit()
            target.close()
            try:
                server.initialize_database()
                with server.connect() as migrated:
                    product = migrated.execute("SELECT * FROM Products WHERE slug='linen-shirt'").fetchone()
                    variant = migrated.execute("SELECT * FROM Product_Variants WHERE product_id=?", (product["product_id"],)).fetchone()
                    stock = migrated.execute(
                        "SELECT on_hand_qty FROM Inventory_Balances WHERE variant_id=?",
                        (variant["variant_id"],),
                    ).fetchone()
                    image = migrated.execute(
                        "SELECT image_url FROM Product_Images WHERE product_id=?",
                        (product["product_id"],),
                    ).fetchone()
                    migrated_order = migrated.execute(
                        """SELECT o.grand_total,o.payment_status FROM Orders o
                           JOIN Order_Items i ON i.order_id=o.order_id WHERE i.product_id=?""",
                        (product["product_id"],),
                    ).fetchone()
                    migrated_item = migrated.execute(
                        "SELECT sku_snapshot,unit_selling_price FROM Order_Items WHERE product_id=?",
                        (product["product_id"],),
                    ).fetchone()
                    migrated_payment = migrated.execute(
                        """SELECT p.provider_order_id FROM Payments p
                           JOIN Order_Items i ON i.order_id=p.order_id WHERE i.product_id=?""",
                        (product["product_id"],),
                    ).fetchone()
                    genre_slug = migrated.execute(
                        "SELECT genre_slug FROM App_Catalog_Genres WHERE genre_id=?",
                        (product["audience"],),
                    ).fetchone()[0]
                    migrated_status = migrated.execute(
                        """SELECT o.order_status,h.status FROM Orders o
                           JOIN App_Order_Status_History h ON h.order_id=o.order_id
                           JOIN Order_Items i ON i.order_id=o.order_id WHERE i.product_id=?""",
                        (product["product_id"],),
                    ).fetchone()
                self.assertEqual(product["product_name"], "Sunday Linen Shirt")
                self.assertEqual(product["slug"], "linen-shirt")
                self.assertIsInstance(product["product_id"], int)
                self.assertIsInstance(product["category_id"], int)
                self.assertIsInstance(product["audience"], int)
                self.assertEqual(genre_slug, "women")
                self.assertEqual(variant["selling_price"], 799)
                self.assertIsInstance(variant["variant_id"], int)
                self.assertIsInstance(variant["product_id"], int)
                self.assertEqual(stock["on_hand_qty"], 24)
                self.assertTrue(image["image_url"])
                self.assertEqual(migrated_order["grand_total"], 799)
                self.assertEqual(migrated_order["payment_status"], "paid")
                self.assertEqual(migrated_item["sku_snapshot"], sku)
                self.assertEqual(migrated_item["unit_selling_price"], 799)
                self.assertEqual(migrated_payment["provider_order_id"], "provider-order")
                self.assertEqual(migrated_status["order_status"], "processing")
                self.assertEqual(migrated_status["status"], "processing")
                self.assertTrue(
                    Path(str(server.DB_PATH) + ".pre-numeric-ids.bak").is_file()
                )
                with sqlite3.connect(server.DB_PATH) as migrated:
                    self.assertEqual(migrated.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
                    id_types = {
                        (table, column): declaration.upper()
                        for table, column, declaration in migrated.execute(
                            """SELECT m.name,p.name,p.type FROM sqlite_master m
                               JOIN pragma_table_info(m.name) p
                               WHERE m.type='table' AND m.name NOT LIKE 'sqlite_%'
                               AND p.name LIKE '%_id' AND (p.pk>0 OR p.name IN (
                                 SELECT "from" FROM pragma_foreign_key_list(m.name)
                               ))"""
                        )
                    }
                    self.assertTrue(id_types)
                    self.assertTrue(all("INT" in declaration for declaration in id_types.values()))

                fresh_database = data_dir / "fresh-target.sqlite3"
                shutil.copy2(migration_template, fresh_database)
                with sqlite3.connect(fresh_database) as fresh:
                    fresh.execute("PRAGMA foreign_keys=OFF")
                    tables = [
                        row[0] for row in fresh.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                        )
                    ]
                    for table in tables:
                        fresh.execute(f'DELETE FROM "{table}"')
                    for table in (
                        "App_Catalog_Category_Audiences", "Product_Images",
                        "App_Catalog_Genres", "App_Modules", "App_Audit_Log", "App_Metadata",
                    ):
                        fresh.execute(f'DROP TABLE "{table}"')
                    fresh.commit()
                server.DB_PATH = fresh_database
                server.initialize_database()
                with server.connect() as fresh:
                    fresh_product = fresh.execute(
                        "SELECT product_id,audience FROM Products WHERE slug='linen-shirt'"
                    ).fetchone()
                    fresh_genre = fresh.execute(
                        "SELECT genre_slug FROM App_Catalog_Genres WHERE genre_id=?",
                        (fresh_product["audience"],),
                    ).fetchone()
                    fresh_image = fresh.execute(
                        "SELECT product_image_id FROM Product_Images WHERE product_id=?",
                        (fresh_product["product_id"],),
                    ).fetchone()
                    self.assertIsInstance(fresh_product["product_id"], int)
                    self.assertIsInstance(fresh_product["audience"], int)
                    self.assertEqual(fresh_genre["genre_slug"], "women")
                    self.assertIsInstance(fresh_image["product_image_id"], int)
                    self.assertEqual(fresh.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(fresh.execute("PRAGMA foreign_key_check").fetchall(), [])
                server.initialize_database()
            finally:
                server.DB_PATH = previous_db_path
                server.ROOT = previous_root

    def test_orders_are_not_created_before_payment_and_report_excludes_unpaid_checkout(self):
        with server.connect() as db:
            before = db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0]
        status, report_before = self.request("GET", "/api/v1/admin/reports/sales?from=2000-01-01&to=2099-12-31", admin=True)
        self.assertEqual(status, 200)
        status, error = self.request("POST", "/api/v1/orders", self.checkout_payload())
        self.assertEqual(status, 410)
        self.assertEqual(error["error"]["code"], "payment_required")
        with server.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0], before)
        status, report = self.request("GET", "/api/v1/admin/reports/sales?from=2000-01-01&to=2099-12-31", admin=True)
        self.assertEqual(status, 200)
        self.assertEqual(report["orderCount"], report_before["orderCount"])
        self.assertEqual(report["revenue"], report_before["revenue"])

    def test_payment_setup_errors_are_explicit(self):
        status, error = self.request("POST", "/api/v1/payments/razorpay/order", self.checkout_payload())
        self.assertEqual(status, 503)
        self.assertEqual(error["error"]["code"], "razorpay_not_configured")

    def test_provider_http_errors_identify_provider_and_auth_guidance(self):
        rejection = server.urllib.error.HTTPError(
            "https://api.razorpay.com/v1/orders", 401, "Unauthorized", {}, None
        )
        with patch.object(server.urllib.request, "urlopen", side_effect=rejection):
            with self.assertRaises(server.ApiError) as raised:
                server.Handler._provider_request(
                    None,
                    "https://api.razorpay.com/v1/orders",
                    {"amount": 100, "currency": "INR"},
                    "Basic private-credentials",
                )
        self.assertEqual(raised.exception.code, "provider_request_failed")
        self.assertIn("Razorpay", raised.exception.message)
        self.assertIn("HTTP 401", raised.exception.message)
        self.assertIn("same Razorpay mode", raised.exception.message)
        self.assertNotIn("private-credentials", raised.exception.message)

    def test_razorpay_checkout_verifies_and_captures_payment_before_order_confirmation(self):
        credentials = {"RAZORPAY_KEY_ID": "rzp_test_id", "RAZORPAY_KEY_SECRET": "test-secret"}
        razorpay_id = self.module_id("razorpay")
        with patch.dict(os.environ, credentials):
            self.request("POST", "/api/v1/admin/modules/uninstall", {"id": razorpay_id}, admin=True)
            checkout_payload = self.checkout_payload()
            with server.connect() as db:
                orders_before = db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0]
            status, error = self.request(
                "POST", "/api/v1/payments/razorpay/order", checkout_payload
            )
            self.assertEqual(status, 409)
            self.assertEqual(error["error"]["code"], "razorpay_module_disabled")

            status, enabled = self.request(
                "POST", "/api/v1/admin/modules/install", {"id": razorpay_id}, admin=True
            )
            self.assertEqual(status, 200)
            self.assertTrue(enabled["installed"])

            provider_order_id = "order_test_provider"
            provider_payment_id = "pay_test_provider"
            capture_requests = []
            verification_amounts = [159799, 159800]

            def provider_request(_handler, url, payload, _authorization, method="POST"):
                if url.endswith("/orders"):
                    return {
                        "id": provider_order_id,
                        "amount": payload["amount"],
                        "currency": payload["currency"],
                    }
                if method == "GET":
                    return {
                        "id": provider_payment_id,
                        "order_id": provider_order_id,
                        "amount": verification_amounts.pop(0),
                        "currency": "INR",
                        "status": "authorized",
                    }
                if url.endswith("/capture"):
                    capture_requests.append(payload)
                    return {
                        "id": provider_payment_id,
                        "order_id": provider_order_id,
                        "amount": payload["amount"],
                        "currency": "INR",
                        "status": "captured",
                    }
                raise AssertionError(f"Unexpected Razorpay request: {method} {url}")

            with patch.object(server.Handler, "_provider_request", autospec=True, side_effect=provider_request):
                status, payment = self.request(
                    "POST", "/api/v1/payments/razorpay/order", checkout_payload
                )
                self.assertEqual(status, 201)
                self.assertEqual(payment["providerOrderId"], provider_order_id)
                self.assertEqual(payment["amount"], 159800)
                self.assertEqual(payment["keyId"], credentials["RAZORPAY_KEY_ID"])
                with server.connect() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0], orders_before)
                    self.assertIsNone(db.execute(
                        "SELECT order_id FROM Checkout_Sessions WHERE checkout_id=?",
                        (payment["checkoutId"],),
                    ).fetchone()["order_id"])

                invalid = {
                    "checkoutId": payment["checkoutId"],
                    "providerOrderId": provider_order_id,
                    "paymentId": provider_payment_id,
                    "signature": "invalid",
                }
                status, error = self.request("POST", "/api/v1/payments/razorpay/verify", invalid)
                self.assertEqual(status, 400)
                self.assertEqual(error["error"]["code"], "invalid_payment_signature")
                with server.connect() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0], orders_before)

                signature = hmac.new(
                    credentials["RAZORPAY_KEY_SECRET"].encode(),
                    f"{provider_order_id}|{provider_payment_id}".encode(),
                    hashlib.sha256,
                ).hexdigest()
                verified = invalid | {"signature": signature}
                status, error = self.request("POST", "/api/v1/payments/razorpay/verify", verified)
                self.assertEqual(status, 409)
                self.assertEqual(error["error"]["code"], "payment_details_mismatch")
                self.assertEqual(capture_requests, [])
                with server.connect() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0], orders_before)
                status, result = self.request("POST", "/api/v1/payments/razorpay/verify", verified)
                self.assertEqual(status, 200)
                self.assertEqual(result["paymentStatus"], "paid")
                self.assertEqual(capture_requests, [{"amount": 159800}])

                status, repeated = self.request("POST", "/api/v1/payments/razorpay/verify", verified)
                self.assertEqual(status, 200)
                self.assertEqual(repeated["paymentStatus"], "paid")

            status, orders = self.request("GET", "/api/v1/admin/orders", admin=True)
            self.assertEqual(status, 200)
            order = next(row for row in orders if row["id"] == result["orderId"])
            self.assertEqual(order["status"], "new")
            self.assertEqual(order["items"][0]["sku"], "LEGACY-LINEN-SHIRT")
            self.assertEqual(order["items"][0]["unitPrice"], "799.00")
            self.assertEqual(order["items"][0]["lineTotal"], "1598.00")
            self.assertEqual(order["shipping_address"], "1 Test Street")
            self.assertEqual(order["shipping_state"], "Karnataka")
            self.assertTrue(order["canShip"])
            self.assertTrue(order["warehouse"])
            status, details = self.request(
                "GET", f"/api/v1/admin/orders/{result['orderId']}", admin=True
            )
            self.assertEqual(status, 200)
            self.assertEqual(details["statusHistory"][0]["status"], "new")
            self.assertTrue(details["items"][0]["order_item_id"])
            with patch.dict(os.environ, {"DELHIVERY_API_TOKEN": "test-token"}):
                status, error = self.request(
                    "GET", f"/api/v1/admin/orders/labels.pdf?ids={result['orderId']}", admin=True
                )
            self.assertEqual(status, 409)

            with patch.dict(os.environ, {"DELHIVERY_API_TOKEN": "test-token"}):
                status, error = self.request(
                    "POST", "/api/v1/shipments/delhivery", {"orderId": result["orderId"]}, admin=True
                )
                self.assertEqual(status, 409)
                self.assertEqual(error["error"]["code"], "order_not_prepared")
                status, error = self.request(
                    "PATCH", f"/api/v1/admin/orders/{result['orderId']}", {"status": "ready_for_pickup"}, admin=True
                )
                self.assertEqual(status, 409)
                self.assertEqual(error["error"]["code"], "invalid_order_transition")
                status, error = self.request(
                    "PATCH", "/api/v1/admin/orders",
                    {"orderIds": [result["orderId"], 999999], "status": "processing"},
                    admin=True,
                )
                self.assertEqual(status, 404)
                self.assertEqual(error["error"]["code"], "order_not_found")
                status, orders = self.request("GET", "/api/v1/admin/orders", admin=True)
                order = next(row for row in orders if row["id"] == result["orderId"])
                self.assertEqual(order["status"], "new")
                status, changed = self.request(
                    "PATCH", f"/api/v1/admin/orders/{result['orderId']}",
                    {"status": "processing"},
                    admin=True,
                )
                self.assertEqual(status, 200)
                self.assertEqual(changed["status"], "processing")
                status, orders = self.request("GET", "/api/v1/admin/orders", admin=True)
                order = next(row for row in orders if row["id"] == result["orderId"])
                self.assertEqual(order["status"], "processing")
                status, changed = self.request(
                    "PATCH", "/api/v1/admin/orders",
                    {"orderIds": [result["orderId"]], "status": "ready_for_pickup"},
                    admin=True,
                )
                self.assertEqual(status, 200)
                self.assertEqual(changed["updatedCount"], 1)
                with patch.object(
                    server.Handler, "_provider_request", autospec=True,
                    return_value={"waybill": "WAYBILL123"},
                ):
                    status, shipment = self.request(
                        "POST", "/api/v1/shipments/delhivery",
                        {"orderId": result["orderId"]}, admin=True,
                    )
                self.assertEqual(status, 201)
                self.assertEqual(shipment["trackingNumber"], "WAYBILL123")

            status, orders = self.request("GET", "/api/v1/admin/orders", admin=True)
            order = next(row for row in orders if row["id"] == result["orderId"])
            self.assertEqual(order["status"], "pickup_scheduled")
            self.assertEqual(order["tracking_number"], "WAYBILL123")
            class PdfResponse:
                def __init__(self):
                    self.headers = Message()
                    self.headers["Content-Type"] = "application/pdf"

                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    return False

                def read(self, _size):
                    return b"%PDF-1.4 test label"

            with patch.dict(os.environ, {"DELHIVERY_API_TOKEN": "test-token"}):
                with patch.object(server.urllib.request, "urlopen", return_value=PdfResponse()):
                    status, headers, label_pdf = self.request_raw(
                        "GET", f"/api/v1/admin/orders/labels.pdf?ids={result['orderId']}", admin=True
                    )
            self.assertEqual(status, 200)
            self.assertIn(("Content-Type", "application/pdf"), headers)
            self.assertTrue(label_pdf.startswith(b"%PDF-"))
            status, headers, csv_body = self.request_raw("GET", "/api/v1/admin/orders/export.csv", admin=True)
            self.assertEqual(status, 200)
            self.assertIn(("Content-Type", "text/csv; charset=utf-8"), headers)
            self.assertIn(b"Order status", csv_body)
            self.assertIn(b"WAYBILL123", csv_body)
            status, _, selected_csv = self.request_raw(
                "GET",
                f"/api/v1/admin/orders/export.csv?ids={result['orderId']}",
                admin=True,
            )
            self.assertEqual(status, 200)
            self.assertEqual(selected_csv.count(b"\r\n"), 2)
            self.assertIn(f'{result["orderId"]},pickup_scheduled,paid'.encode(), selected_csv)

            for next_status in (
                "picked_up", "shipping_in_transit", "reached_destination",
                "out_for_delivery", "delivered",
            ):
                status, updated = self.request(
                    "PATCH", f"/api/v1/admin/orders/{result['orderId']}",
                    {"status": next_status}, admin=True,
                )
                self.assertEqual(status, 200)
                self.assertEqual(updated["status"], next_status)
            status, order_details = self.request(
                "GET", f"/api/v1/admin/orders/{result['orderId']}", admin=True
            )
            self.assertEqual(status, 200)
            order_item_id = order_details["items"][0]["order_item_id"]
            status, exchange = self.request(
                "POST", f"/api/v1/admin/orders/{result['orderId']}/exchanges",
                {"reason": "Wrong size", "items": [{"orderItemId": order_item_id, "quantity": 1}]},
                admin=True,
            )
            self.assertEqual(status, 201)
            self.assertEqual(exchange["status"], "exchange_requested")
            for exchange_status in (
                "exchange_approved", "scheduled_for_pickup", "picked_up_returning_to_origin",
                "reached_origin", "inspect", "damaged",
            ):
                status, exchange = self.request(
                    "PATCH", f"/api/v1/admin/exchanges/{exchange['id']}",
                    {"status": exchange_status}, admin=True,
                )
                self.assertEqual(status, 200)
                self.assertEqual(exchange["status"], exchange_status)
            self.assertTrue(exchange["replacementOrderId"])
            status, updated_orders = self.request("GET", "/api/v1/admin/orders", admin=True)
            replacement = next(
                row for row in updated_orders if row["id"] == exchange["replacementOrderId"]
            )
            self.assertEqual(replacement["status"], "new")
            status, duplicate_exchange = self.request(
                "PATCH", f"/api/v1/admin/exchanges/{exchange['id']}",
                {"status": "damaged"}, admin=True,
            )
            self.assertEqual(status, 409)
            self.assertEqual(duplicate_exchange["error"]["code"], "invalid_exchange_transition")

            with sqlite3.connect(server.DB_PATH) as db:
                order_id = result["orderId"]
                self.assertEqual(
                    db.execute("SELECT payment_status FROM Orders WHERE order_id=?", (order_id,)).fetchone()[0],
                    "paid",
                )
                self.assertEqual(
                    db.execute(
                        "SELECT status FROM Payments WHERE order_id=? AND provider='razorpay'",
                        (order_id,),
                    ).fetchone()[0],
                    "paid",
                )
                self.assertEqual(db.execute("SELECT COUNT(*) FROM Orders").fetchone()[0], orders_before + 2)
            self.request("POST", "/api/v1/admin/modules/uninstall", {"id": razorpay_id}, admin=True)

    def test_support_cases_and_openapi_are_available(self):
        status, case = self.request("POST", "/api/v1/admin/cases", {
            "email": "help@example.in",
            "name": "Help Customer",
            "subject": "Delivery update",
            "message": "Please check my order.",
        }, admin=True)
        self.assertEqual(status, 201)
        status, changed = self.request("PATCH", f"/api/v1/admin/cases/{case['id']}", {"status": "resolved"}, admin=True)
        self.assertEqual(status, 200)
        self.assertEqual(changed["status"], "resolved")
        status, spec = self.request("GET", "/openapi.json")
        self.assertEqual(status, 200)
        self.assertIn("/api/v1/admin/inventory/adjust", spec["paths"])
        self.assertIn("/api/v1/admin/orders/export.csv", spec["paths"])
        self.assertIn("/api/v1/admin/orders/{orderId}", spec["paths"])
        self.assertEqual(spec["openapi"], "3.1.0")

    def test_live_overview_and_module_install_registry(self):
        catalog_id = self.module_id("catalog")
        razorpay_id = self.module_id("razorpay")
        status, overview = self.request("GET", "/api/v1/admin/overview", admin=True)
        self.assertEqual(status, 200)
        self.assertEqual(overview["currency"], "INR")
        self.assertIn("lowStock", overview)
        self.assertIn("recentOrders", overview)

        status, modules = self.request("GET", "/api/v1/admin/modules", admin=True)
        self.assertEqual(status, 200)
        self.assertTrue(next(module for module in modules if module["id"] == catalog_id)["installed"])
        self.assertFalse(next(module for module in modules if module["id"] == razorpay_id)["installed"])

        status, enabled = self.request("POST", "/api/v1/admin/modules/install", {"id": razorpay_id}, admin=True)
        self.assertEqual(status, 200)
        self.assertTrue(enabled["installed"])
        status, modules = self.request("GET", "/api/v1/admin/modules", admin=True)
        razorpay = next(module for module in modules if module["id"] == razorpay_id)
        self.assertTrue(razorpay["installed"])
        self.assertFalse(razorpay["configured"])

        status, error = self.request("POST", "/api/v1/admin/modules/uninstall", {"id": catalog_id}, admin=True)
        self.assertEqual(status, 409)
        self.assertEqual(error["error"]["code"], "core_module_required")

    def test_installed_module_settings_are_saved_server_side_without_exposing_secrets(self):
        razorpay_id = self.module_id("razorpay")
        delhivery_id = self.module_id("delhivery")
        config_keys = (
            "RAZORPAY_KEY_ID",
            "RAZORPAY_KEY_SECRET",
            "DELHIVERY_API_TOKEN",
            "DELHIVERY_PICKUP_NAME",
            "DELHIVERY_API_URL",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_file = root / "private" / "module-settings.json"
            with patch.object(server, "ROOT", root), patch.object(server, "MODULE_CONFIG_PATH", config_file), patch.dict(os.environ, {key: "" for key in config_keys}):
                self.request("POST", "/api/v1/admin/modules/uninstall", {"id": razorpay_id}, admin=True)
                status, error = self.request(
                    "POST",
                    "/api/v1/admin/modules/configure",
                    {"id": razorpay_id, "settings": {"RAZORPAY_KEY_ID": "rzp_test_id"}},
                    admin=True,
                )
                self.assertEqual(status, 409)
                self.assertEqual(error["error"]["code"], "module_not_installed")

                self.request("POST", "/api/v1/admin/modules/install", {"id": razorpay_id}, admin=True)
                secret = "private-test-secret"
                status, result = self.request(
                    "POST",
                    "/api/v1/admin/modules/configure",
                    {
                        "id": razorpay_id,
                        "settings": {"RAZORPAY_KEY_ID": "rzp_test_id", "RAZORPAY_KEY_SECRET": secret},
                    },
                    admin=True,
                )
                self.assertEqual(status, 200)
                self.assertTrue(result["configured"])
                self.assertNotIn(secret, json.dumps(result))
                self.assertEqual(result["updatedKeys"], ["RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET"])
                self.assertEqual(config_file.stat().st_mode & 0o777, 0o600)
                self.assertEqual(config_file.parent.stat().st_mode & 0o777, 0o700)
                self.assertNotIn(".env", [path.name for path in root.iterdir()])
                self.assertEqual(json.loads(config_file.read_text(encoding="utf-8"))["RAZORPAY_KEY_SECRET"], secret)

                os.environ.pop("RAZORPAY_KEY_ID", None)
                os.environ.pop("RAZORPAY_KEY_SECRET", None)
                server.load_module_config()
                self.assertEqual(os.environ["RAZORPAY_KEY_ID"], "rzp_test_id")
                self.assertEqual(os.environ["RAZORPAY_KEY_SECRET"], secret)
                status, modules = self.request("GET", "/api/v1/admin/modules", admin=True)
                self.assertEqual(status, 200)
                razorpay_module = next(module for module in modules if module["id"] == razorpay_id)
                self.assertTrue(razorpay_module["configured"])
                self.assertEqual(razorpay_module["settings"], {"RAZORPAY_KEY_ID": "rzp_test_id"})
                self.assertIn("RAZORPAY_KEY_SECRET", razorpay_module["configuredSettings"])
                self.assertNotIn(secret, json.dumps(modules))

                status, result = self.request(
                    "POST",
                    "/api/v1/admin/modules/configure",
                    {"id": razorpay_id, "settings": {}, "clear": ["RAZORPAY_KEY_SECRET"]},
                    admin=True,
                )
                self.assertEqual(status, 200)
                self.assertFalse(result["configured"])
                self.assertNotIn(secret, config_file.read_text(encoding="utf-8"))

                self.request("POST", "/api/v1/admin/modules/install", {"id": delhivery_id}, admin=True)
                status, error = self.request(
                    "POST",
                    "/api/v1/admin/modules/configure",
                    {
                        "id": delhivery_id,
                        "settings": {"DELHIVERY_API_URL": "http://example.test/api"},
                    },
                    admin=True,
                )
                self.assertEqual(status, 400)
                self.assertEqual(error["error"]["code"], "invalid_module_setting")
                self.request("POST", "/api/v1/admin/modules/uninstall", {"id": razorpay_id}, admin=True)
                self.request("POST", "/api/v1/admin/modules/uninstall", {"id": delhivery_id}, admin=True)

    def test_order_validation_rejects_invalid_or_unavailable_items(self):
        razorpay_id = self.module_id("razorpay")
        credentials = {"RAZORPAY_KEY_ID": "rzp_test_id", "RAZORPAY_KEY_SECRET": "test-secret"}
        with patch.dict(os.environ, credentials):
            self.request("POST", "/api/v1/admin/modules/install", {"id": razorpay_id}, admin=True)
            status, error = self.request(
                "POST",
                "/api/v1/payments/razorpay/order",
                self.checkout_payload([{"id": 999999, "quantity": 1}]),
            )
            self.assertEqual(status, 400)
            self.assertEqual(error["error"]["code"], "product_unavailable")
            status, error = self.request(
                "POST",
                "/api/v1/payments/razorpay/order",
                self.checkout_payload([{"id": self.product_id("linen-shirt"), "quantity": 11}]),
            )
            self.assertEqual(status, 400)
            self.assertEqual(error["error"]["code"], "invalid_quantity")
            self.request("POST", "/api/v1/admin/modules/uninstall", {"id": razorpay_id}, admin=True)


if __name__ == "__main__":
    unittest.main()
