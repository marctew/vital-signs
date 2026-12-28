/* Keeps displays up to date: badges, what is showing, errors and the picture. Used by the Displays page and each
 * display's own page. A display is any element with data-display="<id>"; the parts it updates are found by their js-
 * classes, and are optional. It only ever changes text and visibility, so an open menu or a half-typed form is safe. */
(function () {
  function render(d) {
    var card = document.querySelector('[data-display="' + d.id + '"]');
    if (!card) return;
    var part = function (name) { return card.querySelector('.js-' + name); };
    var show = function (name, yes) { if (part(name)) part(name).hidden = !yes; };

    if (part('online')) {
      part('online').textContent = d.online ? 'online' : 'offline';
      part('online').className = (d.online ? 'badge-success' : 'badge-danger') + ' js-online';
    }
    show('offline', !d.online);
    show('screen', d.screen_on === false);
    show('stop', d.override);
    show('next', !d.override);
    show('forced', d.power_override);
    if (part('forced-state')) part('forced-state').textContent = d.power_override || '';
    var power = part('power');
    if (power) {        // the same button holds the screen on or off, or lets its schedule have it back
      power.value = d.power_override ? '' : d.screen_on === false ? 'on' : 'off';
      power.querySelector('span').textContent = d.power_override ? 'Resume schedule' : 'Screen ' + power.value;
    }
    if (part('current')) part('current').textContent = d.showing;

    var errors = part('errors');
    if (errors) {
      errors.textContent = '';
      (d.errors || []).forEach(function (e) {
        var li = document.createElement('li');
        li.textContent = (e.name || e.url) + ': ' + e.error;
        errors.appendChild(li);
      });
    }
    var img = part('shot');
    if (img && d.screenshot_url && img.getAttribute('src') !== d.screenshot_url) {
      img.src = d.screenshot_url;
      img.hidden = false;
    }
  }
  function renderAgent(a) {
    var card = document.querySelector('[data-agent="' + a.id + '"]');
    if (!card) return;
    var online = card.querySelector('.js-agent-online');
    online.textContent = a.online ? 'online' : 'offline';
    online.className = (a.online ? 'badge-success' : 'badge-danger') + ' js-agent-online';
    var facts = card.querySelector('.js-facts');
    facts.textContent = '';
    a.facts.forEach(function (f) {
      var pair = document.createElement('div'), label = document.createElement('dt'), value = document.createElement('dd');
      label.textContent = f.label;
      value.textContent = f.value;
      if (f.warn) value.className = 'text-warning';
      pair.append(label, value);
      facts.appendChild(pair);
    });
  }
  function refresh() {
    if (document.visibilityState !== 'visible') return;
    if (document.querySelector('[data-display]')) fetch('/api/v1/displays').then(function (r) { return r.json(); })
      .then(function (data) { data.displays.forEach(render); }).catch(function () {});
    if (document.querySelector('[data-agent]')) {
      fetch('/api/v1/agents').then(function (r) { return r.json(); })
        .then(function (data) { data.agents.forEach(renderAgent); }).catch(function () {});
    }
  }
  var first = document.getElementById('displays');
  if (first) JSON.parse(first.textContent).forEach(render);
  setInterval(refresh, 3000);
})();
