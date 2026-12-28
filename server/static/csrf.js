/* APP-STANDARD 4: every POST, PUT, PATCH and DELETE a page makes to the app carries the session's CSRF token
 * (auth.py checks it). Loaded in <head> without defer, so it's in place before any page script calls fetch(). */
(() => {
  const token = document.querySelector('meta[name="csrf-token"]').content, plain = window.fetch.bind(window);
  window.fetch = (input, init = {}) => {
    const req = input instanceof Request ? input : null;
    const method = (init.method || (req ? req.method : "GET")).toUpperCase();
    if (method !== "GET" && method !== "HEAD" && new URL(req ? req.url : String(input), location.href).origin === location.origin) {
      const headers = new Headers(init.headers || (req ? req.headers : undefined));
      headers.set("X-CSRF-Token", token);
      init = {...init, headers};
    }
    return plain(input, init);
  };
})();
