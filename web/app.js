import { $, api, el, events, rupees } from "./common.js";

const CITIES = ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"];
const DIETS = { veg: "Vegetarian", jain: "Jain", eggetarian: "Eggetarian", nonveg: "Non-vegetarian" };
const ALLERGENS = { dairy: "Dairy", egg: "Egg", gluten: "Gluten", peanut: "Peanut", shellfish: "Shellfish", soy: "Soy", tree_nut: "Tree nuts" };
const STATUS = { PLACED: "Order placed", ACCEPTED: "Accepted", PREPARING: "Being cooked", OUT_FOR_DELIVERY: "On the way", DELIVERED: "Delivered" };
const PERSONAS = [
  { name: "Asha", diet: "veg", allergens: ["peanut"], city: "Bengaluru", budget: 500 },
  { name: "Rohan", diet: "nonveg", allergens: ["shellfish"], city: "Mumbai", budget: 800 },
  { name: "Meera", diet: "jain", allergens: ["gluten"], city: "Delhi", budget: 500 },
];

let token = localStorage.getItem("twiggy-token");
let me = null;
let busy = false;
let trackedOrder = null;
let groupTimer = null;
const call = (method, path, body) => api(method, path, body, token);

// ---------------------------------------------------------------- welcome and profile

function describe(p) {
  const allergies = p.allergens.length ? "no " + p.allergens.map((a) => ALLERGENS[a].toLowerCase()).join(", ") : "no allergies";
  return `${DIETS[p.diet]}, ${allergies}, ${p.city}`;
}

function profileFields(p = { diet: "veg", allergens: [], city: "Bengaluru", budget: 500, name: "", address: "" }) {
  const select = (name, options, value) => el("select", { name },
    Object.entries(options).map(([v, text]) => el("option", { value: v, selected: v === value }, text)));
  return [
    el("div", { class: "row" },
      el("label", {}, "Name", el("input", { name: "name", value: p.name, maxLength: 80 })),
      el("label", {}, "City", select("city", Object.fromEntries(CITIES.map((c) => [c, c])), p.city))),
    el("label", {}, "Delivery address", el("input", { name: "address", value: p.address, maxLength: 200, placeholder: "Flat, street, area" })),
    el("div", { class: "row" },
      el("label", {}, "Diet", select("diet", DIETS, p.diet)),
      el("label", {}, "Usual budget (₹)", el("input", { name: "budget", type: "number", min: 1, max: 100000, value: p.budget }))),
    el("fieldset", {}, el("legend", {}, "Allergies"),
      el("div", { class: "checks" }, Object.entries(ALLERGENS).map(([v, text]) =>
        el("label", {}, el("input", { type: "checkbox", name: "allergens", value: v, checked: p.allergens.includes(v) }), text)))),
  ];
}

function readProfile(form) {
  const data = new FormData(form);
  return { name: data.get("name"), city: data.get("city"), address: data.get("address"), diet: data.get("diet"),
    budget: Number(data.get("budget")) || 500, allergens: data.getAll("allergens") };
}

function showError(form, error) {
  const p = form.querySelector(".error");
  p.hidden = !error;
  p.textContent = error?.message || "";
}

function showWelcome() {
  $("#app").hidden = true;
  $("#welcome").hidden = false;
  $("#signup-profile").replaceChildren(...profileFields());
  $("#personas").replaceChildren(...PERSONAS.map((p) =>
    el("button", { onclick: async (e) => {
      e.currentTarget.disabled = true;
      try { await start((await api("POST", "/eval/token", p)).token, p.name); }
      catch (error) { showError($("#auth"), error); showWelcome(); }
    } }, el("span", {}, el("strong", {}, p.name), el("br"), el("small", {}, describe(p))), "Start")));
}

let authMode = "signup";
for (const tab of document.querySelectorAll("[data-mode]")) {
  tab.onclick = () => {
    authMode = tab.dataset.mode;
    for (const t of document.querySelectorAll("[data-mode]")) t.setAttribute("aria-selected", t === tab);
    $("#signup-profile").hidden = authMode === "login";
    $("#auth .primary").textContent = tab.textContent;
    showError($("#auth"));
  };
}

$("#auth").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const body = { email: form.email.value, password: form.password.value };
  if (authMode === "signup") Object.assign(body, readProfile(form));
  try { await start((await api("POST", "/auth/" + authMode, body)).token); }
  catch (error) { showError(form, error); }
};

$("#open-profile").onclick = () => {
  $("#profile-fields").replaceChildren(...profileFields(me));
  showError($("#profile-dialog form"));
  $("#profile-dialog").showModal();
};

$("#profile-dialog form").onsubmit = async (e) => {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();
  try {
    await call("PATCH", "/me", readProfile(e.target));
    $("#profile-dialog").close();
    await refresh();
  } catch (error) { showError(e.target, error); }
};

async function start(newToken, name) {
  token = newToken;
  localStorage.setItem("twiggy-token", token);
  if (name) await call("PATCH", "/me", { name });
  await enter();
}

async function enter() {
  try { me = await call("GET", "/me"); }
  catch (error) {
    if (error.status !== 401) throw error;
    localStorage.removeItem("twiggy-token");
    return showWelcome();
  }
  $("#welcome").hidden = true;
  $("#app").hidden = false;
  const [{ messages }, orders] = await Promise.all([call("GET", "/chat"), call("GET", "/orders"), refresh()]);
  $("#log").replaceChildren();
  for (const m of messages) m.role === "user" ? addUser(m.content) : addGenie(m.content);
  if (!messages.length) await greet();
  if (orders[0] && !["DELIVERED", "CANCELLED"].includes(orders[0].status)) track(orders[0]);
  $("#message").focus({ preventScroll: true });
}

async function refresh() {
  me = await call("GET", "/me");
  $("#open-profile").textContent = `${me.name || "You"}: ${describe(me)}`;
  renderCart(await call("GET", "/cart"));
  renderGuard();
}

async function greet() {
  const { greeting, dishes } = await call("GET", "/suggestions");
  addGenie(`${greeting}${me.name ? ", " + me.name : ""}! What are you in the mood for?`);
  chips([
    ...(me.usual ? [["Order my usual", "order my usual"]] : []),
    ...dishes.map((d) => [`${d.name}, ${rupees(d.price)}`, `${d.name} from ${d.restaurant}`]),
    ["Something spicy under ₹300", "something spicy under 300 in 45 minutes"],
    ["Kuch meetha", "kuch meetha mangwa do 200 ke andar"],
  ]);
}

// ---------------------------------------------------------------- chat

function scroll() { $("#log").scrollTop = $("#log").scrollHeight; }
function addUser(text) { $("#log").append(el("div", { class: "user" }, el("p", {}, text))); scroll(); }

function addGenie(text = "") {
  const node = el("div", { class: "genie" }, el("p", { class: "text" }, text));
  $("#log").append(node);
  scroll();
  return node;
}

function chips(list) {
  $("#chips").replaceChildren(...list.map(([label, message]) => el("button", { onclick: () => send(message) }, label)));
}

function traceRow(e) {
  const args = Object.entries(e.args).filter(([k]) => k !== "confirmation_id").map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(", ");
  return el("li", {}, el("span", { class: "mark" }, "…"), el("code", {}, `${e.name}(${args})`), el("time", {}), el("span", { class: "result" }));
}

async function send(text, spoken = false) {
  text = text.trim();
  if (!text || busy) return;
  setBusy(true);
  chips([]);
  for (const old of document.querySelectorAll(".preview")) old.classList.add("stale");
  addUser(text);
  const bubble = addGenie();
  const textNode = bubble.querySelector(".text");
  textNode.classList.add("typing");
  const rows = {};
  let trace = null;
  try {
    const stream = events("/chat", { method: "POST", body: JSON.stringify({ message: text }),
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` } });
    for await (const e of stream) {
      if (e.type === "text") {
        textNode.classList.remove("typing");
        textNode.textContent = (textNode.textContent + e.text).trimStart();
      } else if (e.type === "tool_call") {
        if (!trace) {
          trace = el("details", { class: "trace", open: true }, el("summary", {}, "Working"), el("ol"));
          bubble.prepend(trace);
        }
        trace.querySelector("ol").append(rows[e.id] = traceRow(e));
      } else if (e.type === "tool_result") {
        const row = rows[e.id];
        row.classList.toggle("blocked", !e.ok);
        row.querySelector(".mark").textContent = e.ok ? "✓" : "✕";
        row.querySelector("time").textContent = `${e.ms} ms`;
        row.querySelector(".result").textContent = e.summary;
      } else if (e.type === "cart") renderCart(e.cart);
      else if (e.type === "preview") bubble.append(previewCard(e.preview));
      else if (e.type === "order") track(e.order);
      else if (e.type === "error") throw new Error(e.message);
      else if (e.type === "done" && trace) {
        const by = { rules: "without a model", code: "no model needed" }[e.engine] || e.engine;
        trace.querySelector("summary").textContent =
          `${e.tool_calls} tool ${e.tool_calls === 1 ? "call" : "calls"}, ${(e.ms / 1000).toFixed(1)} s, ${by}`;
        trace.open = Boolean(trace.querySelector(".blocked"));
      }
      scroll();
    }
    if (spoken) speak(textNode.textContent);
  } catch (error) {
    textNode.textContent = error.message;
    textNode.classList.add("error");
  }
  textNode.classList.remove("typing");
  setBusy(false);
  refresh();
}

function previewCard(p) {
  return el("div", { class: "preview" },
    el("strong", {}, p.restaurant.name),
    el("ul", { class: "lines" }, p.items.map((i) => el("li", {}, `${i.quantity} × ${i.name}`, el("span", { class: "num" }, rupees(i.line_total))))),
    el("p", { class: "meta" }, `Total ${rupees(p.total)}, about ${p.eta_minutes} min, to ${p.delivery_address}`),
    p.warnings.length ? el("p", { class: "meta" }, "I will ask you twice for this one, because it is above your budget or ₹2,000.") : null,
    el("div", { class: "buttons" },
      el("button", { class: "primary", onclick: () => send("yes") }, "Yes, order it"),
      el("button", { onclick: () => send("make it two") }, "Make it two"),
      el("button", { onclick: () => send("swap it for something less spicy") }, "Less spicy"),
      el("button", { onclick: () => send("no") }, "Not this")));
}

function setBusy(on) {
  busy = on;
  $("#composer .primary").disabled = on;
}

$("#composer").onsubmit = (e) => {
  e.preventDefault();
  if (busy) return;
  send($("#message").value);
  $("#message").value = "";
};

$("#new-chat").onclick = async () => {
  if (busy) return;
  await call("DELETE", "/chat");
  $("#log").replaceChildren();
  greet();
};

// ---------------------------------------------------------------- voice

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (Recognition) {
  const mic = $("#mic");
  mic.hidden = false;
  mic.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';
  const recognition = new Recognition();
  recognition.lang = "en-IN";         // Indian English handles Hinglish dish names well
  recognition.interimResults = true;
  let listening = false;
  let heard = "";
  mic.onclick = () => {
    speechSynthesis.cancel();
    if (listening) return recognition.stop();
    heard = "";
    recognition.start();
  };
  recognition.onstart = () => { listening = true; mic.classList.add("on"); };
  recognition.onresult = (e) => { heard = [...e.results].map((r) => r[0].transcript).join(""); $("#message").value = heard; };
  recognition.onerror = (e) => { if (e.error === "not-allowed") $("#message").placeholder = "Allow the microphone to speak your order"; };
  recognition.onend = () => {
    listening = false;
    mic.classList.remove("on");
    if (heard) { $("#message").value = ""; send(heard, true); }
  };
}

function speak(text) {
  const speech = new SpeechSynthesisUtterance(text.replace(/₹(\d+)/g, "$1 rupees").replace(/×/g, ""));
  speech.lang = "en-IN";
  speechSynthesis.speak(speech);
}

// ---------------------------------------------------------------- cart, order tracking, guard log

async function setQuantity(item, quantity) {
  await call("POST", "/cart/items", { dish_id: item.dish_id, quantity, mode: "set" });
  for (const old of document.querySelectorAll(".preview")) old.classList.add("stale");
  refresh();
}

function renderCart(cart) {
  const box = $("#cart");
  if (!cart.items.length) {
    clearInterval(groupTimer);
    groupTimer = null;
    box.replaceChildren(el("h2", {}, "Cart"), el("p", { class: "hint" }, "Empty. Tell Genie what you want."));
    return;
  }
  box.replaceChildren(
    el("div", { class: "top" }, el("h2", {}, cart.restaurant.name), el("span", { class: "hint" }, `${cart.eta_minutes} min`)),
    ...cart.items.map((i) => el("div", { class: "item" },
      el("span", {}, i.name, el("br"), el("span", { class: "hint num" }, `${rupees(i.line_total)}, spice ${i.spice_level}/5`)),
      el("div", { class: "step" },
        el("button", { "aria-label": `One less ${i.name}`, onclick: () => setQuantity(i, i.quantity - 1) }, "−"),
        el("span", {}, String(i.quantity)),
        el("button", { "aria-label": `One more ${i.name}`, onclick: () => setQuantity(i, i.quantity + 1) }, "+")))),
    el("div", { class: "total" }, "Total", el("span", { class: "num" }, rupees(cart.total))),
    ...cart.warnings.filter((w) => w.code !== "OUT_OF_RANGE").map((w) =>
      el("p", { class: "warn" }, w.code === "HIGH_VALUE" ? "Above ₹2,000: Genie will ask you twice." : `Above your ${rupees(me.budget)} budget: Genie will ask you twice.`)),
    el("button", { onclick: shareCart }, groupTimer ? "Copy the group link again" : "Order with friends"));
}

let groupLink = null;
async function shareCart(e) {
  const button = e.currentTarget;
  if (!groupTimer) {
    const { id } = await call("POST", "/group");
    groupLink = `${location.origin}/group/${id}`;
    groupTimer = setInterval(async () => { if (!busy) renderCart(await call("GET", "/cart")); }, 5000);
  }
  try { await navigator.clipboard.writeText(groupLink); button.textContent = "Link copied. Send it to your friends."; }
  catch { button.replaceWith(el("pre", {}, groupLink)); }
}

async function renderGuard() {
  const list = await call("GET", "/guard-events");
  const box = $("#guard");
  box.hidden = !list.length;
  box.replaceChildren(el("h2", {}, "Stopped to keep you safe"),
    el("ul", {}, list.slice(0, 4).map((g) => el("li", {}, g.detail))));
}

function renderOrder(o) {
  const box = $("#order");
  box.hidden = false;
  const names = Object.keys(STATUS);
  const at = names.indexOf(o.status);
  box.replaceChildren(
    el("div", { class: "top" }, el("h2", {}, `Order ${o.order_id}`), el("span", { class: "hint num" }, at >= 0 && at < 4 ? `${o.minutes_left} min left` : "")),
    o.status === "CANCELLED" ? el("p", {}, "Cancelled.")
      : el("ol", { class: "steps" }, names.map((n, i) => el("li", { class: i < at ? "done" : i === at ? "done now" : "" }, STATUS[n]))),
    o.can_cancel ? el("button", { onclick: async () => track(await call("POST", `/orders/${o.order_id}/cancel`)) }, "Cancel order") : null);
}

// One live stream per order. Each new status is also posted into the chat.
async function track(order) {
  renderOrder(order);
  if (trackedOrder === order.order_id || ["DELIVERED", "CANCELLED"].includes(order.status)) return;
  trackedOrder = order.order_id;
  let last = order.status;
  try {
    for await (const o of events(`/orders/${order.order_id}/events`, { headers: { Authorization: `Bearer ${token}` } })) {
      if (trackedOrder !== o.order_id) return;
      renderOrder(o);
      if (o.status !== last && STATUS[o.status]) addGenie(`${STATUS[o.status]}: your order from ${o.restaurant.name}.`);
      last = o.status;
    }
  } catch { trackedOrder = null; }
}

// ---------------------------------------------------------------- connect and log out

$("#open-connect").onclick = () => {
  $("#mcp-config").textContent = JSON.stringify({ mcpServers: { twiggy: {
    command: "npx", args: ["-y", "mcp-remote", `${location.origin}/mcp`, "--header", `Authorization: Bearer ${token}`] } } }, null, 2);
  $("#connect-dialog").showModal();
};
$("#copy-config").onclick = async (e) => {
  await navigator.clipboard.writeText($("#mcp-config").textContent);
  e.target.textContent = "Copied";
};
$("#logout").onclick = async () => {
  await call("POST", "/auth/logout").catch(() => {});
  localStorage.removeItem("twiggy-token");
  location.reload();
};

token ? enter() : showWelcome();
