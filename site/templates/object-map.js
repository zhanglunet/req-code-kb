/* The map of business objects on the homepage. Four layers, in space or flat.
   The names are buttons placed over an SVG that holds the layers and lines. */
(function () {
  'use strict';
  var box = document.getElementById('object-map');
  if (!box) return;
  var data = JSON.parse(document.getElementById('object-map-data').textContent);
  var stage = box.querySelector('.omap-stage'), svg = box.querySelector('svg'), about = box.querySelector('.omap-about');
  var LAYERS = [['req', '需求', '当初为什么做'], ['object', '业务对象', '业务上叫什么'],
                ['table', '数据表', '存在哪里'], ['page', '页面和接口', '谁在用']];
  var still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var nodes = [], links = [], byTable = {}, W = 0, H = 0;

  function add(layer, label, one) {
    var el = document.createElement('button');
    el.type = 'button';
    el.className = 'omap-node omap-' + LAYERS[layer][0];
    el.textContent = label;
    stage.appendChild(el);
    var node = { layer: layer, label: label, one: one, el: el };
    el.addEventListener('click', function (e) { e.stopPropagation(); if (!dragged) select(node); });
    nodes.push(node);
    return node;
  }
  function make(tag, cls) {
    var el = document.createElementNS('http://www.w3.org/2000/svg', tag);
    el.setAttribute('class', cls);
    svg.appendChild(el);
    return el;
  }
  function link(a, b) { links.push({ a: a, b: b }); }

  var planes = LAYERS.map(function (layer) {
    var name = document.createElement('div');
    name.className = 'omap-name omap-name-' + layer[0];
    name.innerHTML = '<b></b><span></span>';
    name.firstChild.textContent = layer[1];
    name.lastChild.textContent = layer[2];
    stage.appendChild(name);
    return { shape: null, name: name };
  });
  planes.slice().reverse().forEach(function (plane, i) { plane.shape = make('polygon', 'omap-plane omap-plane-' + LAYERS[3 - i][0]); });

  data.requirements.forEach(function (one) { add(0, one.label, one); });
  data.objects.forEach(function (one) { byTable[one.table] = { object: add(1, one.label, one) }; });
  data.objects.forEach(function (one) { byTable[one.table].table = add(2, one.table, one); });
  data.pages.forEach(function (one) { add(3, one.label, one); });
  nodes.forEach(function (node) {
    if (node.layer === 0) node.one.tables.forEach(function (t) { link(node, byTable[t].object); });
    if (node.layer === 1) {
      link(node, byTable[node.one.table].table);
      if (node.one.relations.length) link(node, byTable.user.object);
    }
    if (node.layer === 3) node.one.tables.forEach(function (t) { link(byTable[t].table, node); });
  });
  links.forEach(function (one) { one.el = make('line', 'omap-line' + (one.a.layer === one.b.layer ? ' omap-same' : '')); });

  // Where each name is on its layer: x and z from -1 to 1.
  function place() {
    var narrow = W < 640;
    [0, 3].forEach(function (layer) {
      var row = nodes.filter(function (n) { return n.layer === layer; });
      var cols = narrow ? 3 : layer ? 5 : 4, rows = Math.ceil(row.length / cols);
      row.forEach(function (n, i) {
        var r = Math.floor(i / cols), shift = r % 2 ? 0.5 : 0;
        n.x = ((i % cols + 0.25 + shift) / (cols - 0.25)) * 1.76 - 0.94;
        n.z = rows > 1 ? (r / (rows - 1)) * 1.6 - 0.8 : 0;
      });
    });
    var spots = [[0, 0], [-0.72, -0.62], [0.72, -0.62], [-0.72, 0.66], [0.72, 0.66]];
    data.objects.forEach(function (one, i) {
      [byTable[one.table].object, byTable[one.table].table].forEach(function (n) { n.x = spots[i][0]; n.z = spots[i][1]; });
    });
  }

  // Flat: a band for each layer, with the names in as many rows as they need.
  function flat() {
    var y = 0, left = W < 640 ? 12 : 128, gap = 10;
    LAYERS.forEach(function (_, layer) {
      var own = nodes.filter(function (n) { return n.layer === layer; }), rows = [[]], width = 0, room = W - left - 14;
      own.forEach(function (n) {
        if (width + n.w > room && rows[rows.length - 1].length) { rows.push([]); width = 0; }
        rows[rows.length - 1].push(n);
        width += n.w + gap;
      });
      var head = W < 640 ? 34 : 16, top = y;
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
      planes[layer].at = W < 640 ? [14, top + 8] : [16, (top + bottom) / 2 - 20];
      y = bottom + 34;
    });
    return y - 34;
  }

  var turn = stage.clientWidth < 640 ? -0.26 : -0.4, tilt = 0.42, mix = 1, mode = '3d', chosen = null, lit = null, flatHeight = 0;

  var CORNERS = [[-1.06, 1.06], [1.06, 1.06], [1.06, -1.06], [-1.06, -1.06]];
  var fit = { k: 1, x: 0, y: 0 };
  function space(x, layer, z) {
    var narrow = W < 640, wide = narrow ? W * 0.36 : Math.min(W * 0.36, 400), deep = narrow ? 128 : 150;
    var step = narrow ? 178 : 158, X = x * wide, Y = (layer - 1.5) * step, Z = -z * deep;
    var x1 = X * Math.cos(turn) + Z * Math.sin(turn), z1 = -X * Math.sin(turn) + Z * Math.cos(turn);
    var y1 = Y * Math.cos(tilt) - z1 * Math.sin(tilt), z2 = Y * Math.sin(tilt) + z1 * Math.cos(tilt);
    var s = 1300 / (1300 + z2);
    return [x1 * s, y1 * s, s];
  }
  // However it is turned, all four layers stay inside the stage.
  function measure() {
    var x = [], y = [], left = W < 640 ? 26 : 112, right = W < 640 ? 34 : 40, top = W < 640 ? 44 : 18;
    LAYERS.forEach(function (_, layer) {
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
      var points = corners.map(function (p, i) {
        var f = plane.flat[i];
        return between(f[0], p[0]).toFixed(1) + ',' + between(f[1], p[1]).toFixed(1);
      });
      plane.shape.setAttribute('points', points.join(' '));
      var low = corners.reduce(function (a, b) { return b[0] < a[0] ? b : a; });
      var x = Math.max(4, Math.min(low[0] - (W < 640 ? 0 : 104), W - 110)), y = low[1] - (W < 640 ? 50 : 20);
      plane.name.style.transform = 'translate(' + between(plane.at[0], x).toFixed(1) + 'px,' + between(plane.at[1], y).toFixed(1) + 'px)';
    });
    nodes.forEach(function (n) {
      var p = project(n.x, n.layer, n.z);
      n.px = between(n.fx, p[0]);
      n.py = between(n.fy, p[1]);
      n.el.style.transform = 'translate(-50%,-50%) translate(' + n.px.toFixed(1) + 'px,' + n.py.toFixed(1) + 'px) scale(' + between(1, p[2]).toFixed(3) + ')';
      n.el.style.zIndex = Math.round(p[2] * 100) + (lit && lit.nodes.indexOf(n) >= 0 ? 200 : 0);
    });
    links.forEach(function (one) {
      one.el.setAttribute('x1', one.a.px.toFixed(1));
      one.el.setAttribute('y1', one.a.py.toFixed(1));
      one.el.setAttribute('x2', one.b.px.toFixed(1));
      one.el.setAttribute('y2', one.b.py.toFixed(1));
    });
  }

  // What reqkb says about the chosen one, and nothing that is only near it.
  function near(node) {
    var tables = node.layer === 1 || node.layer === 2 ? [node.one.table] : node.one.tables;
    var on = [node], lines = [];
    tables.forEach(function (t) {
      var pair = [byTable[t].object, byTable[t].table];
      links.forEach(function (one) {
        var own = pair.indexOf(one.a) >= 0 && pair.indexOf(one.b) >= 0;
        var touches = pair.indexOf(one.a) >= 0 || pair.indexOf(one.b) >= 0;
        var wanted = node.layer === 1 || node.layer === 2 ? touches : own || (touches && (one.a === node || one.b === node));
        if (!wanted) return;
        lines.push(one);
        on.push(one.a, one.b);
      });
    });
    return { nodes: on, lines: lines };
  }

  function row(list, head, text) {
    var dt = document.createElement('dt'), dd = document.createElement('dd');
    dt.textContent = head;
    dd.textContent = text;
    list.append(dt, dd);
  }
  function labels(list) { return list.map(function (one) { return one.label; }).join('、'); }
  function using(list, table) { return list.filter(function (one) { return one.tables.indexOf(table) >= 0; }); }

  function describe(node) {
    about.textContent = '';
    if (!node) {
      about.textContent = '一共 ' + data.requirements.length + ' 条需求、' + data.objects.length + ' 个业务对象、' + data.pages.length + ' 组页面和接口。点一个名称看细节。';
      return;
    }
    var title = document.createElement('h3'), list = document.createElement('dl'), one = node.one;
    title.textContent = node.label;
    if (node.layer === 0) {
      row(list, '要解决什么', one.goal);
      row(list, '动过哪些东西', labels(one.tables.map(function (t) { return byTable[t].object; })));
      row(list, '原来的编号', one.name);
    } else if (node.layer === 3) {
      row(list, '用到什么', labels(one.tables.map(function (t) { return byTable[t].object; })));
      row(list, '代码里的地址', one.entries.join('，'));
    } else {
      title.textContent = one.label;
      row(list, '是什么', one.about);
      row(list, '记着什么', one.has);
      row(list, '存在哪里', one.table + ' 表');
      if (one.relations.length) row(list, '和谁有关', '用户（' + one.relations.join('、') + '）');
      row(list, '谁在用', labels(using(data.pages, one.table)));
      row(list, '为什么改过', labels(using(data.requirements, one.table)));
    }
    about.append(title, list);
  }

  function select(node) {
    chosen = node === chosen ? null : node;
    lit = chosen && near(chosen);
    box.classList.toggle('omap-chosen', !!chosen);
    nodes.forEach(function (n) {
      n.el.classList.toggle('on', !!lit && lit.nodes.indexOf(n) >= 0);
      n.el.setAttribute('aria-pressed', String(n === chosen));
    });
    links.forEach(function (one) { one.el.classList.toggle('on', !!lit && lit.lines.indexOf(one) >= 0); });
    describe(chosen);
    draw();
  }

  function size() {
    W = stage.clientWidth;
    box.dataset.view = 'flat';
    nodes.forEach(function (n) { n.w = n.el.offsetWidth; });
    box.dataset.view = mode;
    place();
    flatHeight = flat();
    H = mode === '3d' ? (W < 640 ? 600 : 690) : flatHeight;
    stage.style.height = H + 'px';
    draw();
  }

  var moving = 0;
  function animate(time, step, done) {
    cancelAnimationFrame(moving);
    if (still) { step(1); draw(); if (done) done(); return; }
    var start = null;
    moving = requestAnimationFrame(function tick(now) {
      start = start === null ? now : start;
      var part = Math.min(1, (now - start) / time);
      step(part);
      draw();
      if (part < 1) moving = requestAnimationFrame(tick); else if (done) done();
    });
  }

  box.querySelectorAll('[data-mode]').forEach(function (button) {
    button.addEventListener('click', function () {
      if (mode === button.dataset.mode) return;
      mode = button.dataset.mode;
      box.dataset.view = mode;
      box.querySelectorAll('[data-mode]').forEach(function (b) { b.setAttribute('aria-pressed', String(b === button)); });
      size();
      var from = mix, to = mode === '3d' ? 1 : 0;
      animate(600, function (part) { mix = from + (to - from) * (1 - Math.pow(1 - part, 3)); });
    });
  });

  // touch-action is pan-y: a finger that moves up or down scrolls the page.
  var down = null, dragged = false;
  stage.addEventListener('pointerdown', function (e) {
    dragged = false;
    if (mode === '3d' && e.button === 0) down = { x: e.clientX, y: e.clientY, id: e.pointerId };
  });
  window.addEventListener('pointermove', function (e) {
    if (!down || e.pointerId !== down.id) return;
    var dx = e.clientX - down.x, dy = e.clientY - down.y;
    if (!dragged && Math.abs(dx) + Math.abs(dy) < 6) return;
    dragged = true;
    cancelAnimationFrame(moving);
    mix = 1;
    turn += dx * 0.006;
    if (e.pointerType !== 'touch') tilt = Math.max(0.12, Math.min(0.95, tilt + dy * 0.004));
    down.x = e.clientX;
    down.y = e.clientY;
    draw();
  });
  ['pointerup', 'pointercancel'].forEach(function (name) { window.addEventListener(name, function () { down = null; }); });
  stage.addEventListener('click', function () { if (!dragged && chosen) select(chosen); });

  box.dataset.view = mode;
  size();
  select(byTable.post.object);
  if (window.ResizeObserver) new ResizeObserver(function () { if (stage.clientWidth !== W) size(); }).observe(stage);
  else window.addEventListener('resize', size);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(size);

  // One slow turn when it is first seen, to show that it has depth.
  if (!still && window.IntersectionObserver) {
    var watch = new IntersectionObserver(function (seen) {
      if (!seen[0].isIntersecting) return;
      watch.disconnect();
      if (mode !== '3d' || dragged) return;
      var from = turn;
      animate(4500, function (part) { turn = from + Math.sin(part * Math.PI * 2) * 0.4; });
    }, { threshold: 0.4 });
    watch.observe(stage);
  }
})();
