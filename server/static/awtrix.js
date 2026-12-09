/* Pixel clocks (docs/specs/awtrix.md): the live view of a clock's matrix, and the test panel on its display page.
 * A live view is any element with data-matrix="<url of /displays/<id>/awtrix/screen>"; the test panel is the
 * section with data-awtrix-test. */
(function () {
  // --- live view ---------------------------------------------------------------------------------
  var OFF = '#151515';

  function colour(n) {
    if (!n) return OFF;
    return 'rgb(' + ((n >> 16) & 255) + ',' + ((n >> 8) & 255) + ',' + (n & 255) + ')';
  }

  function draw(canvas, width, height, pixels) {
    var cell = Math.max(4, Math.floor(canvas.parentElement.clientWidth / width));
    var gap = Math.max(1, Math.round(cell / 6));
    var w = cell * width, h = cell * height, scale = window.devicePixelRatio || 1;
    if (canvas.width !== w * scale) {
      canvas.width = w * scale;
      canvas.height = h * scale;
      canvas.style.width = w + 'px';
      canvas.style.height = h + 'px';
    }
    var ctx = canvas.getContext('2d');
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.fillStyle = '#000';
    ctx.fillRect(0, 0, w, h);
    for (var y = 0; y < height; y++) {
      for (var x = 0; x < width; x++) {
        ctx.fillStyle = colour(pixels ? pixels[y * width + x] : 0);
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(x * cell + gap / 2, y * cell + gap / 2, cell - gap, cell - gap, gap);
        else ctx.rect(x * cell + gap / 2, y * cell + gap / 2, cell - gap, cell - gap);
        ctx.fill();
      }
    }
  }

  function live(box, every) {
    var canvas = box.querySelector('canvas'), note = box.querySelector('.js-matrix-note');
    var width = +box.dataset.width || 32, height = +box.dataset.height || 8, wait = every;
    draw(canvas, width, height, null);
    function tick() {
      if (document.visibilityState !== 'visible') { setTimeout(tick, every); return; }
      fetch(box.dataset.matrix).then(function (r) { return r.json(); }).then(function (data) {
        if (!data.ok) throw new Error(data.error || 'no picture');
        draw(canvas, data.width || width, data.height || height, data.pixels);
        note.hidden = true;
        wait = every;
      }).catch(function (e) {
        note.textContent = 'Live view: ' + e.message;
        note.hidden = false;
        wait = Math.min(wait * 2, 15000);     // back off while the clock is away
      }).then(function () { setTimeout(tick, wait); });
    }
    tick();
  }

  var boxes = document.querySelectorAll('[data-matrix]');
  boxes.forEach(function (box) { live(box, boxes.length > 1 ? 3000 : 1000); });

  // --- test panel --------------------------------------------------------------------------------
  var panel = document.querySelector('[data-awtrix-test]');
  if (!panel) return;
  var log = panel.querySelector('[data-awtrix-log]'), first = true;

  function pretty(value) {
    if (value === null || value === undefined) return '';
    var text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
    return text.length > 4000 ? text.slice(0, 4000) + '\n…' : text;
  }

  function entry(result) {
    if (first) { log.textContent = ''; first = false; }
    var li = document.createElement('li'), head = document.createElement('div'), when = new Date();
    li.className = result.ok ? 'ok' : 'bad';
    var req = result.request;
    head.textContent = when.toLocaleTimeString('en-GB') + '  ' + (req ? req.method + ' ' + req.path : '') +
      (result.status ? '  → ' + result.status : '') + (result.error ? '  ' + result.error : '');
    li.appendChild(head);
    [['sent', req && req.body], ['reply', result.reply], ['cleared', result.cleared]].forEach(function (part) {
      var text = pretty(part[1]);
      if (!text || text === '{}') return;
      var pre = document.createElement('pre');
      pre.textContent = part[0] + ': ' + text;
      li.appendChild(pre);
    });
    log.insertBefore(li, log.firstChild);
  }

  function send(url, body) {
    return fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})})
      .then(function (r) { return r.json(); })
      .catch(function (e) { return {ok: false, error: e.message}; })
      .then(entry);
  }

  panel.querySelectorAll('form[data-awtrix]').forEach(function (form) {
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var button = e.submitter, body = {};
      new FormData(form).forEach(function (value, key) { if (value !== '') body[key] = value; });
      body.action = button ? button.value : '';
      var extra = button && button.dataset.extra;
      if (body.action === 'power') body.power = extra;
      if (body.action === 'indicator' && extra === 'off') body.off = '1';
      if (!body.progress) { delete body.progressC; delete body.progressBC; }     // colour pickers always send a value
      if (button) button.disabled = true;
      send(panel.dataset.awtrixTest, body).then(function () { if (button) button.disabled = false; });
    });
  });

  var clear = panel.querySelector('[data-awtrix-clear-button]');
  clear.addEventListener('click', function () { send(panel.dataset.awtrixClear); });
})();
