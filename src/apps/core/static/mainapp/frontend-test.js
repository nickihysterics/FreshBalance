const input = document.querySelector("[data-live-input]");
const preview = document.querySelector("[data-live-preview]");
const counterButton = document.querySelector("[data-counter-button]");
const counterValue = document.querySelector("[data-counter-value]");
const themeButton = document.querySelector("[data-theme-button]");
const card = document.querySelector("[data-live-card]");

let counter = 0;

if (input && preview) {
  input.addEventListener("input", () => {
    const value = input.value.trim();
    preview.textContent = value || "пока пусто";
  });
}

if (counterButton && counterValue) {
  counterButton.addEventListener("click", () => {
    counter += 1;
    counterValue.textContent = String(counter);
  });
}

if (themeButton && card) {
  themeButton.addEventListener("click", () => {
    card.classList.toggle("is-alt");
    card.classList.toggle("bg-slate-950");
    card.classList.toggle("text-white");
    card.classList.toggle("border-slate-950");
    card.classList.toggle("shadow-2xl");
    card.classList.toggle("shadow-slate-950/20");
    preview?.classList.toggle("is-alt");
    preview?.classList.toggle("text-brand-700");
  });
}
