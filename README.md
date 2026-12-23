# DASATA Commerce

The storefront and admin are browser clients served by the commerce API process on the same port. They call a versioned REST API; neither connects directly to the database. The API is also the integration point for a future mobile app or MCP adapter.

## Run locally

This starter uses Python's standard library and SQLite so it runs in the current project environment without installing packages. The API uses the supplied Fashion Ecommerce schema in `data/fashion_ecommerce.sqlite3`. On first startup it adds app-specific tables/fields (including product images, catalog genre mappings, module settings, and audit history); if the previous `data/commerce.sqlite3` file is present, it imports its existing catalog and related data once. Startup also runs a one-time, transactional migration that remaps entity primary keys and their foreign keys to numeric IDs across the database. It creates `data/fashion_ecommerce.sqlite3.pre-numeric-ids.bak` before changing the IDs. Product URL slugs, variant SKUs, integration keys, and provider-assigned IDs remain strings. The supplied source database in Downloads remains untouched.

Start the API and storefront together from the project directory with one command:

   ```bash
   cd /home/dharani/Projects/ecommerce
   ./start.sh
   ```

The API serves the storefront and admin pages as well as `/api/v1` on port 8000, bound to `0.0.0.0`. The API reads settings from the project-root `.env` file. Copy `.env.example` to `.env` and set `DASATA_ADMIN_TOKEN` if needed. Shell environment variables override values in `.env`. Open the storefront at <http://127.0.0.1:8000/> and admin at <http://127.0.0.1:8000/admin/>. Press Ctrl+C to stop the server.

### Open the development site on a phone

To test from a phone, connect both devices to the same trusted Wi-Fi network, find this computer's Wi-Fi IPv4 address (for example, with `hostname -I`), and open the storefront at `http://<COMPUTER-LAN-IP>:8000/`. The API requires `DASATA_ADMIN_TOKEN` when bound to all interfaces. Allow inbound TCP port 8000 through the computer's firewall for the private Wi-Fi network if needed.

The API URL follows the page host automatically, so the phone uses the same port for the storefront and API. Do not expose this development server to the public internet or an untrusted network.

The admin starts on a dashboard with auto-refreshing operational analytics. Use the left navigation to open catalog, stock, orders, support, reports, and **Modules**. In Catalog, add products under **genre → category**, upload pictures or paste image URLs, and define multiple size/colour SKUs with cost, MRP, selling price, and opening stock for each active warehouse. Catalog entries are shown on the storefront; customers can choose an available SKU before adding to the bag. Modules lists enabled core features and optional Razorpay/Delhivery adapters. Install an adapter, then choose **Edit settings** to configure or update it. Settings are written to `~/.config/dasata/module-settings.json`, outside the project’s static-web root, with owner-only file and directory permissions. Secret values are never returned to the dashboard. Blank fields leave saved settings unchanged; use the clear checkbox to remove a saved value.

The storefront and API listen on <http://127.0.0.1:8000>; readiness is at `/healthz`, API routes are under `/api/v1`, and the OpenAPI document is at `/openapi.json`. The default database is `data/fashion_ecommerce.sqlite3`; set `DASATA_DB_PATH` to choose a different local SQLite file and `DASATA_ALLOWED_ORIGINS` to configure browser origins permitted by CORS. Keep `.env` private; it is excluded from Git.

## Commerce configuration

- Razorpay checkout requires the optional **Razorpay** module to be enabled and configured in Admin → Modules. Use test-mode keys while developing. The API stores pending checkout details and creates the Razorpay order using the server-calculated INR total; it does not create a commerce order before payment. After verifying the returned HMAC signature, it fetches the payment from Razorpay and checks its captured status, amount, currency, and checkout before creating the customer/order records and reducing stock. Authorized payments are captured server-side. The key secret never leaves the API; only the key ID is sent to Checkout. Use **Edit settings** after installing the module to add or update keys; restarting the API is not required. Environment variables supplied directly to the API process take precedence over values edited in the dashboard.
- In Admin → Orders, paid orders move through a validated fulfillment lifecycle: **New → Processing → Ready for pickup → Pickup scheduled → Picked up → Shipping in transit → Reached destination → Out for delivery → Delivered**, with delivery-failure, return-to-origin, inspection, and stock-disposition branches. Pickup booking requires complete ship-to details and enough stock for every line item in one active warehouse. Orders show the assigned warehouse and a shippability result with failure reasons; stock can be rechecked from order details.
- The order details dialog includes the customer address, line items, status history, shipment tracking, and exchanges. Exchanges are linked to delivered orders; a replacement order is created only after the returned item is received and inspected. Delivery and exchange statuses are advanced manually by an admin in this release; carrier callbacks/polling are not enabled. Marking an order rejected releases its allocation but does not refund the captured payment; process refunds separately.
- Select orders individually or select all currently filtered rows to apply a valid status transition, export CSV, or print Delhivery-issued labels for booked shipments. Status filters support multiple checkbox selections. Label requests require Delhivery credentials and a valid carrier-issued PDF response. Set `DELHIVERY_LABEL_API_URL` only when your Delhivery account uses a different HTTPS label endpoint.
- Checkout collects state in addition to street address, city, and PIN so it can be included in the shipment address.
- This integration follows Razorpay's [Standard Checkout integration steps](https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/integration-steps/) and [payment-fetch API](https://razorpay.com/docs/api/payments/fetch-with-id/). Configure live keys only after completing Razorpay's go-live checks.
- Delhivery shipment creation requires the optional **Delhivery** module to be enabled and configured in Admin → Modules. Use **Edit settings** for its API token, pickup name, and optional HTTPS API endpoint.
- Stop the server with Ctrl+C. Do not expose this development API publicly or use live payment/shipping credentials with it.

## Current scope and production boundary

Included: catalog and categories, INR pricing, customer/order records, a location-aware inventory model for warehouse/store stock by SKU, audited stock adjustments, customer-service cases, paid-order sales reports, a Razorpay test-mode adapter, and a Delhivery adapter seam.

The app stores products and variants in `Products` and `Product_Variants`, and maintains location-specific quantities in `Inventory_Balances`. Entity IDs and their foreign keys are positive numeric values, including IDs in the app-added schema; products keep their separate URL `slug`, variants keep their business `sku`, and provider identifiers remain unchanged. Available units are calculated from on-hand minus reserved stock; incoming stock, safety stock, reorder points, and stock-count timestamps remain separate. Product images are stored as ordered URL/path records in the app-added `Product_Images` table. Product prices are stored in decimal INR in the target schema and converted to paise only at payment-provider boundaries.

The legacy import is marked in `App_Metadata` and runs once, and is skipped when `data/commerce.sqlite3` is absent. API feature-specific additions are defined in `api/target_schema.sql`; the supplied database file is not overwritten from Downloads.

This is a runnable development foundation, not a production deployment. It uses a single admin bearer token and SQLite; before production, replace them with managed authentication/roles and a concurrent production database such as PostgreSQL, add migration/backup/retention operations, and review India tax, privacy, and payment/webhook requirements. Provider operations also require account setup and credentials. MCP is intentionally not implemented yet; it can be added later as a client of the documented API without moving commerce rules into the website.

## Checks

Run the focused API tests with:

```bash
python3 -m unittest discover -s tests -v
```
