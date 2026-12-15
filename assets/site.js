"use strict";

const statusLabel = document.querySelector('[data-fallback="frontend-test"]');
if (statusLabel) statusLabel.textContent = "HTML и JavaScript загружены.";

document.querySelectorAll("table").forEach(table => {
  if (table.parentElement.classList.contains("scroll")) return;
  const frame = document.createElement("div");
  frame.className = "scroll";
  table.replaceWith(frame);
  frame.append(table);
});
const order = document.getElementById("public-order-form");
if (order) {
  const count = document.createElement("output");
  count.setAttribute("aria-live", "polite");
  order.prepend(count);
  const update = () => {
    let total = 0;
    for (const control of order.elements) {
      if (!control.disabled && control.name?.startsWith("item_")) {
        total += Math.max(0, control.valueAsNumber || 0);
      }
    }
    count.textContent = "Порций в заказе: " + total;
  };
  document.addEventListener("input", update);
  update();
}
