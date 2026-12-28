/* The Send form: shows the fields for what's chosen (Notice, Photo, Page or Link), and rules out the screens that
 * can't show it. A pixel clock has no room for a photo or a web page. The server checks all of it too (ui.send). */
(function () {
  document.querySelectorAll('[data-send]').forEach(function (form) {
    var wheres = Array.prototype.slice.call(form.querySelectorAll('input[name="display"]'));
    function update() {
      var kind = form.querySelector('input[name="kind"]:checked').value;
      form.querySelectorAll('[data-for]').forEach(function (part) {
        part.hidden = part.disabled = part.dataset.for !== kind;
      });
      var web = kind === 'photo' || kind === 'link';
      wheres.forEach(function (where) { where.disabled = web && where.dataset.kind === 'awtrix'; });
      var chosen = wheres.filter(function (where) { return where.checked; })[0];
      if (!chosen || chosen.disabled) {
        var other = wheres.filter(function (where) { return !where.disabled; })[0];
        if (other) other.checked = true;
      }
      form.querySelector('.send-go').disabled = wheres.every(function (where) { return where.disabled || (web && where.value === 'all' && !able()); });
    }
    function able() { return wheres.some(function (where) { return where.value !== 'all' && where.dataset.kind !== 'awtrix'; }); }
    form.addEventListener('change', function (e) {
      if (e.target.name !== 'kind') return;
      update();
      var field = form.querySelector('[data-for]:not([hidden]) :is(textarea, select, input[type="url"])');
      if (field) field.focus();
    });
    form.addEventListener('submit', function () {       // a photo takes a moment from a phone: one press is enough
      setTimeout(function () { form.querySelector('.send-go').disabled = true; });
    });
    window.addEventListener('pageshow', update);        // back from another page, the browser restores what was picked
    update();
  });
})();
