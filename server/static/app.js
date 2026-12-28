// On every admin page: "it worked" messages as toasts.
import { toast } from "./design/toast.js";

for (const message of JSON.parse(document.getElementById("flashes").textContent)) toast(message);

// The bookmarklet is for dragging to the bookmarks bar; pressed here it has nothing to send.
document.querySelector("[data-bookmarklet]")?.addEventListener("click", (e) => {
  e.preventDefault();
  toast("Drag it to your bookmarks bar, then click it on the page you want to send.");
});
