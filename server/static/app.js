// On every admin page: "it worked" messages as toasts, and menus that close like menus.
import { toast } from "./design/toast.js";

for (const message of JSON.parse(document.getElementById("flashes").textContent)) toast(message);

// <details data-menu>: the phone's More and each row's ⋮. One open at a time; a tap elsewhere or Escape closes it.
const menus = () => document.querySelectorAll("details[data-menu][open]");
document.addEventListener("click", (e) => menus().forEach((m) => { if (!m.contains(e.target)) m.open = false; }));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") menus().forEach((m) => { m.open = false; m.querySelector("summary").focus(); });
});

// A row's menu near the bottom of the window opens upwards.
document.querySelectorAll(".row-menu").forEach((m) => m.addEventListener("toggle", () => {
  if (!m.open) return;
  const menu = m.querySelector(".menu"), nav = document.querySelector(".bottom-nav");
  menu.classList.remove("up");
  const floor = window.innerHeight - (nav ? nav.offsetHeight : 0);
  if (menu.getBoundingClientRect().bottom > floor && m.getBoundingClientRect().top > menu.offsetHeight) menu.classList.add("up");
}));

// The bookmarklet is for dragging to the bookmarks bar; pressed here it has nothing to send.
document.querySelector("[data-bookmarklet]")?.addEventListener("click", (e) => {
  e.preventDefault();
  toast("Drag it to your bookmarks bar, then click it on the page you want to send.");
});
