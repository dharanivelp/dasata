let products = [];
const API_BASE = window.DASATA_API_BASE || `${window.location.origin}/api/v1`;
const imageUrl = (image, width = 900) => `https://images.unsplash.com/${image}?auto=format&fit=crop&w=${width}&q=82`;
const productImageUrl = (image, width = 900) => {
  if (!image) return "";
  return image.startsWith("https://") || image.startsWith("http://") || image.startsWith("/assets/")
    ? image
    : imageUrl(image, width);
};
const money = (value) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 }).format(value);
const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[character]));
const freeShippingThreshold = 1000;
const shippingFee = 80;
const $ = (selector, parent = document) => parent.querySelector(selector);
const $$ = (selector, parent = document) => [...parent.querySelectorAll(selector)];

let cart = loadCart();
let activeCategory = "All";
let activeProduct = null;
let activeSku = null;
let detailQuantity = 1;
let activeHeroSlide = 0;
let toastTimer;
let revealObserver;
let isHeroVisible = false;
const prefersReducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const heroSlides = [
  { image: "photo-1529139574466-a303027c1d8b", alt: "Fashion model in a modern everyday outfit" },
  { image: "photo-1539109136881-3be0616acf4b", alt: "Fashion model wearing a seasonal outfit" },
  { image: "photo-1483985988355-763728e1935b", alt: "Friends finding their own style in the city" },
];

function loadCart() {
  try {
    const saved = JSON.parse(localStorage.getItem("dasata-cart") || localStorage.getItem("morrow-cart") || "[]");
    if (!Array.isArray(saved)) return [];
    return saved.filter((item) => typeof item.id === "string" && Number.isInteger(item.quantity) && item.quantity > 0 && item.quantity <= 10);
  } catch (error) {
    console.error("Could not load the saved shopping bag.", error);
    return [];
  }
}

function saveCart() {
  try {
    localStorage.setItem("dasata-cart", JSON.stringify(cart));
  } catch (error) {
    console.error("Could not save the shopping bag.", error);
    showToast("Your bag could not be saved on this device.");
  }
  updateCartCount();
}

function updateCartCount() {
  $(".cart-count").textContent = cart.reduce((total, item) => total + item.quantity, 0);
}

function showToast(message) {
  const toast = $(".toast");
  toast.textContent = message;
  toast.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove("show"), 2600);
}

function productCard(product) {
  return `<article class="product-card reveal">
    <div class="product-image-wrap">
      <button class="product-image-button" data-product="${escapeHtml(product.id)}" aria-label="View ${escapeHtml(product.name)}"><img src="${escapeHtml(productImageUrl(product.images?.[0] || product.image))}" alt="" loading="lazy" /></button>
      ${product.badge ? `<span class="product-badge">${escapeHtml(product.badge)}</span>` : ""}
      <button class="quick-add" data-add="${escapeHtml(product.id)}" aria-label="Add ${escapeHtml(product.name)} to bag">+</button>
    </div>
    <div class="product-info">
      <div class="product-meta"><span>${escapeHtml(product.category.toUpperCase())}</span><span class="stars">★︎ ${escapeHtml(product.rating)}</span></div>
      <button class="product-name" data-product="${escapeHtml(product.id)}">${escapeHtml(product.name)}</button>
      <span class="product-price">${money(product.price)}${product.oldPrice ? `<span class="price-old">${money(product.oldPrice)}</span>` : ""}</span>
    </div>
  </article>`;
}

function renderProducts() {
  $("#home-products").innerHTML = products.slice(0, 4).map(productCard).join("");
  const filtered = products.filter((product) => activeCategory === "All" || product.categoryId === activeCategory);
  const sort = $("#sort-products").value;
  if (sort === "low") filtered.sort((a, b) => a.price - b.price);
  if (sort === "high") filtered.sort((a, b) => b.price - a.price);
  $("#shop-products").innerHTML = filtered.length ? filtered.map(productCard).join("") : "<p>No pieces in this collection just yet.</p>";
  $(".shop-result-count").textContent = `${filtered.length} thoughtful ${filtered.length === 1 ? "piece" : "pieces"}`;
  $(".filter-total").textContent = `(${products.length})`;
  observeReveals($("#home-products"));
  observeReveals($("#shop-products"));
}

function openView(page, options = {}) {
  if (!["home", "shop", "product", "login", "cart"].includes(page)) return;
  $$(".view").forEach((view) => { view.hidden = view.dataset.page !== page; });
  $(".main-nav").classList.remove("open");
  $(".menu-toggle").setAttribute("aria-expanded", "false");
  if (page === "cart") renderCart();
  if (page === "product" && activeProduct) renderProductDetail();
  if (page === "shop") renderProducts();
  if (options.scroll !== false) window.scrollTo({ top: 0, behavior: "smooth" });
}

function openProduct(id) {
  activeProduct = products.find((product) => product.id === id);
  if (!activeProduct) return;
  activeSku = activeProduct.variants[0]?.sku || "";
  detailQuantity = 1;
  openView("product");
}

function renderProductDetail() {
  const product = activeProduct;
  const variant = product.variants.find((item) => item.sku === activeSku) || product.variants[0];
  activeSku = variant?.sku || "";
  const images = product.images?.length ? product.images : [product.image];
  $(".breadcrumb-product").textContent = product.name;
  $("#product-detail").innerHTML = `
    <div class="detail-image"><img class="detail-main-image" src="${escapeHtml(productImageUrl(images[0], 1200))}" alt="${escapeHtml(product.name)}" /><span class="product-badge">${escapeHtml(product.badge || "MADE TO LIVE WITH")}</span>
      ${images.length > 1 ? `<div class="detail-thumbnails">${images.map((image, index) => `<button type="button" data-product-image="${index}" aria-label="View product image ${index + 1}"><img src="${escapeHtml(productImageUrl(image, 250))}" alt="" /></button>`).join("")}</div>` : ""}
    </div>
    <div class="detail-copy">
      <span class="eyebrow">${escapeHtml(`${product.genre || ""} · ${product.catalogCategory || product.category}`.toUpperCase())} — MADE TO LIVE WITH</span>
      <h1>${escapeHtml(product.name)}</h1>
      <div class="detail-rating">★︎★︎★︎★︎★︎ <span>${escapeHtml(product.rating)} / 5 · ${escapeHtml(product.reviews)} little love notes</span></div>
      <p class="detail-price"><span class="selected-price">${money(variant?.price ?? product.price)}</span>${variant?.mrp > variant?.price ? `<span class="price-old">${money(variant.mrp)}</span>` : ""}</p>
      ${product.variants.length > 1 ? `<label class="variant-picker">Size · colour · SKU<select id="store-variant-select">${product.variants.map((item) => `<option value="${escapeHtml(item.sku)}" ${item.sku === activeSku ? "selected" : ""}>${escapeHtml([item.size || "One size", item.color, item.sku].join(" · "))} — ${item.stock} available</option>`).join("")}</select></label>` : ""}
      <p class="detail-description">${escapeHtml(product.description)}</p>
      <p class="detail-color"><span class="color-dot"></span> Size · colour: <span class="selected-variant-label">${escapeHtml([variant?.size || "One size", variant?.color || product.color].join(" · "))}</span></p>
      <p class="variant-stock">SKU <strong class="selected-sku">${escapeHtml(activeSku)}</strong> · <span class="selected-stock">${variant?.stock || 0} available</span></p>
      <div class="detail-buy"><div class="quantity-select"><button data-quantity="-1" aria-label="Decrease quantity">−</button><span class="detail-quantity">1</span><button data-quantity="1" aria-label="Increase quantity">+</button></div><button class="button button-dark detail-add" data-add="${escapeHtml(product.id)}" ${!variant?.stock ? "disabled" : ""}>Add to bag <span>↗︎</span></button></div>
      ${product.additionalInformation ? `<details class="additional-information"><summary>Additional information</summary><p>${escapeHtml(product.additionalInformation)}</p></details>` : ""}
      <div class="detail-perks"><div><span>✳︎</span> Thoughtfully made, always.</div><div><span>↗︎</span> Complimentary shipping over ₹1,000.</div><div><span>♡</span> 30 days to find your feeling.</div></div>
    </div>`;
  const related = products.filter((item) => item.category === product.category && item.id !== product.id).slice(0, 4);
  const fallback = products.filter((item) => item.id !== product.id).slice(0, 4 - related.length);
  $("#related-products").innerHTML = [...related, ...fallback].slice(0, 4).map(productCard).join("");
  observeReveals($("#related-products"));
}

function selectProductVariant(sku) {
  if (!activeProduct) return;
  activeSku = sku;
  const variant = activeProduct.variants.find((item) => item.sku === sku);
  if (!variant) return;
  $(".selected-price").textContent = money(variant.price);
  const oldPrice = $(".detail-price .price-old");
  if (variant.mrp > variant.price) {
    if (oldPrice) oldPrice.textContent = money(variant.mrp);
    else $(".selected-price").insertAdjacentHTML("afterend", `<span class="price-old">${money(variant.mrp)}</span>`);
  } else if (oldPrice) oldPrice.remove();
  $(".selected-variant-label").textContent = [variant.size || "One size", variant.color].join(" · ");
  $(".selected-sku").textContent = variant.sku;
  $(".selected-stock").textContent = `${variant.stock} available`;
  $(".detail-add").disabled = variant.stock < 1;
  detailQuantity = 1;
  $(".detail-quantity").textContent = "1";
}

function renderCart() {
  if (!products.length) {
    $(".cart-subtitle").textContent = "Your bag is waiting for the store to connect.";
    $("#cart-items").textContent = "The catalog could not be loaded. Please try again shortly.";
    return;
  }
  const totalItems = cart.reduce((sum, item) => sum + item.quantity, 0);
  const subtotal = cart.reduce((sum, item) => {
    const product = products.find((entry) => entry.id === item.id);
    const variant = product?.variants.find((entry) => entry.sku === item.sku);
    return sum + (variant?.price ?? product?.price ?? 0) * item.quantity;
  }, 0);
  const shipping = subtotal === 0 || subtotal >= freeShippingThreshold ? 0 : shippingFee;
  $(".cart-subtitle").textContent = totalItems ? `${totalItems} ${totalItems === 1 ? "good thing" : "good things"} in your bag` : "A little room for something lovely.";
  $("#cart-items").innerHTML = cart.length ? cart.map((item) => {
    const product = products.find((entry) => entry.id === item.id);
    const variant = product.variants.find((entry) => entry.sku === item.sku);
    return `<article class="cart-item">
      <img src="${escapeHtml(productImageUrl(product.images?.[0] || product.image, 300))}" alt="${escapeHtml(product.name)}" />
      <div class="cart-item-info"><div class="product-meta">${escapeHtml(product.category.toUpperCase())} · ${escapeHtml(variant?.size || "One size")} · ${escapeHtml(variant?.color || product.color)}</div><button class="product-name" data-product="${escapeHtml(product.id)}">${escapeHtml(product.name)}</button><small>SKU ${escapeHtml(item.sku)}</small><div class="cart-item-controls"><span class="cart-quantity"><button data-cart-change="${escapeHtml(product.id)}" data-sku="${escapeHtml(item.sku)}" data-change="-1" aria-label="Decrease ${escapeHtml(product.name)} quantity">−</button><span>${item.quantity}</span><button data-cart-change="${escapeHtml(product.id)}" data-sku="${escapeHtml(item.sku)}" data-change="1" aria-label="Increase ${escapeHtml(product.name)} quantity">+</button></span><button class="remove-item" data-remove="${escapeHtml(product.id)}" data-sku="${escapeHtml(item.sku)}">Remove</button></div></div>
      <span class="cart-item-price">${money((variant?.price ?? product.price) * item.quantity)}</span>
    </article>`;
  }).join("") : `<div class="empty-cart">Nothing in here just yet.<br />Good things are waiting to be found.<br /><button class="button button-dark" data-view="shop">Find something lovely <span>↗︎</span></button></div>`;
  $(".summary-subtotal").textContent = money(subtotal);
  $(".summary-shipping").textContent = shipping ? money(shipping) : "Complimentary";
  $(".summary-total-value").textContent = money(subtotal + shipping);
  $(".shipping-remaining").textContent = money(Math.max(0, freeShippingThreshold - subtotal));
  $(".shipping-note").hidden = subtotal >= freeShippingThreshold || subtotal === 0;
  $(".checkout-form").hidden = totalItems === 0;
  $(".secure-note").hidden = totalItems === 0;
}

function addToCart(id, quantity = 1, sku = "") {
  const product = products.find((item) => item.id === id);
  if (!product) return;
  const variant = product.variants.find((item) => item.sku === (sku || activeSku)) || product.variants[0];
  if (!variant) return;
  sku = variant.sku;
  const existing = cart.find((item) => item.id === id && item.sku === sku);
  const availableToAdd = Math.min(10, variant.stock) - (existing?.quantity || 0);
  const quantityToAdd = Math.min(quantity, availableToAdd);
  if (quantityToAdd <= 0) {
    showToast(variant.stock > 0 ? "You have the maximum available quantity in your bag." : "This size and colour are currently out of stock.");
    return;
  }
  if (existing) existing.quantity += quantityToAdd;
  else cart.push({ id, sku, quantity: quantityToAdd });
  saveCart();
  showToast(`${product.name} added to your bag.`);
}

function handleCartChange(id, change, sku) {
  const item = cart.find((entry) => entry.id === id && entry.sku === sku);
  if (!item) return;
  const product = products.find((entry) => entry.id === id);
  if (!product) return;
  const variant = product.variants.find((entry) => entry.sku === sku);
  if (!variant) return;
  item.quantity = Math.min(item.quantity + change, Math.min(10, variant.stock));
  if (change > 0 && item.quantity === Math.min(10, variant.stock)) showToast("That is the maximum available quantity.");
  if (item.quantity <= 0) cart = cart.filter((entry) => !(entry.id === id && entry.sku === sku));
  saveCart();
  renderCart();
}

function advanceHero() {
  activeHeroSlide = (activeHeroSlide + 1) % heroSlides.length;
  const slide = heroSlides[activeHeroSlide];
  const image = $(".hero-visual > img");
  image.style.opacity = "0";
  setTimeout(() => {
    image.src = imageUrl(slide.image, 1500);
    image.alt = slide.alt;
    image.style.opacity = "1";
  }, 200);
}

function observeReveals(root = document) {
  if (!revealObserver) return;
  root.querySelectorAll("[data-reveal], .product-card").forEach((element, index) => {
    if (element.dataset.revealObserved) return;
    element.classList.add("reveal");
    element.dataset.revealObserved = "true";
    if (element.classList.contains("product-card")) element.style.setProperty("--reveal-index", String(index % 4));
    revealObserver.observe(element);
  });
}

function initScrollMotion() {
  if ("IntersectionObserver" in window) {
    const heroObserver = new IntersectionObserver(([entry]) => {
      isHeroVisible = entry.isIntersecting;
    }, { threshold: 0.15 });
    heroObserver.observe($(".hero"));
  } else {
    isHeroVisible = true;
  }
  if ("IntersectionObserver" in window) {
    revealObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add("is-visible");
        observer.unobserve(entry.target);
      });
    }, { threshold: 0.12, rootMargin: "0px 0px -35px 0px" });
    document.body.classList.add("motion-ready");
    observeReveals();
  }
}

function initFashionFilm() {
  const video = $(".film-video");
  const status = $(".film-status");
  let isVisible = false;
  let playbackRequested = !prefersReducedMotion;

  video.loop = true;
  video.addEventListener("error", () => {
    status.textContent = "The film could not load. The campaign still is here for you.";
  });
  const syncPlayback = () => {
    if (!isVisible || !playbackRequested || document.hidden) {
      video.pause();
      return;
    }
    if (video.paused) {
      video.play().catch(() => {
        playbackRequested = false;
        status.textContent = "The film could not autoplay.";
      });
    }
  };
  video.addEventListener("play", () => { status.textContent = ""; });
  video.addEventListener("ended", () => {
    if (playbackRequested && isVisible && !document.hidden) {
      video.currentTime = 0;
      syncPlayback();
    }
  });
  if ("IntersectionObserver" in window) {
    const filmObserver = new IntersectionObserver(([entry]) => {
      isVisible = entry.isIntersecting && entry.intersectionRatio >= 0.15;
      syncPlayback();
    }, { threshold: [0, 0.15] });
    filmObserver.observe(video);
  } else {
    isVisible = true;
    syncPlayback();
  }
  document.addEventListener("visibilitychange", syncPlayback);
}

document.addEventListener("click", (event) => {
  const viewButton = event.target.closest("[data-view]");
  if (viewButton) {
    event.preventDefault();
    openView(viewButton.dataset.view);
    return;
  }
  const addButton = event.target.closest("[data-add]");
  if (addButton) {
    event.preventDefault();
    addToCart(addButton.dataset.add, addButton.classList.contains("detail-add") ? detailQuantity : 1, addButton.classList.contains("detail-add") ? activeSku : "");
    return;
  }
  const productImage = event.target.closest("[data-product-image]");
  if (productImage && activeProduct) {
    const image = activeProduct.images[Number(productImage.dataset.productImage)];
    if (image) $(".detail-main-image").src = productImageUrl(image, 1200);
    return;
  }
  const productButton = event.target.closest("[data-product]");
  if (productButton) {
    openProduct(productButton.dataset.product);
    return;
  }
  const filter = event.target.closest("[data-filter]");
  if (filter) {
    activeCategory = filter.dataset.filter;
    $$(".filter-chip").forEach((chip) => chip.classList.toggle("active", chip === filter));
    renderProducts();
    return;
  }
  const categoryCard = event.target.closest("[data-category]");
  if (categoryCard) {
    activeCategory = categoryCard.dataset.category;
    $$(".filter-chip").forEach((chip) => chip.classList.toggle("active", chip.dataset.filter === activeCategory));
    openView("shop");
    return;
  }
  const changeButton = event.target.closest("[data-cart-change]");
  if (changeButton) {
    handleCartChange(changeButton.dataset.cartChange, Number(changeButton.dataset.change), changeButton.dataset.sku);
    return;
  }
  const removeButton = event.target.closest("[data-remove]");
  if (removeButton) {
    cart = cart.filter((item) => !(item.id === removeButton.dataset.remove && item.sku === removeButton.dataset.sku));
    saveCart();
    renderCart();
    showToast("Removed from your bag.");
    return;
  }
  const quantityButton = event.target.closest("[data-quantity]");
  if (quantityButton) {
    detailQuantity = Math.max(1, Math.min(10, detailQuantity + Number(quantityButton.dataset.quantity)));
    $(".detail-quantity").textContent = detailQuantity;
    return;
  }
  if (event.target.closest(".search-toggle")) {
    $(".search-panel").classList.toggle("open");
    if ($(".search-panel").classList.contains("open")) $("#site-search").focus();
    return;
  }
  if (event.target.closest(".menu-toggle")) {
    const menu = $(".main-nav");
    menu.classList.toggle("open");
    $(".menu-toggle").setAttribute("aria-expanded", String(menu.classList.contains("open")));
    return;
  }
  if (event.target.closest(".hero-next")) {
    advanceHero();
    return;
  }
  if (event.target.closest(".back-top")) window.scrollTo({ top: 0, behavior: "smooth" });
  const scrollLink = event.target.closest("[data-scroll]");
  if (scrollLink) {
    const page = $(".home-view");
    if ($(".shop-view").hidden === false || $(".product-view").hidden === false) openView("home", { scroll: false });
    requestAnimationFrame(() => $(`#${scrollLink.dataset.scroll}`).scrollIntoView({ behavior: "smooth" }));
    return;
  }
  if (event.target.closest(".create-account")) {
    $(".login-message").textContent = "Account creation and sign-in aren't available yet.";
  }
});

document.addEventListener("change", (event) => {
  if (event.target.matches("#store-variant-select")) selectProductVariant(event.target.value);
});

document.addEventListener("keydown", (event) => {
  const productCard = event.target.closest?.(".product-image-wrap[data-product]");
  if (productCard && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    openProduct(productCard.dataset.product);
  }
});

$("#sort-products").addEventListener("change", renderProducts);
$(".search-panel").addEventListener("submit", (event) => {
  event.preventDefault();
  const query = $("#site-search").value.trim().toLowerCase();
  activeCategory = "All";
  $$(".filter-chip").forEach((chip) => chip.classList.toggle("active", chip.dataset.filter === "All"));
  renderProducts();
  if (query) {
    const matches = products.filter((product) => `${product.name} ${product.category} ${product.color}`.toLowerCase().includes(query));
    $("#shop-products").innerHTML = matches.length ? matches.map(productCard).join("") : `<p>No good things found for “${escapeHtml(query)}”. Try another search.</p>`;
    $(".shop-result-count").textContent = `${matches.length} ${matches.length === 1 ? "piece" : "pieces"} for “${query}”`;
  }
  $(".search-panel").classList.remove("open");
  openView("shop");
});
$(".login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  $(".login-message").textContent = "Account sign-in isn't available yet.";
});
$(".checkout-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!cart.length) return;
  submitCheckout(event.currentTarget);
});
$(".newsletter-form").addEventListener("submit", (event) => {
  event.preventDefault();
  showToast("Newsletter sign-up isn't available yet.");
});

async function requestApi(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error?.message || "The store service is unavailable.");
  return payload;
}

async function submitCheckout(form) {
  const message = $(".checkout-message");
  const submit = $(".checkout-button");
  submit.disabled = true;
  message.textContent = "Preparing secure checkout...";
  try {
    const formData = new FormData(form);
    const payment = await requestApi("/payments/razorpay/order", {
      method: "POST",
      body: JSON.stringify({
        name: formData.get("name"),
        email: formData.get("email"),
        phone: formData.get("phone"),
        address: formData.get("address"),
        state: formData.get("state"),
        city: formData.get("city"),
        postalCode: formData.get("postalCode"),
        items: cart.map(({ id, sku, quantity }) => ({ id: Number(id), sku, quantity })),
      }),
    });
    await loadRazorpayCheckout();
    let paymentHandled = false;
    const checkout = new window.Razorpay({
      key: payment.keyId,
      amount: payment.amount,
      currency: payment.currency,
      order_id: payment.providerOrderId,
      name: "DASATA",
      description: "Store checkout",
      handler: async (result) => {
        try {
          const confirmed = await requestApi("/payments/razorpay/verify", {
            method: "POST",
            body: JSON.stringify({
              checkoutId: payment.checkoutId,
              providerOrderId: result.razorpay_order_id,
              paymentId: result.razorpay_payment_id,
              signature: result.razorpay_signature,
            }),
          });
          cart = [];
          saveCart();
          renderCart();
          message.textContent = `Payment confirmed. Your order reference is ${confirmed.orderId}.`;
        } catch (error) {
          message.textContent = `Payment was received, but confirmation needs help: ${error.message}`;
        } finally {
          paymentHandled = true;
          submit.disabled = false;
        }
      },
      modal: {
        ondismiss: () => {
          if (!paymentHandled) message.textContent = "Checkout was closed. An order will be created after payment succeeds.";
          submit.disabled = false;
        },
      },
      prefill: { name: formData.get("name"), email: formData.get("email"), contact: formData.get("phone") },
      theme: { color: "#c62828" },
    });
    checkout.on("payment.failed", (result) => {
      message.textContent = result.error?.description || "Payment did not complete. Please try again.";
    });
    checkout.open();
    message.textContent = "";
  } catch (error) {
    message.textContent = error.message;
    submit.disabled = false;
  }
}

function loadRazorpayCheckout() {
  if (window.Razorpay) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "https://checkout.razorpay.com/v1/checkout.js";
    script.onload = resolve;
    script.onerror = () => reject(new Error("Razorpay Checkout could not be loaded."));
    document.head.append(script);
  });
}

async function initializeStorefront() {
  initScrollMotion();
  initFashionFilm();
  updateCartCount();
  try {
    const [catalog, categoryRows] = await Promise.all([requestApi("/products"), requestApi("/categories")]);
    products = catalog.map((product) => ({
      ...product,
      id: String(product.id),
      categoryId: String(product.categoryId),
      catalogCategoryId: String(product.catalogCategoryId),
      genreId: String(product.genreId),
    }));
    const categories = categoryRows.map((category) => ({ ...category, id: String(category.id) }));
    const previousCart = JSON.stringify(cart);
    cart = cart.map((item) => {
      const product = products.find((entry) => entry.id === String(item.id) || entry.slug === item.id);
      if (!product) return null;
      const sku = item.sku || product.variants[0]?.sku;
      const variant = product.variants.find((entry) => entry.sku === sku);
      return variant ? { ...item, id: product.id, sku, quantity: Math.min(item.quantity, variant.stock, 10) } : null;
    }).filter((item) => item && item.quantity > 0);
    if (JSON.stringify(cart) !== previousCart) {
      saveCart();
      showToast("Your bag was updated to match current availability.");
    }
    const filterList = $(".filter-list");
    filterList.innerHTML = `<button class="filter-chip active" data-filter="All">All things <span class="filter-total"></span></button>${categories.map((category) => `<button class="filter-chip" data-filter="${escapeHtml(category.id)}">${escapeHtml(category.name)}</button>`).join("")}`;
    $$(".filter-chip").forEach((chip) => chip.classList.toggle("active", chip.dataset.filter === activeCategory));
    renderProducts();
  } catch (error) {
    console.error("Could not load products from the commerce API.", error);
    $("#home-products").innerHTML = '<p class="catalog-message">Our pieces are taking a moment to arrive. Please refresh in a little while.</p>';
    $("#shop-products").innerHTML = '<p class="catalog-message">Our pieces are taking a moment to arrive. Please refresh in a little while.</p>';
    $(".shop-result-count").textContent = "The store is temporarily unavailable. Please try again shortly.";
    showToast("The store could not connect to its catalog.");
  }
}

initializeStorefront();
setInterval(() => {
  if (!prefersReducedMotion && isHeroVisible && !document.hidden && !$(".home-view").hidden) advanceHero();
}, 2000);
