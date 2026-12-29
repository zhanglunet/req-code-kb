/* Layers of names in space or flat, joined by lines: the map of a project on
   /graph/. It looks like the one on the homepage (object-map.js), but what it
   holds can change. The names are buttons over an SVG with layers and lines.

   var map = LayerMap(box, pick);     box has .omap-stage with an svg in it
   map.show(layers, nodes, links)     again for another picture
     layers: [class, name, what it says], from the top
     nodes:  {layer, label, title, over, centre, lit}, over: node it stands on
     links:  {a, b, maybe, lit}
   pick(node) is called when a name is clicked. */
window.LayerMap = function (box, pick) {
  'use strict';
  var stage = box.querySelector('.omap-stage'), svg = box.querySelector('svg');
  var still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var layers = [], nodes = [], links = [], planes = [], W = 0, H = 0;
  var turn = stage.clientWidth < 640 ? -0.26 : -0.4, tilt = 0.42, mix = 1, mode = '3d', dragged = false;
  var fit = { k: 1, x: 0, y: 0 };
  var CORNERS = [[-1.06, 1.06], [1.06, 1.06], [1.06, -1.06], [-1.06, -1.06]];
  function narrow() { return W < 640; }

  function shape(tag, cls) {
    var el = document.createElementNS('http://www.w3.org/2000/svg', tag);
    el.setAttribute('class', cls);
    svg.appendChild(el);
    return el;
  }
  function text(tag, words) { var el = document.createElement(tag); el.textContent = words; return el; }

  function show(newLayers, newNodes, newLinks) {
    var focused = stage.contains(document.activeElement);
    layers = newLayers; nodes = newNodes; links = newLinks;
    stage.querySelectorAll('.omap-node, .omap-name').forEach(function (el) { el.remove(); });
    svg.textContent = '';
    planes = layers.map(function (layer) {
      var name = document.createElement('div');
      name.className = 'omap-name omap-name-' + layer[0];
      name.append(text('b', layer[1]), text('span', layer[2]));
      stage.appendChild(name);
      return { name: name };
    });
    for (var i = layers.length - 1; i >= 0; i--) planes[i].shape = shape('polygon', 'omap-plane omap-plane-' + layers[i][0]);
    links.forEach(function (one) { one.el = shape('line', 'omap-line' + (one.maybe ? ' omap-same' : '') + (one.lit ? ' on' : '')); });
    nodes.forEach(function (n) {
      n.el = text('button', n.label);
      n.el.type = 'button';
      n.el.title = n.title || n.label;
      n.el.className = 'omap-node omap-' + layers[n.layer][0] + (n.lit ? ' on' : '');
      if (n.centre) n.el.setAttribute('aria-pressed', 'true');
      n.el.addEventListener('click', function () { if (!dragged) pick(n); });
      // Before anything is chosen, pointing at a name shows what it is joined to.
      n.el.addEventListener('mouseenter', function () { point(n); });
      n.el.addEventListener('mouseleave', function () { point(null); });
      stage.appendChild(n.el);
    });
    box.classList.toggle('omap-chosen', nodes.some(function (n) { return n.lit; }));
    size();
    var own = nodes.find(function (n) { return n.centre; });
    if (focused && own) own.el.focus({ preventScroll: true });
  }
  function point(node) {
    if (nodes.some(function (n) { return n.lit; })) return;
    var on = [node];
    // Through the name on top of a table, or under it, to what is behind it.
    nodes.forEach(function (n) { if (node && (n.over === node || node.over === n)) on.push(n); });
    var own = on.slice();
    links.forEach(function (one) {
      var hit = own.indexOf(one.a) >= 0 || own.indexOf(one.b) >= 0;
      one.el.classList.toggle('on', hit);
      if (hit) on.push(one.a, one.b);
    });
    nodes.forEach(function (n) { n.el.classList.toggle('on', on.indexOf(n) >= 0); });
    box.classList.toggle('omap-chosen', !!node);
  }

  // Where each name is on its layer: x and z from -1 to 1.
  var RING = [[-0.72, -0.62], [0.72, -0.62], [-0.72, 0.66], [0.72, 0.66], [0, -0.95], [0, 0.95]];
  function place() {
    layers.forEach(function (_, layer) {
      var own = nodes.filter(function (n) { return n.layer === layer && !n.over; });
      var centre = own.find(function (n) { return n.centre; });
      if (centre && own.length <= RING.length + 1) {
        centre.x = centre.z = 0;
        own.filter(function (n) { return n !== centre; }).forEach(function (n, i) { n.x = RING[i][0]; n.z = RING[i][1]; });
        return;
      }
      var cols = Math.min(own.length, narrow() ? (own.length > 6 ? 3 : 2) : 4), rows = Math.ceil(own.length / cols);
      own.forEach(function (n, i) {
        var r = Math.floor(i / cols), inRow = Math.min(cols, own.length - r * cols), shift = rows > 1 ? (r % 2 ? 0.25 : -0.25) : 0;
        n.x = inRow > 1 || rows > 1 ? ((i % cols + 0.5 + shift + (cols - inRow) / 2) / cols) * 2 - 1 : 0;
        n.z = rows > 1 ? (r / (rows - 1)) * 1.6 - 0.8 : 0;
      });
    });
    nodes.forEach(function (n) { if (n.over) { n.x = n.over.x; n.z = n.over.z; } });
  }

  // Flat: a band for each layer, with the names in as many rows as they need.
  function flat() {
    var y = 0, left = narrow() ? 12 : 128, gap = 10;
    layers.forEach(function (_, layer) {
      var own = nodes.filter(function (n) { return n.layer === layer; }), rows = [[]], width = 0, room = W - left - 14;
      own.forEach(function (n) {
        if (width + n.w > room && rows[rows.length - 1].length) { rows.push([]); width = 0; }
        rows[rows.length - 1].push(n);
        width += n.w + gap;
      });
      var head = narrow() ? 34 : 16, top = y;
      rows.forEach(function (row, r) {
        var used = row.reduce(function (sum, n) { return sum + n.w; }, 0);
        var space = Math.min(60, (room - used) / (row.length + 1)), x = left + (room - used - space * (row.length - 1)) / 2;
        row.forEach(function (n) {
          n.fx = x + n.w / 2;
          n.fy = top + head + 16 + r * 42;
          x += n.w + space;
        });
      });
      var bottom = top + head + rows.length * 42 + 6;
      planes[layer].flat = [[2, top], [W - 2, top], [W - 2, bottom], [2, bottom]];
      planes[layer].at = narrow() ? [14, top + 8] : [16, (top + bottom) / 2 - 20];
      y = bottom + 34;
    });
    return y - 34;
  }

  function space(x, layer, z) {
    var wide = narrow() ? W * 0.36 : Math.min(W * 0.36, 400), deep = narrow() ? 128 : 150;
    var X = x * wide, Y = (layer - (layers.length - 1) / 2) * (narrow() ? 178 : 180), Z = -z * deep;
    var x1 = X * Math.cos(turn) + Z * Math.sin(turn), z1 = -X * Math.sin(turn) + Z * Math.cos(turn);
    var y1 = Y * Math.cos(tilt) - z1 * Math.sin(tilt), z2 = Y * Math.sin(tilt) + z1 * Math.cos(tilt);
    var s = 1300 / (1300 + z2);
    return [x1 * s, y1 * s, s];
  }
  // However it is turned, all layers stay inside the stage.
  function measure() {
    var x = [], y = [], left = narrow() ? 26 : 112, right = narrow() ? 34 : 40, top = narrow() ? 44 : 18;
    layers.forEach(function (_, layer) {
      CORNERS.forEach(function (c) { var p = space(c[0], layer, c[1]); x.push(p[0]); y.push(p[1]); });
    });
    var x0 = Math.min.apply(null, x), x1 = Math.max.apply(null, x), y0 = Math.min.apply(null, y), y1 = Math.max.apply(null, y);
    fit.k = Math.min(1, (W - left - right) / (x1 - x0), (H - top - 18) / (y1 - y0));
    fit.x = (left + W - right) / 2 - fit.k * (x0 + x1) / 2;
    fit.y = (top + H - 18) / 2 - fit.k * (y0 + y1) / 2;
  }
  function project(x, layer, z) {
    var p = space(x, layer, z);
    return [fit.x + p[0] * fit.k, fit.y + p[1] * fit.k, p[2] * Math.max(0.86, fit.k)];
  }
  function between(a, b) { return a + (b - a) * mix; }

  function draw() {
    measure();
    planes.forEach(function (plane, layer) {
      var corners = CORNERS.map(function (c) { return project(c[0], layer, c[1]); });
      // In the flat view the same corners are those of the band.
      plane.shape.setAttribute('points', corners.map(function (p, i) {
        return between(plane.flat[i][0], p[0]).toFixed(1) + ',' + between(plane.flat[i][1], p[1]).toFixed(1);
      }).join(' '));
      var low = corners.reduce(function (a, b) { return b[0] < a[0] ? b : a; });
      var x = Math.max(4, Math.min(low[0] - (narrow() ? 0 : 104), W - 110)), y = low[1] - (narrow() ? 50 : 20);
      plane.name.style.transform = 'translate(' + between(plane.at[0], x).toFixed(1) + 'px,' + between(plane.at[1], y).toFixed(1) + 'px)';
    });
    nodes.forEach(function (n) {
      var p = project(n.x, n.layer, n.z), half = n.w * p[2] / 2 + 2;
      // A long name near the edge is moved in, so that all of it can be read.
      n.px = between(n.fx, half * 2 > W ? p[0] : Math.max(half, Math.min(W - half, p[0])));
      n.py = between(n.fy, p[1]);
      n.el.style.transform = 'translate(-50%,-50%) translate(' + n.px.toFixed(1) + 'px,' + n.py.toFixed(1) + 'px) scale(' + between(1, p[2]).toFixed(3) + ')';
      n.el.style.zIndex = Math.round(p[2] * 100) + (n.lit ? 200 : 0) + (n.centre ? 100 : 0);
    });
    links.forEach(function (one) {
      [['x1', one.a.px], ['y1', one.a.py], ['x2', one.b.px], ['y2', one.b.py]].forEach(function (at) { one.el.setAttribute(at[0], at[1].toFixed(1)); });
    });
  }

  function size() {
    W = stage.clientWidth;
    if (!W) return;
    box.dataset.view = 'flat';
    nodes.forEach(function (n) { n.w = n.el.offsetWidth; });
    box.dataset.view = mode;
    place();
    var flatHeight = flat();
    H = mode === '3d' ? (layers.length > 3 ? 720 : 580) - (narrow() ? 100 : 0) : flatHeight;
    stage.style.height = H + 'px';
    draw();
  }

  var moving = 0;
  function animate(time, step) {
    cancelAnimationFrame(moving);
    if (still) { step(1); draw(); return; }
    var start = null;
    moving = requestAnimationFrame(function tick(now) {
      start = start === null ? now : start;
      var part = Math.min(1, (now - start) / time);
      step(part);
      draw();
      if (part < 1 && stage.isConnected) moving = requestAnimationFrame(tick);
    });
  }

  box.querySelectorAll('[data-mode]').forEach(function (button) {
    button.addEventListener('click', function () {
      if (mode === button.dataset.mode) return;
      mode = button.dataset.mode;
      box.querySelectorAll('[data-mode]').forEach(function (b) { b.setAttribute('aria-pressed', String(b === button)); });
      size();
      var from = mix, to = mode === '3d' ? 1 : 0;
      animate(600, function (part) { mix = from + (to - from) * (1 - Math.pow(1 - part, 3)); });
    });
  });

  // touch-action is pan-y: a finger that moves up or down scrolls the page.
  var down = null;
  stage.addEventListener('pointerdown', function (e) {
    dragged = false;
    if (mode === '3d' && e.button === 0) down = { x: e.clientX, y: e.clientY, id: e.pointerId };
  });
  stage.addEventListener('pointermove', function (e) {
    if (!down || e.pointerId !== down.id) return;
    var dx = e.clientX - down.x, dy = e.clientY - down.y;
    if (!dragged) {
      if (Math.abs(dx) + Math.abs(dy) < 6) return;
      dragged = true;
      stage.setPointerCapture(e.pointerId);
      cancelAnimationFrame(moving);
      mix = 1;
    }
    turn += dx * 0.006;
    if (e.pointerType !== 'touch') tilt = Math.max(0.12, Math.min(0.95, tilt + dy * 0.004));
    down.x = e.clientX;
    down.y = e.clientY;
    draw();
  });
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(function (name) { stage.addEventListener(name, function () { down = null; }); });
  stage.addEventListener('pointerleave', function () { if (!dragged) down = null; });

  // One slow turn when it is first seen, to show that it has depth.
  if (!still && window.IntersectionObserver) {
    var watch = new IntersectionObserver(function (seen) {
      if (!seen[0].isIntersecting) return;
      watch.disconnect();
      if (mode !== '3d' || dragged) return;
      var from = turn;
      animate(4500, function (part) { turn = from + Math.sin(part * Math.PI * 2) * 0.3; });
    }, { threshold: 0.4 });
    watch.observe(stage);
  }
  return { show: show, size: size };
};
