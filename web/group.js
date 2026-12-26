import { $, api, el, rupees } from "./common.js";

const link = "/group/" + location.pathname.split("/").pop();
let name = localStorage.getItem("twiggy-friend") || "";
let note = "";

async function add(dish) {
  name = $("#friend").value.trim();
  if (!name) { note = "Add your name first."; return render(await api("GET", link)); }
  localStorage.setItem("twiggy-friend", name);
  try {
    const group = await api("POST", link + "/items", { name, dish_id: dish.id });
    note = `Added ${dish.name}.`;
    render(group);
  } catch (error) { note = error.message; load(); }
}

function render(g) {
  $("#group").replaceChildren(
    el("p", { class: "brand" }, el("img", { src: "/static/icon.svg", alt: "", width: 24, height: 24 }), "Twiggy"),
    g.restaurant
      ? el("h1", {}, `${g.host} is ordering from ${g.restaurant.name}`)
      : el("h1", {}, `${g.host} has already ordered, or emptied the cart`),
    note && el("p", { class: "warn", role: "status" }, note),
    g.restaurant && el("label", {}, "Your name", el("input", { id: "friend", value: name, maxLength: 30 })),
    g.activity.length > 0 && el("section", {}, el("h2", {}, "Added by friends"),
      el("ul", { class: "lines" }, g.activity.map((a) => el("li", {}, `${a.name}: ${a.quantity} × ${a.dish}`)))),
    g.restaurant && el("section", {}, el("h2", {}, "Menu"),
      el("p", { class: "hint" }, `Dishes that break ${g.host}'s diet or allergies are left out.`),
      g.menu.map((d) => el("div", { class: "dish" },
        el("span", {}, d.name, el("br"), el("span", { class: "hint" }, `${rupees(d.price)}, spice ${d.spice_level}/5`)),
        el("button", { "aria-label": `Add ${d.name}`, onclick: () => add(d) }, "Add")))));
}

async function load() {
  try { render(await api("GET", link)); }
  catch (error) { $("#group").replaceChildren(el("h1", {}, error.message)); }
}
load();
