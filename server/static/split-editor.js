/* The split-screen editor on a split's Content page: place pages on the grid, drag them about, and say what a
 * page that can be empty gives way to. What it needs is in the page as JSON (#split-data). */
(function () {
  var form = document.getElementById('split-form');
  var editor = document.getElementById('split-editor');
  var inputs = document.getElementById('split-inputs');
  var hint = document.getElementById('split-hint');
  var gridSelect = document.getElementById('split-grid');
  var contentSelect = document.getElementById('split-content');
  var data = JSON.parse(document.getElementById('split-data').textContent);
  var names = data.names, panes = data.panes;
  var anchor = null;
  var fields = ['content_id', 'col', 'row', 'col_span', 'row_span', 'autohide', 'fallback_id'];
  var hideable = data.hideable;        // content ids whose module can say "nothing to show"
  var optionsBox = document.getElementById('split-options');

  function dims() {
    var parts = gridSelect.value.split('x');
    return { cols: Number(parts[0]), rows: Number(parts[1]) };
  }
  function overlaps(a, b) {
    return a.col < b.col + b.col_span && b.col < a.col + a.col_span &&
           a.row < b.row + b.row_span && b.row < a.row + a.row_span;
  }
  function pick(col, row) {
    if (!anchor) {
      anchor = { col: col, row: row };
      hint.textContent = 'Now click the cell where it ends (the same cell again for a single cell).';
      render();
      return;
    }
    var pane = {
      content_id: Number(contentSelect.value),
      col: Math.min(anchor.col, col), row: Math.min(anchor.row, row),
      col_span: Math.abs(anchor.col - col) + 1, row_span: Math.abs(anchor.row - row) + 1, autohide: 0, fallback_id: null
    };
    anchor = null;
    if (panes.some(function (other) { return overlaps(pane, other); })) {
      hint.textContent = 'That area overlaps a page already on the grid. Remove that one first.';
    } else {
      panes.push(pane);
      hint.textContent = 'Placed. Choose another page, or save.';
    }
    render();
  }
  // Dragging a placed page: onto another page swaps them; into empty space stretches it to
  // reach that space when the cells in between are free, and otherwise moves it there.
  // Dragging a page's corner grip sets where it ends, larger or smaller.
  var dragging = null;      // { index, resize }
  function cellAt(e) {
    var d = dims(), box = editor.getBoundingClientRect();
    return {
      col: Math.max(0, Math.min(d.cols - 1, Math.floor((e.clientX - box.left) / (box.width / d.cols)))),
      row: Math.max(0, Math.min(d.rows - 1, Math.floor((e.clientY - box.top) / (box.height / d.rows))))
    };
  }
  function clear(rect, except) {
    return !panes.some(function (other, i) { return i !== except && overlaps(rect, other); });
  }
  function withRect(pane, col, row, colSpan, rowSpan) {
    return { content_id: pane.content_id, col: col, row: row, col_span: colSpan, row_span: rowSpan,
             autohide: pane.autohide, fallback_id: pane.fallback_id };
  }
  editor.addEventListener('dragover', function (e) { if (dragging) e.preventDefault(); });
  editor.addEventListener('drop', function (e) {
    e.preventDefault();
    if (!dragging) return;
    var from = dragging.index, resizing = dragging.resize, pane = panes[from], at = cellAt(e), d = dims();
    dragging = null;
    var point = withRect(pane, at.col, at.row, 1, 1);

    if (resizing) {
      // The grip is the bottom-right corner: the page runs from its top-left cell to the drop cell.
      var endCol = Math.max(at.col, pane.col), endRow = Math.max(at.row, pane.row);
      var sized = withRect(pane, pane.col, pane.row, endCol - pane.col + 1, endRow - pane.row + 1);
      if (clear(sized, from)) { panes[from] = sized; hint.textContent = 'Resized. Save to keep the change.'; }
      else hint.textContent = 'Another page is in the way of that size.';
      return render();
    }

    var target = -1;
    panes.forEach(function (other, i) { if (i !== from && overlaps(point, other)) target = i; });
    if (target >= 0) {
      var other = panes[target];
      panes[from] = withRect(pane, other.col, other.row, other.col_span, other.row_span);
      panes[target] = withRect(other, pane.col, pane.row, pane.col_span, pane.row_span);
      hint.textContent = 'Swapped. Save to keep the change.';
      return render();
    }
    if (overlaps(point, pane)) return render();     // dropped on itself

    var col = Math.min(pane.col, at.col), row = Math.min(pane.row, at.row);
    var grown = withRect(pane, col, row,
                         Math.max(pane.col + pane.col_span, at.col + 1) - col,
                         Math.max(pane.row + pane.row_span, at.row + 1) - row);
    var moved = withRect(pane, Math.min(at.col, d.cols - pane.col_span), Math.min(at.row, d.rows - pane.row_span),
                         pane.col_span, pane.row_span);
    if (clear(grown, from)) {
      panes[from] = grown;
      hint.textContent = 'Made larger. Drag its corner grip to make it smaller again. Save to keep the change.';
    } else if (clear(moved, from)) {
      panes[from] = moved;
      hint.textContent = 'Moved. Save to keep the change.';
    } else {
      hint.textContent = 'Not enough empty room there. Drop it on another page to swap places instead.';
    }
    render();
  });

  function render() {
    var d = dims();
    editor.className = 'grid-editor g' + gridSelect.value;
    editor.style.gridTemplateColumns = 'repeat(' + d.cols + ', 1fr)';
    editor.style.gridTemplateRows = 'repeat(' + d.rows + ', 1fr)';
    editor.textContent = '';
    for (var row = 0; row < d.rows; row++) {
      for (var col = 0; col < d.cols; col++) {
        var cell = document.createElement('button');
        cell.type = 'button';
        cell.className = 'cell' + (anchor && anchor.col === col && anchor.row === row ? ' anchor' : '');
        cell.style.gridColumn = String(col + 1);
        cell.style.gridRow = String(row + 1);
        cell.setAttribute('aria-label', 'Column ' + (col + 1) + ', row ' + (row + 1));
        cell.addEventListener('click', pick.bind(null, col, row));
        editor.appendChild(cell);
      }
    }
    inputs.textContent = '';
    optionsBox.textContent = '';
    // For pages that can say "nothing to show": keep showing them, hide them, or show another page instead.
    panes.forEach(function (pane) {
      if (hideable.indexOf(pane.content_id) < 0) return;
      var label = document.createElement('label'), select = document.createElement('select'), text = document.createElement('span');
      label.className = 'field';
      text.className = 'label';
      select.className = 'input';
      function option(parent, value, text) {
        var o = document.createElement('option');
        o.value = value;
        o.textContent = text;
        parent.appendChild(o);
      }
      option(select, 'keep', 'Keep showing it');
      option(select, 'hide', 'Hide it and give its space to the others');
      var instead = document.createElement('optgroup');
      instead.label = 'Show another page in its place';
      Object.keys(names).forEach(function (id) {
        if (Number(id) !== pane.content_id) option(instead, id, 'Show ' + names[id] + ' instead');
      });
      select.appendChild(instead);
      select.value = pane.fallback_id && names[pane.fallback_id] ? String(pane.fallback_id) : (pane.autohide ? 'hide' : 'keep');
      select.addEventListener('change', function () {
        pane.autohide = select.value === 'keep' ? 0 : 1;
        pane.fallback_id = /^\d+$/.test(select.value) ? Number(select.value) : null;
        render();
      });
      text.textContent = 'When ' + (names[pane.content_id] || 'this page') + ' has nothing to show';
      label.appendChild(text);
      label.appendChild(select);
      optionsBox.appendChild(label);
    });
    panes.forEach(function (pane, index) {
      var name = names[pane.content_id] || 'Page';
      var box = document.createElement('div');
      box.className = 'placed';
      box.draggable = true;
      box.title = 'Drag into empty space to enlarge, or onto another page to swap';
      box.addEventListener('dragstart', function (e) {
        dragging = { index: index, resize: false };
        box.classList.add('dragging');
        try { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', name); } catch (err) {}
      });
      box.addEventListener('dragend', function () { box.classList.remove('dragging'); });
      var grip = document.createElement('div');
      grip.className = 'grip';
      grip.draggable = true;
      grip.title = 'Drag to resize ' + name;
      grip.addEventListener('dragstart', function (e) {
        e.stopPropagation();        // resize, not move
        dragging = { index: index, resize: true };
        try { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', name); } catch (err) {}
      });
      box.appendChild(grip);
      box.style.gridColumn = (pane.col + 1) + ' / span ' + pane.col_span;
      box.style.gridRow = (pane.row + 1) + ' / span ' + pane.row_span;
      var label = document.createElement('span');
      label.textContent = name;
      var remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = '\u00d7';
      remove.setAttribute('aria-label', 'Remove ' + name);
      remove.addEventListener('click', function () { panes.splice(index, 1); render(); });
      box.appendChild(label);
      box.appendChild(remove);
      editor.appendChild(box);
      fields.forEach(function (field) {
        var input = document.createElement('input');
        input.type = 'hidden';
        input.name = field;
        input.value = field === 'autohide' ? (pane.autohide ? 1 : 0) : (field === 'fallback_id' ? (pane.fallback_id || '') : pane[field]);
        inputs.appendChild(input);
      });
    });
  }
  var lastGrid = gridSelect.value;
  gridSelect.addEventListener('change', function () {
    var was = lastGrid.split('x').map(Number), d = dims();
    lastGrid = gridSelect.value;
    if (was[0] === d.rows && was[1] === d.cols) {
      // Turning the grid on its side turns every placed page with it.
      panes = panes.map(function (p) {
        return { content_id: p.content_id, col: p.row, row: p.col, col_span: p.row_span, row_span: p.col_span,
                 autohide: p.autohide, fallback_id: p.fallback_id };
      });
    } else {
      // A different shape of grid: pages keep their place where they still fit, and the rest come off.
      var kept = panes.filter(function (p) { return p.col + p.col_span <= d.cols && p.row + p.row_span <= d.rows; });
      if (kept.length < panes.length) hint.textContent = 'Some pages did not fit the new grid and were taken off. Place them again.';
      panes = kept;
    }
    anchor = null;
    render();
  });
  form.addEventListener('submit', function (e) {
    if (!panes.length) {
      e.preventDefault();
      hint.textContent = 'Place at least one page on the grid before saving.';
    }
  });
  render();
})();
