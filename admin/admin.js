const API = window.DASATA_API_BASE || `${window.location.origin}/api/v1`;
const $ = (selector, parent = document) => parent.querySelector(selector);
const $$ = (selector, parent = document) => [...parent.querySelectorAll(selector)];
const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[char]));
let token = sessionStorage.getItem("dasata-admin-token") || "";
let products = [];
let warehouses = [];
let orders = [];
const selectedOrderIds = new Set();
let taxonomy = { genres: [], categories: [] };
let selectedGenre = "all";
let selectedCategory = "all";
let selectedProductId = "all";
let expandedGenres = new Set();
let expandedCategories = new Set();
let categoryExpansionInitialized = false;
let moduleRegistry = [];
let editingModuleId = "";
let editingProductId = "";
let noticeTimer;
let dashboardTimer;
const sectionTitles = {
  overview: "Overview",
  "catalog-list": "Catalog list",
  "product-list": "Product list",
  "product-create": "Add product",
  "product-edit": "Edit product",
  inventory: "Inventory",
  warehouses: "Locations",
  orders: "Orders",
  support: "Customer service",
  reports: "Sales reports",
  modules: "Modules",
  "module-settings": "Module settings",
};
const moduleSettingFields = {
  razorpay: [
    { key: "RAZORPAY_KEY_ID", label: "Razorpay key ID", type: "text" },
    { key: "RAZORPAY_KEY_SECRET", label: "Razorpay key secret", type: "password" },
  ],
  delhivery: [
    { key: "DELHIVERY_API_TOKEN", label: "Delhivery API token", type: "password" },
    { key: "DELHIVERY_PICKUP_NAME", label: "Pickup location name", type: "text" },
    { key: "DELHIVERY_API_URL", label: "Delhivery API URL", type: "url" },
    { key: "DELHIVERY_LABEL_API_URL", label: "Delhivery label API URL", type: "url" },
  ],
};

function notify(message, error = false) {
  const element = $("#notice");
  element.textContent = message;
  element.style.color = error ? "#a31414" : "#216d42";
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { element.textContent = ""; }, 5000);
}

async function api(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    ...options,
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error?.message || "The request could not be completed.");
  return payload;
}

function formObject(form) {
  return Object.fromEntries(new FormData(form).entries());
}

function displayDate(value) {
  return value ? new Date(`${value.replace(" ", "T")}Z`).toLocaleString() : "—";
}

async function loadProducts() {
  products = (await api("/admin/products")).map((product) => ({
    ...product,
    id: String(product.id),
    categoryId: String(product.categoryId),
    catalogCategoryId: String(product.catalogCategoryId),
    genreId: String(product.genreId),
  }));
  renderCatalogTree();
  renderCatalogProducts();
  $("#stock-sku").innerHTML = products.flatMap((product) => product.variants.map((variant) => `<option value="${escapeHtml(variant.sku)}" data-product-id="${escapeHtml(product.id)}">${escapeHtml(product.name)} · ${escapeHtml(variant.size || "One size")} · ${escapeHtml(variant.color)} · ${escapeHtml(variant.sku)}</option>`)).join("");
  syncSelectedStockProduct();
}

function productsForSelection() {
  const query = $("#catalog-search").value.trim().toLocaleLowerCase();
  const selectedCategoryProductIds = selectedCategory === "all"
    ? null
    : new Set(productsForCategory(
      taxonomy.categories.find((category) => category.id === selectedCategory) || { id: selectedCategory, name: "" },
      selectedGenre,
    ).map((product) => product.id));
  return products.filter((product) => {
    const genreMatches = selectedGenre === "all"
      || product.genreId === selectedGenre
      || (!product.genreId && selectedGenre === "unassigned");
    const categoryMatches = selectedCategory === "all"
      || selectedCategoryProductIds.has(product.id);
    const productMatches = selectedProductId === "all" || product.id === selectedProductId;
    const queryMatches = !query || `${product.name} ${product.id} ${product.genre} ${product.catalogCategory || product.category}`.toLocaleLowerCase().includes(query);
    return genreMatches && categoryMatches && productMatches && queryMatches;
  });
}

function productsForCategory(category, genreId) {
  if (!category.name) return products.filter((product) => product.catalogCategoryId === category.id);
  const normalize = (value) => String(value || "").trim().toLocaleLowerCase();
  const categoryName = normalize(category.name);
  const categorySlug = categoryName.replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  const genreName = normalize(taxonomy.genres.find((genre) => genre.id === genreId)?.name);
  return products.filter((product) => {
    if (product.catalogCategoryId === category.id) return true;
    const productGenreMatches = product.genreId === genreId
      || (!product.genreId && normalize(product.genre) === genreName);
    if (!productGenreMatches) return false;
    const productCategoryName = normalize(product.catalogCategory || product.category);
    return productCategoryName === categoryName || product.categoryId === categorySlug;
  });
}

function renderCatalogTree() {
  const genreCounts = new Map(taxonomy.genres.map((genre) => [
    genre.id,
    products.filter((product) => product.genreId === genre.id).length,
  ]));
  const genres = taxonomy.genres
    .filter((genre) => genre.slug !== "unassigned")
    .sort((a, b) => genreCounts.get(b.id) - genreCounts.get(a.id) || a.name.localeCompare(b.name));
  if (!expandedGenres.size) expandedGenres = new Set(genres.map((genre) => genre.id));
  if (!categoryExpansionInitialized && taxonomy.categories.length) {
    expandedCategories = new Set(taxonomy.categories.map((category) => category.id));
    categoryExpansionInitialized = true;
  }
  const genreMarkup = genres.map((genre) => {
    const categories = taxonomy.categories.filter((category) => category.genreId === genre.id);
    const categoryCounts = new Map(categories.map((category) => [
      category.id,
      productsForCategory(category, genre.id).length,
    ]));
    categories.sort((a, b) =>
      categoryCounts.get(b.id) - categoryCounts.get(a.id) || a.name.localeCompare(b.name),
    );
    const genreCount = genreCounts.get(genre.id);
    const expanded = expandedGenres.has(genre.id);
    const categoryMarkup = categories.map((category) => {
      const categoryProducts = productsForCategory(category, genre.id);
      const categoryExpanded = expandedCategories.has(category.id);
      const productMarkup = categoryProducts.map((product) =>
        `<button type="button" class="catalog-tree-node catalog-tree-product${selectedProductId === product.id ? " active" : ""}" data-tree-product="${escapeHtml(product.id)}" data-tree-category="${escapeHtml(category.id)}" data-tree-genre="${escapeHtml(genre.id)}" aria-pressed="${selectedProductId === product.id}"><span class="tree-file-icon" aria-hidden="true"></span><span>${escapeHtml(product.name)}</span></button>`,
      ).join("");
      return `<div class="catalog-tree-category-group">
        <div class="catalog-tree-category-row">
          <button type="button" class="catalog-tree-expand catalog-tree-category-expand" data-expand-category="${escapeHtml(category.id)}" aria-label="${categoryExpanded ? "Collapse" : "Expand"} ${escapeHtml(category.name)}" aria-expanded="${categoryExpanded}" aria-controls="catalog-category-${escapeHtml(category.id)}">${categoryExpanded ? "▾" : "▸"}</button>
          <button type="button" class="catalog-tree-node catalog-tree-category${selectedCategory === category.id && selectedGenre === genre.id && selectedProductId === "all" ? " active" : ""}" data-tree-category="${escapeHtml(category.id)}" data-tree-genre="${escapeHtml(genre.id)}" aria-pressed="${selectedCategory === category.id && selectedGenre === genre.id && selectedProductId === "all"}"><span class="tree-folder-icon" aria-hidden="true"></span><span>${escapeHtml(category.name)}</span><small>${categoryProducts.length}</small></button>
        </div>
        <div class="catalog-tree-products" id="catalog-category-${escapeHtml(category.id)}"${categoryExpanded ? "" : " hidden"}>${productMarkup || `<p class="catalog-tree-empty">No products yet</p>`}</div>
      </div>`;
    }).join("");
    return `<div class="catalog-tree-group">
      <div class="catalog-tree-genre-row">
        <button type="button" class="catalog-tree-expand" data-expand-genre="${escapeHtml(genre.id)}" aria-label="${expanded ? "Collapse" : "Expand"} ${escapeHtml(genre.name)}" aria-expanded="${expanded}" aria-controls="catalog-genre-${escapeHtml(genre.id)}">${expanded ? "▾" : "▸"}</button>
        <button type="button" class="catalog-tree-node catalog-tree-genre${selectedGenre === genre.id && selectedCategory === "all" ? " active" : ""}" data-tree-genre="${escapeHtml(genre.id)}" aria-pressed="${selectedGenre === genre.id && selectedCategory === "all"}"><span class="tree-folder-icon" aria-hidden="true"></span><span>${escapeHtml(genre.name)}</span><small>${genreCount}</small></button>
      </div>
      <div class="catalog-tree-children" id="catalog-genre-${escapeHtml(genre.id)}"${expanded ? "" : " hidden"}>${categoryMarkup || `<p class="catalog-tree-empty">No categories yet</p>`}</div>
    </div>`;
  }).join("");
  $("#catalog-tree").innerHTML = `<button type="button" class="catalog-tree-node catalog-tree-all${selectedGenre === "all" ? " active" : ""}" data-tree-all aria-pressed="${selectedGenre === "all"}"><span class="tree-overview-icon" aria-hidden="true">▦</span><span>All products</span><small>${products.length}</small></button>${genreMarkup}`;
}

function renderCatalogProducts() {
  const selection = selectedCategory !== "all"
    ? selectedProductId !== "all"
      ? products.find((product) => product.id === selectedProductId)?.name || "Product"
      : taxonomy.categories.find((category) => category.id === selectedCategory)?.name || "Category"
    : selectedGenre !== "all"
      ? taxonomy.genres.find((genre) => genre.id === selectedGenre)?.name || "Genre"
      : "All products";
  const filteredProducts = productsForSelection();
  $("#catalog-selection-title").textContent = selection;
  $("#catalog-product-count").textContent = `${filteredProducts.length} ${filteredProducts.length === 1 ? "product" : "products"}`;
  $("#products-table").innerHTML = filteredProducts.map((product) => `<tr>
    <td><strong>${escapeHtml(product.name)}</strong><br /><small>${escapeHtml(product.id)}</small><br /><small>${escapeHtml(product.genre || "Unassigned")} → ${escapeHtml(product.catalogCategory || product.category)}</small></td>
    <td>₹${Number(product.price).toLocaleString("en-IN", { minimumFractionDigits: 2 })}<br /><small>MRP ₹${Number(product.mrp).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</small></td>
    <td>₹${Number(product.cost).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</td>
    <td>${product.stock} · ${product.variants.length} SKU(s)</td><td>${product.active ? "Active" : "Hidden"}</td>
    <td><button data-edit-product="${escapeHtml(product.id)}">Edit</button><button data-toggle-product="${escapeHtml(product.id)}">${product.active ? "Hide" : "Publish"}</button></td>
  </tr>`).join("") || `<tr><td colspan="6">No products in this selection yet.</td></tr>`;
}

function syncSelectedStockProduct() {
  const option = $("#stock-sku").selectedOptions[0];
  $("#stock-product-id").value = option?.dataset.productId || "";
}

async function loadCatalogTaxonomy() {
  const response = await api("/admin/catalog/taxonomy");
  taxonomy = {
    genres: response.genres.map((genre) => ({ ...genre, id: String(genre.id) })),
    categories: response.categories.map((category) => ({
      ...category,
      id: String(category.id),
      genreId: String(category.genreId),
    })),
  };
  const genres = taxonomy.genres.filter((genre) => genre.slug !== "unassigned");
  $("#product-genre").innerHTML = genres
    .map((genre) => `<option value="${escapeHtml(genre.id)}">${escapeHtml(genre.name)}</option>`).join("");
  $("#catalog-category-genre").innerHTML = genres
    .map((genre) => `<option value="${escapeHtml(genre.id)}">${escapeHtml(genre.name)}</option>`).join("");
  if (selectedGenre !== "all" && genres.some((genre) => genre.id === selectedGenre)) {
    $("#catalog-category-genre").value = selectedGenre;
  }
  renderCategoryOptions();
  renderCatalogTree();
  renderCatalogProducts();
}

function renderCategoryOptions() {
  const genreId = $("#product-genre").value;
  const categoryNames = taxonomy.categories.filter((category) => category.genreId === genreId).map((category) => category.name);
  $("#catalog-category-list").innerHTML = [...new Set(categoryNames)].map((name) => `<option value="${escapeHtml(name)}"></option>`).join("");
}

function renderVariantHeader() {
  $("#variant-head").innerHTML = `<tr><th>SKU</th><th>Size</th><th>Colour</th><th>Cost</th><th>MRP</th><th>Selling price</th>${warehouses.filter((warehouse) => warehouse.active).map((warehouse) => `<th>${escapeHtml(warehouse.name)} stock</th>`).join("")}<th></th></tr>`;
}

function addVariantRow(values = {}) {
  const warehouseColumns = warehouses.filter((warehouse) => warehouse.active).map((warehouse) => `<td><input data-warehouse-id="${escapeHtml(warehouse.id)}" type="number" min="0" max="1000000" step="1" value="${Number(values.stockByWarehouse?.[warehouse.id] || 0)}" aria-label="${escapeHtml(warehouse.name)} stock" required /></td>`).join("");
  const row = document.createElement("tr");
  row.innerHTML = `<td><input data-field="sku" value="${escapeHtml(values.sku || "")}" placeholder="SKU-001" maxlength="64" required /></td>
    <td><input data-field="size" value="${escapeHtml(values.size || "")}" placeholder="S, M, L, One size" maxlength="80" /></td>
    <td><input data-field="color" value="${escapeHtml(values.color || "")}" placeholder="Black" maxlength="100" required /></td>
    <td><input data-field="cost" type="number" min="0" step="0.01" value="${escapeHtml(values.cost ?? 0)}" required /></td>
    <td><input data-field="mrp" type="number" min="0" step="0.01" value="${escapeHtml(values.mrp ?? "")}" required /></td>
    <td><input data-field="price" type="number" min="0" step="0.01" value="${escapeHtml(values.price ?? "")}" required /></td>
    ${warehouseColumns}<td><button type="button" class="secondary compact-button" data-remove-variant aria-label="Remove variant">×</button></td>`;
  $("#variant-rows").append(row);
}

async function uploadImage(file) {
  if (file.size > 4_000_000) throw new Error(`${file.name} is larger than 4 MB.`);
  const dataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error(`Could not read ${file.name}.`));
    reader.readAsDataURL(file);
  });
  const encoded = String(dataUrl).split(",", 2)[1];
  const result = await api("/admin/media", {
    method: "POST",
    body: JSON.stringify({ contentType: file.type, data: encoded }),
  });
  return result.url;
}

function refreshImagePreview() {
  const urls = $("#product-images").value.split(/\r?\n/).map((url) => url.trim()).filter(Boolean);
  $("#image-preview").innerHTML = urls.map((url) => `<img src="${escapeHtml(url.startsWith("photo-") ? `https://images.unsplash.com/${url}?auto=format&fit=crop&w=180&q=80` : url)}" alt="Product image preview" />`).join("");
}

async function loadInventory() {
  const [rows, warehouseRows] = await Promise.all([api("/admin/inventory"), api("/admin/warehouses")]);
  warehouses = warehouseRows.map((warehouse) => ({ ...warehouse, id: String(warehouse.id) }));
  $("#inventory-table").innerHTML = rows.map((row) => `<tr>
    <td>${escapeHtml(row.product)}<br /><small>${escapeHtml(row.sku)} · ${escapeHtml(row.size || "One size")} · ${escapeHtml(row.color)}</small></td>
    <td>${escapeHtml(row.warehouse)}<br /><small>${escapeHtml(row.locationType || "Warehouse")}</small></td>
    <td>${row.onHandQuantity}</td><td>${row.reservedQuantity}</td><td><strong>${row.availableQuantity}</strong></td>
    <td>${row.incomingQuantity}</td><td>${row.reorderLevel}</td>
    <td>${displayDate(row.lastStockCount)}</td><td>${displayDate(row.lastUpdated)}</td>
  </tr>`).join("") || `<tr><td colspan="9">No SKU stock records yet.</td></tr>`;
  $("#stock-warehouse").innerHTML = warehouses.filter((warehouse) => warehouse.active).map((warehouse) => `<option value="${escapeHtml(warehouse.id)}">${escapeHtml(warehouse.name)} · ${escapeHtml(warehouse.location_type || "Warehouse")}</option>`).join("");
  $("#warehouses-table").innerHTML = warehouses.map((warehouse) => `<tr><td>${escapeHtml(warehouse.name)}</td><td>${escapeHtml(warehouse.id)}</td><td>${escapeHtml(warehouse.location_type || "Warehouse")}</td><td>${escapeHtml(warehouse.address)}</td><td>${warehouse.active ? "Active" : "Inactive"}</td></tr>`).join("");
  renderVariantHeader();
  if (!$("#variant-rows").children.length) addVariantRow();
}

function statusLabel(status) {
  const labels = {
    new: "New",
    processing: "Processing",
    preparing: "Preparing",
    ready_for_pickup: "Ready for pickup",
    pickup_scheduled: "Pickup scheduled",
    picked_up: "Picked up",
    shipping_in_transit: "Shipping in transit",
    reached_destination: "Reached destination",
    out_for_delivery: "Out for delivery",
    delivery_rescheduled: "Delivery rescheduled",
    delivery_failed: "Delivery failed",
    returning_to_origin: "Returning to origin",
    return_in_transit: "Return in transit",
    reached_origin_hub: "Reached origin hub",
    returned: "Returned",
    inspect: "Inspect",
    damaged: "Damaged",
    refurbish: "Refurbish",
    restock: "Restock",
    rejected: "Rejected",
    exchange_requested: "Exchange requested",
    exchange_approved: "Exchange approved",
    exchange_rejected: "Exchange rejected",
    scheduled_for_pickup: "Exchange pickup scheduled",
    pickup_rescheduled: "Pickup rescheduled",
    picked_up_returning_to_origin: "Exchange return picked up",
    reached_origin: "Exchange return received",
  };
  return labels[String(status || "").toLowerCase()] || String(status || "Unknown").replaceAll("_", " ");
}

function statusColor(status) {
  const key = String(status || "").toLowerCase();
  if (["delivered", "restock"].includes(key)) return "status-green";
  if (["picked_up", "shipping_in_transit", "reached_destination", "out_for_delivery", "return_in_transit", "reached_origin_hub"].includes(key)) return "status-blue";
  if (["delivery_failed", "damaged", "rejected", "exchange_rejected"].includes(key)) return "status-red";
  if (key.startsWith("exchange_") || key === "scheduled_for_pickup" || key === "pickup_rescheduled" || key === "picked_up_returning_to_origin" || key === "reached_origin") return "status-purple";
  return "status-amber";
}

function filteredOrders(filters = formObject($("#order-filters"))) {
  const search = String(filters.search || "").trim().toLowerCase();
  const statuses = new Set($$('#order-status-filters input[name="status"]:checked').map((input) => input.value));
  return orders.filter((order) => {
    const matchesSearch = !search || [order.id, order.order_number, order.name, order.email, order.phone]
      .some((value) => String(value || "").toLowerCase().includes(search));
    const status = String(order.displayStatus || order.status || "").toLowerCase();
    const matchesStatus = statuses.size === 0 || statuses.has(status);
    const day = String(order.created_at || "").slice(0, 10);
    const matchesFrom = !filters.from || day >= filters.from;
    const matchesTo = !filters.to || day <= filters.to;
    return matchesSearch && matchesStatus && matchesFrom && matchesTo;
  });
}

function renderOrders() {
  const visible = filteredOrders();
  $("#orders-result-count").textContent = `Showing ${visible.length} of ${orders.length} loaded orders.`;
  const selectedStatusFilters = $$('#order-status-filters input[name="status"]:checked').length;
  const statusFilterToggle = $("#toggle-order-status-filters");
  statusFilterToggle.textContent = `Status filters${selectedStatusFilters ? ` (${selectedStatusFilters})` : ""}`;
  const visibleIds = visible.map((order) => String(order.id));
  const selectedVisibleCount = visibleIds.filter((id) => selectedOrderIds.has(id)).length;
  const selectVisible = $("#select-visible-orders");
  selectVisible.checked = visibleIds.length > 0 && selectedVisibleCount === visibleIds.length;
  selectVisible.indeterminate = selectedVisibleCount > 0 && selectedVisibleCount < visibleIds.length;
  selectVisible.disabled = visibleIds.length === 0;
  $("#selected-orders-count").textContent = `${selectedOrderIds.size} orders selected`;
  $("#export-orders").disabled = selectedOrderIds.size === 0;
  const selectedOrders = orders.filter((order) => selectedOrderIds.has(String(order.id)));
  $("#print-order-labels").disabled = selectedOrders.length === 0 || selectedOrders.some((order) => !order.tracking_number);
  $("#print-order-labels").title = selectedOrders.length && selectedOrders.some((order) => !order.tracking_number)
    ? "Every selected order must have a booked shipment"
    : "Open labels for selected booked orders";
  const bulkStatus = $("#bulk-order-status");
  const previousBulkStatus = bulkStatus.value;
  const selectedBulkOrders = selectedOrders.filter((order) => !order.exchange_status);
  const commonNextStatuses = selectedBulkOrders.length === selectedOrders.length
    ? [...new Set(selectedBulkOrders.flatMap((order) => orderTransitions[String(order.status || "").toLowerCase()] || []))]
      .filter((status) => selectedBulkOrders.every((order) => {
        const current = String(order.status || "").toLowerCase();
        return current === status || (orderTransitions[current] || []).includes(status);
      }))
    : [];
  bulkStatus.innerHTML = `<option value="">${selectedOrderIds.size ? (commonNextStatuses.length ? "Choose next state" : "No shared next state") : "Select orders first"}</option>${commonNextStatuses.map((status) => `<option value="${status}">${escapeHtml(statusLabel(status))}</option>`).join("")}`;
  bulkStatus.disabled = commonNextStatuses.length === 0;
  if (commonNextStatuses.includes(previousBulkStatus)) bulkStatus.value = previousBulkStatus;
  $("#apply-order-status").disabled = selectedOrderIds.size === 0 || !bulkStatus.value;
  $("#orders-table").innerHTML = visible.map((order) => {
    const status = String(order.displayStatus || order.status || "").toLowerCase();
    const orderStatus = String(order.status || "").toLowerCase();
    const nextStatuses = orderTransitions[orderStatus] || [];
    const itemList = order.items?.length
      ? `<ul class="order-item-list">${order.items.map((item) => `<li><small>SKU ${escapeHtml(item.sku)} · Qty ${item.quantity}</small></li>`).join("")}</ul>`
      : "No item details";
    const shipTo = [order.shipping_state, order.shipping_city, order.shipping_postal_code]
      .filter(Boolean).map(escapeHtml).join(" · ");
    const stateControl = orderStatus === "ready_for_pickup"
      ? `<button type="button" class="secondary order-state-action" data-book-order-pickup="${escapeHtml(order.id)}" ${order.canShip ? "" : "disabled"}>Book pickup</button>`
      : nextStatuses.length
        ? `<div class="order-state-controls"><select data-next-order-status="${escapeHtml(order.id)}" aria-label="Change state for order ${escapeHtml(order.order_number || order.id)}"><option value="">Change state</option>${nextStatuses.map((next) => `<option value="${next}">${escapeHtml(statusLabel(next))}</option>`).join("")}</select></div>`
        : `<span class="order-state-complete">${order.exchange_status ? "Manage exchange in details" : "No further states"}</span>`;
    return `<tr>
      <td><input type="checkbox" data-select-order="${escapeHtml(order.id)}" aria-label="Select order ${escapeHtml(order.order_number || order.id)}" ${selectedOrderIds.has(String(order.id)) ? "checked" : ""} /></td>
      <td><strong>#${escapeHtml(order.order_number || order.id)}</strong></td>
      <td><span class="order-status-label ${statusColor(status)}">${escapeHtml(statusLabel(status))}</span></td>
      <td><div class="order-state-cell">${stateControl}</div></td>
      <td>${itemList}</td>
      <td>${escapeHtml(order.warehouse || "Not assigned")}</td>
      <td><strong>${escapeHtml(order.name || "Customer")}</strong><br />${shipTo || "Address incomplete"}</td>
      <td><button type="button" class="secondary order-icon-button" data-open-order-detail="${escapeHtml(order.id)}" aria-label="View order ${escapeHtml(order.order_number || order.id)} details" title="View details">ⓘ</button></td>
      <td><button type="button" class="secondary order-icon-button" data-print-order-label="${escapeHtml(order.id)}" aria-label="Print shipping label for order ${escapeHtml(order.order_number || order.id)}" title="Print shipping label" ${order.tracking_number ? "" : "disabled"}>▣</button></td>
    </tr>`;
  }).join("") || `<tr><td colspan="9">No orders match these filters.</td></tr>`;
}

const orderTransitions = {
  new: ["processing", "rejected"],
  processing: ["ready_for_pickup"],
  pickup_scheduled: ["picked_up"],
  picked_up: ["shipping_in_transit"],
  shipping_in_transit: ["reached_destination"],
  reached_destination: ["out_for_delivery"],
  out_for_delivery: ["delivered", "delivery_rescheduled", "delivery_failed"],
  delivery_rescheduled: ["out_for_delivery", "delivery_failed"],
  delivery_failed: ["delivery_rescheduled", "returning_to_origin"],
  returning_to_origin: ["return_in_transit"],
  return_in_transit: ["reached_origin_hub"],
  reached_origin_hub: ["returned"],
  returned: ["inspect"],
  inspect: ["damaged", "refurbish", "restock"],
  damaged: ["refurbish", "restock"],
  refurbish: ["restock"],
};

const exchangeTransitions = {
  exchange_requested: ["exchange_approved", "exchange_rejected"],
  exchange_approved: ["scheduled_for_pickup"],
  scheduled_for_pickup: ["pickup_rescheduled", "picked_up_returning_to_origin"],
  pickup_rescheduled: ["scheduled_for_pickup", "picked_up_returning_to_origin"],
  picked_up_returning_to_origin: ["reached_origin"],
  reached_origin: ["inspect"],
  inspect: ["damaged", "refurbish", "restock"],
};

function renderOrderDetails(order) {
  const items = order.items?.length
    ? `<ul class="order-item-list">${order.items.map((item) => `<li><strong>${escapeHtml(item.name)}</strong><br /><small>SKU ${escapeHtml(item.sku)}${item.size ? ` · Size ${escapeHtml(item.size)}` : ""}${item.colour ? ` · ${escapeHtml(item.colour)}` : ""} · Qty ${item.quantity} · ₹${Number(item.unitPrice).toLocaleString("en-IN", { minimumFractionDigits: 2 })} each · Line total ₹${Number(item.lineTotal).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</small></li>`).join("")}</ul>`
    : "<p>No item details</p>";
  const history = order.statusHistory?.length
    ? `<ol class="order-detail-history">${order.statusHistory.map((entry) => `<li><strong>${escapeHtml(statusLabel(entry.status))}</strong> · ${escapeHtml(displayDate(entry.created_at))}<br /><small>${escapeHtml(entry.actor)}${entry.note ? ` · ${escapeHtml(entry.note)}` : ""}</small></li>`).join("")}</ol>`
    : "<p>No status history available.</p>";
  const currentStatus = String(order.status || "").toLowerCase();
  const nextStatuses = orderTransitions[currentStatus] || [];
  const statusControl = currentStatus === "ready_for_pickup"
    ? `<button type="button" data-detail-book-pickup="${escapeHtml(order.id)}" ${order.canShip ? "" : "disabled"}>Book Delhivery pickup</button>`
    : nextStatuses.length
      ? `<label>Next status<select data-detail-next-status>${nextStatuses.map((status) => `<option value="${status}">${escapeHtml(statusLabel(status))}</option>`).join("")}</select></label><button type="button" data-detail-advance="${escapeHtml(order.id)}">Update status</button>`
      : "";
  const exchanges = order.exchanges?.length
    ? order.exchanges.map((exchange) => {
      const next = exchangeTransitions[exchange.status] || [];
      const itemsHtml = exchange.items.map((item) => `<li>${escapeHtml(item.name)} · SKU ${escapeHtml(item.sku)} · Qty ${item.quantity}</li>`).join("");
      return `<article class="order-detail-card order-detail-wide"><h3>Exchange #${exchange.id} · ${escapeHtml(statusLabel(exchange.status))}</h3>
        <p>${escapeHtml(exchange.reason)}</p><ul>${itemsHtml}</ul>
        ${exchange.inspection_result ? `<p>Inspection: ${escapeHtml(statusLabel(exchange.inspection_result))}</p>` : ""}
        ${exchange.replacement_order_id ? `<p>Replacement order #${escapeHtml(exchange.replacement_order_id)}</p>` : ""}
        ${next.length ? `<div class="order-exchange-actions"><label>Next exchange status<select data-exchange-next="${exchange.id}">${next.map((status) => `<option value="${status}">${escapeHtml(statusLabel(status))}</option>`).join("")}</select></label><button type="button" data-exchange-advance="${exchange.id}">Update exchange</button></div>` : ""}
      </article>`;
    }).join("")
    : "";
  const exchangeForm = currentStatus === "delivered" && !order.exchanges?.some((exchange) => exchange.status !== "exchange_rejected")
    ? `<form class="order-detail-card order-detail-wide" data-exchange-form="${escapeHtml(order.id)}"><h3>Request an exchange</h3>
       <label>Reason <input name="reason" maxlength="500" required /></label>
       <div class="exchange-item-options">${order.items.map((item) => `<label><input type="checkbox" name="exchangeItem" value="${escapeHtml(item.order_item_id)}" /><span>${escapeHtml(item.name)} · ${escapeHtml(item.sku)}</span><input type="number" name="quantity-${escapeHtml(item.order_item_id)}" min="1" max="${item.quantity}" value="${item.quantity}" aria-label="Exchange quantity for ${escapeHtml(item.name)}" /></label>`).join("")}</div>
       <button type="submit">Request exchange</button></form>`
    : "";
  const address = [order.shipping_address, order.shipping_state, order.shipping_city, order.shipping_postal_code]
    .filter(Boolean).map(escapeHtml).join("<br />");
  $("#order-detail-title").textContent = `Order #${order.order_number || order.id}`;
  const refundNotice = currentStatus === "rejected" && String(order.payment_status).toLowerCase() === "paid"
    ? `<p class="notice" role="status">Payment is still captured. Process any required refund separately.</p>`
    : "";
  $("#order-detail-content").innerHTML = `${refundNotice}
    <div class="order-detail-grid">
      <article class="order-detail-card"><h3>Order</h3><p>Status: <span class="order-status-label ${statusColor(currentStatus)}">${escapeHtml(statusLabel(currentStatus))}</span></p><p>Placed: ${escapeHtml(displayDate(order.created_at))}</p><p>Payment: ${escapeHtml(statusLabel(order.payment_status))}</p><p>Total: ₹${Number(order.total).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</p>${statusControl}</article>
      <article class="order-detail-card"><h3>Customer</h3><p><strong>${escapeHtml(order.name)}</strong></p><p>${escapeHtml(order.email)}</p><p>${escapeHtml(order.phone)}</p><h3>Ship to</h3><p>${address || "Address incomplete"}</p></article>
      <article class="order-detail-card order-detail-wide"><h3>Items</h3>${items}</article>
      <article class="order-detail-card"><h3>Warehouse</h3><p>${escapeHtml(order.warehouse || "Not assigned")}</p>${order.warehouseId ? `<p>Location ID ${escapeHtml(order.warehouseId)}</p>` : ""}<button type="button" class="secondary" data-detail-recheck="${escapeHtml(order.id)}">Recheck stock</button></article>
      <article class="order-detail-card"><h3>Shipment</h3><p>${escapeHtml(statusLabel(order.shipment_status))}</p><p>Tracking: ${escapeHtml(order.tracking_number || "Not booked")}</p>${order.tracking_number ? `<button type="button" class="secondary" data-print-order-label="${escapeHtml(order.id)}">Print shipping label</button>` : ""}</article>
      <article class="order-detail-card order-detail-wide"><h3>Status history</h3>${history}</article>
      ${exchanges}${exchangeForm}
    </div>`;
  const dialog = $("#order-detail-dialog");
  dialog.dataset.orderId = String(order.id);
  if (!dialog.open) dialog.showModal();
}

async function openOrderDetails(orderId) {
  const order = await api(`/admin/orders/${encodeURIComponent(orderId)}`);
  renderOrderDetails(order);
}

async function loadOrders() {
  orders = await api("/admin/orders");
  const knownIds = new Set(orders.map((order) => String(order.id)));
  for (const id of selectedOrderIds) {
    if (!knownIds.has(id)) selectedOrderIds.delete(id);
  }
  renderOrders();
}

async function loadCases() {
  const cases = await api("/admin/cases");
  $("#cases-table").innerHTML = cases.map((item) => `<tr>
    <td>#${item.id}</td><td>${escapeHtml(item.name)}<br />${escapeHtml(item.email)}</td>
    <td>${escapeHtml(item.subject)}${item.orderNumber ? `<br /><small>Order ${escapeHtml(item.orderNumber)}</small>` : ""}</td>
    <td>${escapeHtml(item.message)}</td><td><select data-case-status="${item.id}">
      ${["open", "in_progress", "resolved"].map((status) => `<option value="${status}" ${item.status === status ? "selected" : ""}>${status.replace("_", " ")}</option>`).join("")}
    </select></td><td>${displayDate(item.created_at)}</td>
  </tr>`).join("") || `<tr><td colspan="6">No service cases yet.</td></tr>`;
}

async function loadOverview() {
  const overview = await api("/admin/overview");
  $("#metric-revenue").textContent = `₹${Number(overview.revenueToday).toLocaleString("en-IN", { minimumFractionDigits: 2 })}`;
  $("#metric-orders").textContent = overview.ordersToday.toLocaleString("en-IN");
  $("#metric-pending").textContent = overview.pendingPayments.toLocaleString("en-IN");
  $("#metric-cases").textContent = overview.openCases.toLocaleString("en-IN");
  $("#metric-customers").textContent = overview.customerCount.toLocaleString("en-IN");
  $("#metric-stock").textContent = overview.unitsInStock.toLocaleString("en-IN");
  $("#dashboard-orders-table").innerHTML = overview.recentOrders.map((order) => `<tr>
    <td><strong>${escapeHtml(order.id)}</strong></td>
    <td>${escapeHtml(order.name)}<br /><small>${escapeHtml(order.email)}</small></td>
    <td>₹${Number(order.total).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</td>
    <td>${escapeHtml(order.payment_status)}</td>
    <td>${displayDate(order.created_at)}</td>
  </tr>`).join("") || `<tr><td colspan="5">No orders yet. New orders will appear here.</td></tr>`;
  $("#low-stock-list").innerHTML = overview.lowStock.map((item) => `<div class="low-stock-row">
    <div>${escapeHtml(item.name)}<small>${escapeHtml(item.id)}</small></div>
    <span class="stock-quantity">${item.quantity} left</span>
  </div>`).join("") || `<p>All active products are above the low-stock threshold.</p>`;
  $("#dashboard-updated").textContent = `Last updated ${new Date(overview.updatedAt).toLocaleTimeString()}`;
}

async function loadModules() {
  moduleRegistry = (await api("/admin/modules")).map((module) => ({
    ...module,
    id: String(module.id),
  }));
  const installedCount = moduleRegistry.filter((module) => module.installed).length;
  $("#module-count").textContent = `${installedCount} of ${moduleRegistry.length} enabled`;
  $("#module-grid").innerHTML = moduleRegistry.map((module) => {
    const configFields = moduleSettingFields[module.key] || [];
    const status = module.kind === "integration" && module.installed && !module.configured
      ? "Enabled · credentials needed"
      : module.installed
        ? "Installed and enabled"
        : "Available to install";
    const action = module.kind === "core"
      ? `<button class="secondary" disabled>Core module</button>`
      : module.installed
        ? `<div class="module-actions">${configFields.length ? `<button class="secondary" data-edit-module="${escapeHtml(module.id)}">Edit settings</button>` : ""}<button class="secondary" data-uninstall-module="${escapeHtml(module.id)}">Disable</button></div>`
        : `<button data-install-module="${escapeHtml(module.id)}">Install</button>`;
    return `<article class="module-card">
      <div class="module-card-header"><h3>${escapeHtml(module.name)}</h3><span class="module-badge ${module.installed && module.configured ? "ready" : ""}">${escapeHtml(module.kind)}</span></div>
      <p>${escapeHtml(module.description)}</p>
      <div class="module-card-footer"><span class="module-badge ${module.installed && module.configured ? "ready" : ""}">${escapeHtml(status)}</span>${action}</div>
    </article>`;
  }).join("");
}

function openModuleSettings(moduleId) {
  const module = moduleRegistry.find((item) => item.id === moduleId);
  const fields = moduleSettingFields[module?.key];
  if (!module?.installed || !fields) {
    notify("Install the integration before editing its settings.", true);
    activateSection("modules");
    return;
  }
  editingModuleId = moduleId;
  $("#module-settings-title").textContent = `${module.name} settings`;
  $("#module-settings-intro").textContent = `Configure ${module.name}. Saved secrets are never displayed; leave a field blank to keep its current value.`;
  $("#module-settings-fields").innerHTML = fields.map((field) => `
    <div class="module-setting-field">
      <label for="module-setting-${field.key}">${escapeHtml(field.label)}</label>
      <input id="module-setting-${field.key}" type="${field.type}" data-setting="${field.key}" autocomplete="off" value="${field.type === "password" ? "" : escapeHtml(module.settings?.[field.key] || "")}" ${field.type === "password" ? "placeholder=\"Saved value is hidden\"" : ""} />
      ${field.type === "password" && module.configuredSettings?.includes(field.key) ? `<small class="module-setting-saved">A saved value is configured. Enter a replacement or choose Clear.</small>` : ""}
      <label class="module-clear-setting"><input type="checkbox" data-clear-setting="${field.key}" /> Clear saved ${escapeHtml(field.label.toLowerCase())}</label>
    </div>`).join("");
  $("#module-settings-form button[type='submit']").disabled = false;
  activateSection("module-settings");
  $("#module-settings-fields input:not([type='checkbox'])")?.focus();
}

function openProductEdit(productId) {
  const product = products.find((item) => item.id === productId);
  if (!product) {
    notify("That product could not be found.", true);
    return;
  }
  editingProductId = product.id;
  $("#product-edit-title").textContent = `Edit ${product.name}`;
  const form = $("#product-edit-form");
  form.elements.name.value = product.name;
  form.elements.price.value = Number(product.price).toFixed(2);
  activateSection("product-edit");
  form.elements.name.focus();
}

async function loadWorkspace() {
  $("#login-panel").hidden = true;
  $("#workspace").hidden = false;
  try {
    activateSection("overview");
    await Promise.all([loadProducts(), loadInventory(), loadCatalogTaxonomy(), loadOrders(), loadCases(), loadOverview(), loadModules()]);
    clearInterval(dashboardTimer);
    dashboardTimer = setInterval(() => {
      if (!document.hidden && token && !$("#workspace").hidden) {
        loadOverview().catch((error) => notify(`Dashboard refresh failed: ${error.message}`, true));
      }
    }, 15000);
  } catch (error) {
    clearInterval(dashboardTimer);
    $("#login-panel").hidden = false;
    $("#workspace").hidden = true;
    $("#login-message").textContent = error.message;
    sessionStorage.removeItem("dasata-admin-token");
    token = "";
  }
}

function activateSection(name) {
  if (name === "catalog") name = "catalog-list";
  if (!sectionTitles[name]) return;
  const isCatalogPage = ["catalog-list", "product-list", "product-create"].includes(name);
  const isModuleSettingsPage = name === "module-settings";
  const activeSection = isCatalogPage || name === "product-edit" ? "catalog" : isModuleSettingsPage ? "modules" : name;
  $$(".tabs button").forEach((button) => button.classList.toggle("active", button.dataset.section === activeSection));
  $$("[data-panel]").forEach((panel) => { panel.hidden = panel.dataset.panel !== name; });
  $("#catalog-subnav").hidden = !isCatalogPage;
  $$("#catalog-subnav [data-catalog-page]").forEach((button) => {
    const active = button.dataset.catalogPage === name;
    button.classList.toggle("active", active);
    button.setAttribute("aria-current", active ? "page" : "false");
  });
  $(".live-status").hidden = name !== "overview";
  $("#page-title").textContent = isModuleSettingsPage
    ? $("#module-settings-title").textContent
    : sectionTitles[name];
}

$("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  token = $("#admin-token").value.trim();
  sessionStorage.setItem("dasata-admin-token", token);
  await loadWorkspace();
});

$("#toggle-sidebar").addEventListener("click", (event) => {
  const collapsed = $("#workspace").classList.toggle("sidebar-collapsed");
  const label = collapsed ? "Expand sidebar" : "Collapse sidebar";
  event.currentTarget.setAttribute("aria-expanded", String(!collapsed));
  event.currentTarget.setAttribute("aria-label", label);
  event.currentTarget.title = label;
});

$("#sign-out").addEventListener("click", () => {
  clearInterval(dashboardTimer);
  sessionStorage.removeItem("dasata-admin-token");
  token = "";
  $("#admin-token").value = "";
  $("#workspace").hidden = true;
  $("#login-panel").hidden = false;
});

document.addEventListener("click", async (event) => {
  const removeVariant = event.target.closest("[data-remove-variant]");
  if (removeVariant) {
    removeVariant.closest("tr").remove();
    if (!$("#variant-rows").children.length) addVariantRow();
    return;
  }
  const button = event.target.closest("[data-section]");
  const catalogPageButton = event.target.closest("[data-catalog-page]");
  const editModuleButton = event.target.closest("[data-edit-module]");
  const editProductButton = event.target.closest("[data-edit-product]");
  if (!button && !catalogPageButton && !editModuleButton && !editProductButton) return;
  if (editModuleButton) {
    event.preventDefault();
    openModuleSettings(editModuleButton.dataset.editModule);
    return;
  }
  if (editProductButton) {
    event.preventDefault();
    openProductEdit(editProductButton.dataset.editProduct);
    return;
  }
  event.preventDefault();
  const section = catalogPageButton?.dataset.catalogPage
    || (button.dataset.section === "catalog" ? "catalog-list" : button.dataset.section);
  if (section === "product-create" && selectedGenre !== "all"
    && $("#product-genre").querySelector(`option[value="${CSS.escape(selectedGenre)}"]`)) {
    $("#product-genre").value = selectedGenre;
    renderCategoryOptions();
  }
  activateSection(section);
  if (section === "product-create") $("#product-form").querySelector('[name="name"]').focus();
  try {
    if (section === "overview") await loadOverview();
    if (["catalog-list", "product-list", "product-create"].includes(section)) await loadProducts();
    if (section === "inventory" || section === "warehouses") await loadInventory();
    if (section === "orders") await loadOrders();
    if (section === "support") await loadCases();
    if (section === "modules") await loadModules();
  } catch (error) {
    notify(error.message, true);
  }
});

$("#product-genre").addEventListener("change", renderCategoryOptions);
$("#stock-sku").addEventListener("change", syncSelectedStockProduct);
$("#add-variant").addEventListener("click", () => addVariantRow());
$("#catalog-add-genre").addEventListener("click", () => {
  const form = $("#catalog-genre-form");
  const shouldOpen = form.hidden;
  $("#catalog-category-form").hidden = true;
  form.hidden = !shouldOpen;
  if (shouldOpen) $("#catalog-genre-name").focus();
});
$("#catalog-genre-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("#catalog-genre-name").value.trim();
  if (!name) return;
  const submit = event.currentTarget.querySelector('[type="submit"]');
  submit.disabled = true;
  try {
    const genre = await api("/admin/catalog/genres", {
      method: "POST",
      body: JSON.stringify({ name }),
    });
    selectedGenre = String(genre.id);
    selectedCategory = "all";
    selectedProductId = "all";
    expandedGenres.add(String(genre.id));
    $("#catalog-genre-name").value = "";
    event.currentTarget.hidden = true;
    await loadCatalogTaxonomy();
    renderCatalogTree();
    renderCatalogProducts();
    $("#product-genre").value = String(genre.id);
    renderCategoryOptions();
    notify(`Genre "${genre.name}" added.`);
  } catch (error) {
    notify(error.message, true);
  } finally {
    submit.disabled = false;
  }
});
$("#catalog-add-category").addEventListener("click", () => {
  const availableGenre = taxonomy.genres.find((genre) => genre.id === selectedGenre)
    || taxonomy.genres.find((genre) => genre.slug !== "unassigned");
  if (!availableGenre) {
    notify("Add a genre before creating a category.", true);
    return;
  }
  const form = $("#catalog-category-form");
  const shouldOpen = form.hidden;
  $("#catalog-genre-form").hidden = true;
  $("#catalog-category-genre").value = availableGenre.id;
  form.hidden = !shouldOpen;
  if (shouldOpen) $("#catalog-category-name").focus();
});
$("#catalog-category-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const genreId = $("#catalog-category-genre").value;
  const name = $("#catalog-category-name").value.trim();
  if (!genreId || !name) return;
  const submit = event.currentTarget.querySelector('[type="submit"]');
  submit.disabled = true;
  try {
    const category = await api("/admin/catalog/categories", {
      method: "POST",
      body: JSON.stringify({ genreId: Number(genreId), name }),
    });
    selectedGenre = genreId;
    selectedCategory = String(category.id);
    selectedProductId = "all";
    expandedGenres.add(genreId);
    expandedCategories.add(String(category.id));
    $("#catalog-category-name").value = "";
    event.currentTarget.hidden = true;
    await loadCatalogTaxonomy();
    renderCatalogTree();
    renderCatalogProducts();
    $("#product-genre").value = genreId;
    renderCategoryOptions();
    $("#product-category").value = category.name;
    notify(`Category "${category.name}" added under ${taxonomy.genres.find((genre) => genre.id === genreId)?.name || "genre"}.`);
  } catch (error) {
    notify(error.message, true);
  } finally {
    submit.disabled = false;
  }
});
$("#catalog-search").addEventListener("input", renderCatalogProducts);
$("#catalog-tree").addEventListener("click", (event) => {
  const treeProduct = event.target.closest("[data-tree-product]");
  if (treeProduct) {
    selectedGenre = treeProduct.dataset.treeGenre;
    selectedCategory = treeProduct.dataset.treeCategory;
    selectedProductId = treeProduct.dataset.treeProduct;
    renderCatalogTree();
    renderCatalogProducts();
    activateSection("product-list");
    return;
  }
  const expand = event.target.closest("[data-expand-genre]");
  if (expand) {
    const genreId = expand.dataset.expandGenre;
    if (expandedGenres.has(genreId)) expandedGenres.delete(genreId);
    else expandedGenres.add(genreId);
    renderCatalogTree();
    return;
  }
  const expandCategory = event.target.closest("[data-expand-category]");
  if (expandCategory) {
    const categoryId = expandCategory.dataset.expandCategory;
    if (expandedCategories.has(categoryId)) expandedCategories.delete(categoryId);
    else expandedCategories.add(categoryId);
    renderCatalogTree();
    return;
  }
  if (event.target.closest("[data-tree-all]")) {
    selectedGenre = "all";
    selectedCategory = "all";
    selectedProductId = "all";
  } else {
    const category = event.target.closest("[data-tree-category]");
    const genre = event.target.closest("[data-tree-genre]");
    if (category) {
      selectedGenre = category.dataset.treeGenre;
      selectedCategory = category.dataset.treeCategory;
      selectedProductId = "all";
    } else if (genre) {
      selectedGenre = genre.dataset.treeGenre;
      selectedCategory = "all";
      selectedProductId = "all";
      expandedGenres.add(selectedGenre);
    } else {
      return;
    }
  }
  renderCatalogTree();
  renderCatalogProducts();
  activateSection("product-list");
});
$("#add-genre").addEventListener("click", async () => {
  const name = window.prompt("New genre name");
  if (name === null || !name.trim()) return;
  try {
    const genre = await api("/admin/catalog/genres", {
      method: "POST",
      body: JSON.stringify({ name: name.trim() }),
    });
    await loadCatalogTaxonomy();
    $("#product-genre").value = String(genre.id);
    renderCategoryOptions();
    notify(`Genre "${genre.name}" added.`);
  } catch (error) {
    notify(error.message, true);
  }
});

$("#add-category").addEventListener("click", async () => {
  const genreId = $("#product-genre").value;
  if (!genreId) {
    notify("Choose a genre before adding a category.", true);
    return;
  }
  const name = window.prompt("New category name");
  if (name === null || !name.trim()) return;
  try {
    const category = await api("/admin/catalog/categories", {
      method: "POST",
      body: JSON.stringify({ genreId: Number(genreId), name: name.trim() }),
    });
    await loadCatalogTaxonomy();
    $("#product-genre").value = genreId;
    renderCategoryOptions();
    $("#product-category").value = category.name;
    notify(`Category "${category.name}" added.`);
  } catch (error) {
    notify(error.message, true);
  }
});

$("#product-images").addEventListener("input", refreshImagePreview);
$("#product-image-files").addEventListener("change", async (event) => {
  const input = event.currentTarget;
  input.disabled = true;
  try {
    const existing = $("#product-images").value.split(/\r?\n/).map((url) => url.trim()).filter(Boolean);
    const uploaded = [];
    for (const file of input.files) uploaded.push(await uploadImage(file));
    $("#product-images").value = [...existing, ...uploaded].join("\n");
    refreshImagePreview();
    notify(`${uploaded.length} product image${uploaded.length === 1 ? "" : "s"} uploaded.`);
  } catch (error) { notify(error.message, true); }
  finally { input.value = ""; input.disabled = false; }
});

$("#refresh-dashboard").addEventListener("click", async () => {
  try {
    await loadOverview();
    notify("Dashboard refreshed.");
  } catch (error) {
    notify(`Dashboard refresh failed: ${error.message}`, true);
  }
});

$("#module-grid").addEventListener("click", async (event) => {
  const installButton = event.target.closest("[data-install-module]");
  const uninstallButton = event.target.closest("[data-uninstall-module]");
  const button = installButton || uninstallButton;
  if (!button) return;
  button.disabled = true;
  try {
    const install = Boolean(installButton);
    await api(`/admin/modules/${install ? "install" : "uninstall"}`, {
      method: "POST",
      body: JSON.stringify({ id: Number(button.dataset[install ? "installModule" : "uninstallModule"]) }),
    });
    await loadModules();
    notify(install ? "Module enabled. Use Edit settings to configure this integration." : "Integration module disabled.");
  } catch (error) {
    notify(error.message, true);
  } finally {
    button.disabled = false;
  }
});

$("#product-edit-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    await api(`/admin/products/${encodeURIComponent(editingProductId)}`, {
      method: "PATCH",
      body: JSON.stringify({ name: form.elements.name.value.trim(), price: form.elements.price.value }),
    });
    await loadProducts();
    editingProductId = "";
    activateSection("product-list");
    notify("Product updated.");
  } catch (error) {
    notify(error.message, true);
  } finally {
    button.disabled = false;
  }
});

$("#product-edit-cancel").addEventListener("click", () => {
  editingProductId = "";
  $("#product-edit-form").reset();
  activateSection("product-list");
});

$("#module-settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button[type="submit"]');
  const settings = {};
  const clear = [];
  $$("#module-settings-fields [data-setting]").forEach((input) => {
    const key = input.dataset.setting;
    const clearSetting = $(`[data-clear-setting="${key}"]`, $("#module-settings-fields"));
    if (clearSetting.checked) clear.push(key);
    else if (input.value.trim()) settings[key] = input.value.trim();
  });
  button.disabled = true;
  try {
    const result = await api("/admin/modules/configure", {
      method: "POST",
        body: JSON.stringify({ id: Number(editingModuleId), settings, clear }),
    });
    await loadModules();
    form.reset();
    activateSection("modules");
    notify(result.configured ? "Module settings saved. The integration is configured." : "Module settings saved. Add any remaining required credentials.");
  } catch (error) {
    notify(error.message, true);
    button.disabled = false;
  }
});

$("#module-settings-cancel").addEventListener("click", async () => {
  $("#module-settings-form").reset();
  activateSection("modules");
  await loadModules().catch((error) => notify(error.message, true));
});

$("#module-settings-back").addEventListener("click", async () => {
  $("#module-settings-form").reset();
  activateSection("modules");
  await loadModules().catch((error) => notify(error.message, true));
});

$("#module-settings-form").addEventListener("reset", () => {
  editingModuleId = "";
});

$("#product-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const form = event.currentTarget;
    const product = formObject(form);
    product.genreId = Number(product.genreId);
    product.images = product.images.split(/\r?\n/).map((url) => url.trim()).filter(Boolean);
    product.variants = $$("#variant-rows tr").map((row) => {
      const field = (name) => row.querySelector(`[data-field="${name}"]`).value.trim();
      return {
        sku: field("sku"),
        size: field("size"),
        color: field("color"),
        cost: field("cost"),
        mrp: field("mrp"),
        price: field("price"),
        stockByWarehouse: Object.fromEntries(
          $$("[data-warehouse-id]", row).map((input) => [input.dataset.warehouseId, Number(input.value)]),
        ),
      };
    });
    const created = await api("/admin/products", { method: "POST", body: JSON.stringify(product) });
    event.currentTarget.reset();
    await Promise.all([loadProducts(), loadInventory()]);
    $("#variant-rows").replaceChildren();
    addVariantRow();
    $("#image-preview").replaceChildren();
    selectedGenre = String(product.genreId);
    selectedCategory = products.find((item) => item.id === String(created.id))?.catalogCategoryId || "all";
    selectedProductId = String(created.id);
    renderCatalogTree();
    renderCatalogProducts();
    activateSection("product-list");
    notify("Product added with SKU variants and location stock.");
  } catch (error) { notify(error.message, true); }
});

$("#products-table").addEventListener("click", async (event) => {
  const toggle = event.target.closest("[data-toggle-product]");
  if (toggle) {
    const product = products.find((item) => item.id === toggle.dataset.toggleProduct);
    if (!product) return;
    try {
      await api(`/admin/products/${encodeURIComponent(product.id)}`, { method: "PATCH", body: JSON.stringify({ active: !product.active }) });
      await loadProducts();
      notify("Catalog visibility updated.");
    } catch (error) { notify(error.message, true); }
  }
});

$("#stock-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const adjustment = formObject(event.currentTarget);
    adjustment.productId = Number(adjustment.productId);
    adjustment.warehouseId = Number(adjustment.warehouseId);
    await api("/admin/inventory/adjust", { method: "POST", body: JSON.stringify(adjustment) });
    event.currentTarget.reset();
    await loadInventory();
    notify("Stock movement recorded.");
  } catch (error) { notify(error.message, true); }
});

$("#warehouse-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/admin/warehouses", { method: "POST", body: JSON.stringify(formObject(event.currentTarget)) });
    event.currentTarget.reset();
    await Promise.all([loadInventory(), loadProducts()]);
    notify("Location added with zero stock for each SKU.");
  } catch (error) { notify(error.message, true); }
});

$("#case-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const newCase = formObject(event.currentTarget);
    if (newCase.orderId) newCase.orderId = Number(newCase.orderId);
    await api("/admin/cases", { method: "POST", body: JSON.stringify(newCase) });
    event.currentTarget.reset();
    await loadCases();
    notify("Customer-service case created.");
  } catch (error) { notify(error.message, true); }
});

$("#cases-table").addEventListener("change", async (event) => {
  const select = event.target.closest("[data-case-status]");
  if (!select) return;
  try {
    await api(`/admin/cases/${select.dataset.caseStatus}`, { method: "PATCH", body: JSON.stringify({ status: select.value }) });
    notify("Case status updated.");
  } catch (error) { notify(error.message, true); }
});

$("#order-filters").addEventListener("input", renderOrders);
$("#order-filters").addEventListener("change", renderOrders);
$("#order-filters").addEventListener("reset", () => setTimeout(renderOrders, 0));
$("#bulk-order-status").addEventListener("change", renderOrders);
$("#toggle-order-status-filters").addEventListener("click", (event) => {
  const fieldset = $("#order-status-filters");
  const open = fieldset.classList.toggle("open");
  event.currentTarget.setAttribute("aria-expanded", String(open));
  event.currentTarget.setAttribute("aria-pressed", String(open));
});

$("#select-visible-orders").addEventListener("change", (event) => {
  for (const order of filteredOrders()) {
    if (event.currentTarget.checked) selectedOrderIds.add(String(order.id));
    else selectedOrderIds.delete(String(order.id));
  }
  renderOrders();
});

$("#orders-table").addEventListener("change", async (event) => {
  const statusSelect = event.target.closest("[data-next-order-status]");
  if (statusSelect) {
    const status = statusSelect.value;
    if (!status) return;
    statusSelect.disabled = true;
    try {
      await api(`/admin/orders/${encodeURIComponent(statusSelect.dataset.nextOrderStatus)}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      });
      notify(`Order marked ${statusLabel(status).toLowerCase()}.`);
      await loadOrders();
    } catch (error) {
      notify(error.message, true);
      renderOrders();
    }
    return;
  }
  const checkbox = event.target.closest("[data-select-order]");
  if (!checkbox) return;
  const id = checkbox.dataset.selectOrder;
  if (checkbox.checked) selectedOrderIds.add(id);
  else selectedOrderIds.delete(id);
  renderOrders();
});

$("#apply-order-status").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const status = $("#bulk-order-status").value;
  if (!status || !selectedOrderIds.size) return;
  button.disabled = true;
  try {
    const result = await api("/admin/orders", {
      method: "PATCH",
      body: JSON.stringify({ orderIds: [...selectedOrderIds].map(Number), status }),
    });
    selectedOrderIds.clear();
    $("#bulk-order-status").value = "";
    await loadOrders();
    notify(`${result.updatedCount} orders marked ${statusLabel(status).toLowerCase()}.`);
  } catch (error) {
    notify(error.message, true);
    renderOrders();
  }
});

$("#export-orders").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const query = new URLSearchParams({ ids: [...selectedOrderIds].join(",") });
    const response = await fetch(`${API}/admin/orders/export.csv?${query}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      const payload = await response.json();
      throw new Error(payload.error?.message || "Could not export orders.");
    }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "orders.csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    notify(`${selectedOrderIds.size} selected orders exported to CSV.`);
  } catch (error) {
    notify(error.message, true);
  } finally {
    button.disabled = false;
  }
});

async function printOrderLabels(ids, button) {
  button.disabled = true;
  try {
    const query = new URLSearchParams({ ids: ids.join(",") });
    const response = await fetch(`${API}/admin/orders/labels.pdf?${query}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      const payload = await response.json();
      throw new Error(payload.error?.message || "Could not retrieve shipping labels.");
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const popup = window.open(url, "_blank");
    if (popup) {
      popup.opener = null;
    } else {
      const link = document.createElement("a");
      link.href = url;
      link.download = "shipping-labels.pdf";
      link.click();
    }
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
    notify(`Shipping label PDF opened for ${ids.length} order${ids.length === 1 ? "" : "s"}.`);
  } catch (error) {
    notify(error.message, true);
  } finally {
    button.disabled = false;
    renderOrders();
  }
}

$("#print-order-labels").addEventListener("click", (event) => {
  const ids = [...selectedOrderIds].filter((id) => orders.some((order) => String(order.id) === id && order.tracking_number));
  void printOrderLabels(ids, event.currentTarget);
});

$("#orders-table").addEventListener("click", async (event) => {
  const detailButton = event.target.closest("[data-open-order-detail]");
  const labelButton = event.target.closest("[data-print-order-label]");
  const bookPickupButton = event.target.closest("[data-book-order-pickup]");
  if (bookPickupButton) {
    bookPickupButton.disabled = true;
    try {
      const result = await api("/shipments/delhivery", {
        method: "POST",
        body: JSON.stringify({ orderId: Number(bookPickupButton.dataset.bookOrderPickup) }),
      });
      notify(`Pickup booked. Tracking number: ${result.trackingNumber}`);
      await loadOrders();
    } catch (error) {
      notify(error.message, true);
      renderOrders();
    }
  }
  if (detailButton) {
    try { await openOrderDetails(detailButton.dataset.openOrderDetail); }
    catch (error) { notify(error.message, true); }
  }
  if (labelButton) void printOrderLabels([labelButton.dataset.printOrderLabel], labelButton);
});

$("#close-order-details").addEventListener("click", () => $("#order-detail-dialog").close());

$("#order-detail-dialog").addEventListener("click", async (event) => {
  const recheck = event.target.closest("[data-detail-recheck]");
  const advance = event.target.closest("[data-detail-advance]");
  const bookPickup = event.target.closest("[data-detail-book-pickup]");
  const exchangeAdvance = event.target.closest("[data-exchange-advance]");
  const printLabel = event.target.closest("[data-print-order-label]");
  const refreshDetails = async (orderId) => {
    await loadOrders();
    await openOrderDetails(orderId);
  };
  try {
    if (recheck) {
      recheck.disabled = true;
      const result = await api(`/admin/orders/${recheck.dataset.detailRecheck}/recheck`, { method: "POST" });
      notify(result.canShip ? `Stock confirmed at ${result.warehouse}.` : result.shipabilityReasons.join(" "));
      await refreshDetails(recheck.dataset.detailRecheck);
    } else if (advance) {
      advance.disabled = true;
      const status = $("[data-detail-next-status]", $("#order-detail-content")).value;
      await api(`/admin/orders/${advance.dataset.detailAdvance}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      });
      notify(`Order marked ${statusLabel(status).toLowerCase()}.`);
      await refreshDetails(advance.dataset.detailAdvance);
    } else if (bookPickup) {
      bookPickup.disabled = true;
      const result = await api("/shipments/delhivery", {
        method: "POST",
        body: JSON.stringify({ orderId: Number(bookPickup.dataset.detailBookPickup) }),
      });
      notify(`Pickup booked. Tracking number: ${result.trackingNumber}`);
      await refreshDetails(bookPickup.dataset.detailBookPickup);
    } else if (exchangeAdvance) {
      exchangeAdvance.disabled = true;
      const status = $(`[data-exchange-next="${CSS.escape(exchangeAdvance.dataset.exchangeAdvance)}"]`, $("#order-detail-content")).value;
      const result = await api(`/admin/exchanges/${exchangeAdvance.dataset.exchangeAdvance}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      });
      notify(result.replacementOrderId
        ? `Exchange updated. Replacement order #${result.replacementOrderId} created.`
        : `Exchange marked ${statusLabel(status).toLowerCase()}.`);
      await refreshDetails($("#order-detail-dialog").dataset.orderId);
    } else if (printLabel) {
      void printOrderLabels([printLabel.dataset.printOrderLabel], printLabel);
    }
  } catch (error) {
    notify(error.message, true);
  }
});

$("#order-detail-dialog").addEventListener("submit", async (event) => {
  const form = event.target.closest("[data-exchange-form]");
  if (!form) return;
  event.preventDefault();
  const selectedItems = $$('input[name="exchangeItem"]:checked', form).map((checkbox) => ({
    orderItemId: Number(checkbox.value),
    quantity: Number($(`[name="quantity-${CSS.escape(checkbox.value)}"]`, form).value),
  }));
  if (!selectedItems.length) {
    notify("Select at least one item for exchange.", true);
    return;
  }
  const submit = form.querySelector('button[type="submit"]');
  submit.disabled = true;
  try {
    const result = await api(`/admin/orders/${form.dataset.exchangeForm}/exchanges`, {
      method: "POST",
      body: JSON.stringify({ reason: form.elements.reason.value, items: selectedItems }),
    });
    notify(`Exchange #${result.id} requested.`);
    await loadOrders();
    await openOrderDetails(form.dataset.exchangeForm);
  } catch (error) {
    notify(error.message, true);
    submit.disabled = false;
  }
});

$("#report-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const dates = new URLSearchParams(formObject(event.currentTarget));
    const report = await api(`/admin/reports/sales?${dates}`);
    $("#report-summary").innerHTML = `
      <div class="report-card"><span>Paid revenue · INR</span><strong>₹${Number(report.revenue).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</strong></div>
      <div class="report-card"><span>Paid orders</span><strong>${report.orderCount}</strong></div>
      <div class="report-card"><span>Merchandise subtotal</span><strong>₹${Number(report.subtotal).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</strong></div>`;
    $("#daily-table").innerHTML = report.daily.map((row) => `<tr><td>${escapeHtml(row.day)}</td><td>${row.orderCount}</td><td>₹${Number(row.revenue).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</td></tr>`).join("") || `<tr><td colspan="3">No paid sales in this period.</td></tr>`;
    $("#top-products-table").innerHTML = report.topProducts.map((row) => `<tr><td>${escapeHtml(row.name)}</td><td>${row.units}</td><td>₹${Number(row.revenue).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</td></tr>`).join("") || `<tr><td colspan="3">No paid sales in this period.</td></tr>`;
  } catch (error) { notify(error.message, true); }
});

const today = new Date();
const monthStart = new Date(today.getFullYear(), today.getMonth(), 1);
const localDate = (value) => `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`;
$('#report-form [name="from"]').value = localDate(monthStart);
$('#report-form [name="to"]').value = localDate(today);
if (token) {
  $("#admin-token").value = token;
  loadWorkspace();
}
