/* The knowledge graph of open-source projects. index.json is loaded first;
   the file of a project only when it is opened. Names come from other
   people's code, so they are only ever written as text, never as HTML.

   Addresses: #/project, #/project/kind/name, #/library/PyPI/django,
   #/concept/user, #/project/map/kind/name for the map around one thing. */
(function () {
  'use strict';
  var KINDS = ['file', 'requirement', 'code', 'table', 'entry'];  // as they are numbered
  var LABEL = { entry: '接口和任务', table: '数据表', code: '函数和类', requirement: 'PR / issue', file: '文件', library: '依赖库' };
  var ONE = { entry: '接口', table: '数据表', code: '函数或类', requirement: 'PR 或 issue', file: '文件', library: '依赖库', concept: '同名的表' };
  var ENTRY = { page: '页面', task: '后台任务', schedule: '定时任务', message: '消息', command: '命令' };
  var TOUCH = { writes: '写', reads: '读', alters: '改结构', mentions: '提到' };
  var WAY = {
    handler: '处理函数', middleware: '先执行', framework: '框架调用', reference: '只是传了函数', override: '子类里的实现',
    event: '事件触发', candidates: '几个里的一个', depends: '依赖注入', render: '渲染', decorator: '装饰器', request: '页面发请求',
    async: '放到后台执行', group: '命令组'
  };
  var PAGE = 100;
  var view = document.getElementById('kg-view'), home = document.getElementById('kg-home');
  var crumbs = document.getElementById('kg-crumbs'), input = document.getElementById('kg-input');
  var scope = document.getElementById('kg-scope');
  var index, loaded = {}, turn = 0;

  /* ---- Small helpers */
  function el(tag, cls) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    for (var i = 2; i < arguments.length; i++) add(node, arguments[i]);
    return node;
  }
  function add(node, child) {
    if (Array.isArray(child)) child.forEach(function (c) { add(node, c); });
    else if (child !== null && child !== undefined && child !== '') {
      node.appendChild(typeof child === 'object' ? child : document.createTextNode(String(child)));
    }
  }
  function link(cls, href, text) { var a = el('a', cls, text); a.href = href; return a; }
  function button(cls, text, act) { var b = el('button', cls, text); b.type = 'button'; b.addEventListener('click', act); return b; }
  function num(n) { return n.toLocaleString('en-US'); }
  function short(text, most) { return text.length > most ? text.slice(0, most - 1) + '…' : text; }
  function get(path) {
    return fetch(path).then(function (r) {
      if (!r.ok) throw new Error(path + '：' + r.status);
      return r.json();
    });
  }

  /* ---- One project */
  function open(name) {
    if (!loaded[name]) {
      loaded[name] = get(encodeURIComponent(name) + '.json').then(function (data) { return new Project(data); });
      loaded[name].catch(function () { delete loaded[name]; });
    }
    return loaded[name];
  }
  function Project(data) {
    var self = this;
    this.data = data;
    this.name = data.name;
    this.nodes = [];
    this.byKey = Object.create(null);
    KINDS.forEach(function (kind) {
      data[kind].forEach(function (row) {
        var node = { project: self, number: self.nodes.length, kind: kind, row: row, out: [], into: [], unknown: 0 };
        var file = kind === 'entry' ? row[4] : kind === 'code' ? row[1] : kind === 'table' ? row[2] : -1;
        node.file = kind === 'file' ? node.number : file;
        node.line = kind === 'entry' ? row[5] : kind === 'code' ? row[2] : kind === 'table' ? row[3] : 0;
        node.name = kind === 'entry' ? entryName(row[0], row[1], row[2]) : row[0];
        node.key = kind === 'entry' ? row[7] : kind === 'code'
          ? (file < 0 ? '' : data.file[file][0]) + '::' + row[0] + (row[4] ? '@' + row[4] : '') : row[0];
        while (self.byKey[kind + '/' + node.key]) node.key += '~';
        self.byKey[kind + '/' + node.key] = node;
        self.nodes.push(node);
      });
    });
    Object.keys(data.edges).forEach(function (type) {
      data.edges[type].forEach(function (e) {
        var edge = { type: type, from: self.nodes[e[0]], to: self.nodes[e[1]], sure: !!e[2], way: data.ways[e[3]], at: e[4] || [] };
        edge.from.out.push(edge);
        edge.to.into.push(edge);
      });
    });
    data.unknown.forEach(function (u) { if (u[1] >= 0) self.nodes[u[1]].unknown++; });
  }
  Project.prototype.path = function (file) { return file < 0 ? '' : this.data.file[file][0]; };
  Project.prototype.source = function (file, line) {
    return this.data.url + '/blob/' + this.data.commit + '/' + this.path(file).split('/').map(encodeURIComponent).join('/') + (line ? '#L' + line : '');
  };
  function entryName(name, method, kind) { return method ? method + ' ' + name : (ENTRY[kind] || kind) + ' ' + name; }
  function address(project, kind, key) { return '#/' + [project, kind, key].filter(Boolean).map(encodeURIComponent).join('/'); }
  function href(node) { return address(node.project.name, node.kind, node.key); }

  /* Everything run from there, or with back everything that runs it; along
     the certain ways first, as reqkb does it (reqkb/releases.py). */
  function spread(starts, back) {
    var found = new Map();
    starts.forEach(function (n) { found.set(n, { sure: true, edge: null }); });
    [true, false].forEach(function (sure) {
      var waiting = Array.from(found.keys());
      for (var i = 0; i < waiting.length; i++) {
        (back ? waiting[i].into : waiting[i].out).forEach(function (e) {
          var next = back ? e.from : e.to;
          if ((e.type !== 'runs' && e.type !== 'calls') || found.has(next) || (sure && !e.sure)) return;
          found.set(next, { sure: sure, edge: e });
          waiting.push(next);
        });
      }
    });
    return found;
  }

  /* ---- Pieces of a page */
  function maybe(sure) { return sure ? null : el('span', 'kg-maybe', '可能'); }
  function dot(kind) { return el('i', 'kg-dot k-' + kind); }
  function nodeLink(node, most) {
    var a = link('kg-node', href(node), short(node.name, most || 90));
    a.title = node.name;
    return el('span', '', dot(node.kind), a, node.kind === 'requirement' ? ' ' + node.row[1] : null);
  }
  function placeLink(project, file, line) {
    if (file < 0) return null;
    var a = link('kg-place', project.source(file, line), project.path(file) + (line ? ':' + line : ''));
    a.target = '_blank'; a.rel = 'noopener noreferrer';
    return a;
  }
  function places(edge) {
    var project = edge.from.project;
    return edge.at.slice(0, 3).map(function (p) {
      return Array.isArray(p) ? placeLink(project, p[0], p[1]) : placeLink(project, edge.from.file, p);
    }).concat(edge.at.length > 3 ? el('span', 'muted', '共 ' + edge.at.length + ' 处') : []);
  }
  function row() {
    var item = el('li', '');
    for (var i = 0; i < arguments.length; i++) add(item, arguments[i]);
    return item;
  }
  /* A list that shows more on request; make(item) gives a row. */
  function list(items, make, cls) {
    var box = el('div', ''), ul = el('ul', 'kg-list ' + (cls || '')), at = 0;
    var more = button('kg-more', '', next);
    function next() {
      items.slice(at, at + PAGE).forEach(function (item) { ul.appendChild(make(item)); });
      at += PAGE;
      more.textContent = '再列 ' + Math.min(PAGE, items.length - at) + ' 个，共 ' + num(items.length) + ' 个';
      more.hidden = at >= items.length;
    }
    box.appendChild(ul); box.appendChild(more);
    next();
    return box;
  }
  function section(title, items, make, note, cls) {
    if (!items.length) return null;
    return el('section', 'kg-part', el('h2', '', title, el('span', 'kg-count', num(items.length))),
      note ? el('p', 'muted', note) : null, list(items, make, cls));
  }
  function bySure(a, b) { return b.sure - a.sure || (a.node.name < b.node.name ? -1 : 1); }

  /* ---- Drawing. Two columns joined by lines: left and right are
     {label, kind, href, title}, links are [left, right, weight, class]. */
  var SVG = 'http://www.w3.org/2000/svg';
  function s(tag, attrs, text) {
    var node = document.createElementNS(SVG, tag);
    Object.keys(attrs).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function pairs(left, right, links, label) {
    // Each on the right stands near the middle of those it is joined to.
    var place = right.map(function (_, r) {
      var mine = links.filter(function (l) { return l[1] === r; });
      return mine.reduce(function (sum, l) { return sum + l[0]; }, 0) / (mine.length || 1);
    });
    var order = right.map(function (_, r) { return r; }).sort(function (a, b) { return place[a] - place[b]; });
    var step = 26, height = Math.max(left.length, right.length) * step + 16, width = 760, x1 = 250, x2 = 510;
    var gapL = (height - 16) / left.length, gapR = (height - 16) / right.length;
    var yL = function (i) { return 8 + gapL * (i + 0.5); }, yR = function (r) { return 8 + gapR * (order.indexOf(r) + 0.5); };
    var most = Math.max.apply(null, links.map(function (l) { return l[2]; }).concat(1));
    var svg = s('svg', { viewBox: '0 0 ' + width + ' ' + height, role: 'img', 'aria-label': label });
    var lines = links.map(function (l) {
      var a = yL(l[0]), b = yR(l[1]), mid = (x1 + x2) / 2;
      var line = s('path', { d: 'M' + x1 + ' ' + a + 'C' + mid + ' ' + a + ' ' + mid + ' ' + b + ' ' + x2 + ' ' + b,
        'class': 'kg-line ' + (l[3] || ''), 'stroke-width': (1 + 3 * Math.sqrt(l[2] / most)).toFixed(1) });
      svg.appendChild(line);
      return line;
    });
    function side(items, x, anchor, y, at) {
      items.forEach(function (item, i) {
        var a = s('a', { 'class': 'kg-end', href: item.href });
        a.appendChild(s('title', {}, item.title || item.label));
        a.appendChild(s('circle', { cx: x, cy: y(i), r: 5, 'class': 'k-' + item.kind }));
        a.appendChild(s('text', { x: x + (anchor === 'end' ? -12 : 12), y: y(i) + 4, 'text-anchor': anchor }, short(item.label, 32)));
        function mark(on) {
          svg.classList.toggle('is-marked', on);
          lines.forEach(function (line, n) { line.classList.toggle('is-on', on && links[n][at] === i); });
        }
        ['mouseenter', 'focus'].forEach(function (e) { a.addEventListener(e, function () { mark(true); }); });
        ['mouseleave', 'blur'].forEach(function (e) { a.addEventListener(e, function () { mark(false); }); });
        svg.appendChild(a);
      });
    }
    side(left, x1, 'end', yL, 0);
    side(right, x2, 'start', yR, 1);
    return el('div', 'kg-figure', svg);
  }

  /* What is next to one thing: who leads to it, and where it leads. */
  var MOST = 14;
  function around(node, left, right) {
    function cut(items) {
      return items.length > MOST ? items.slice(0, MOST - 1).concat({ more: items.length - MOST + 1 }) : items;
    }
    left = cut(left); right = cut(right);
    var rows = Math.max(left.length, right.length, 3), step = 28, height = rows * step + 16, width = 960, mid = height / 2;
    var svg = s('svg', { viewBox: '0 0 ' + width + ' ' + height, role: 'img', 'aria-label': node.name + ' 的上下游' });
    function side(items, x, anchor, edge) {
      var gap = (height - 16) / Math.max(items.length, 1);
      items.forEach(function (item, i) {
        var y = 8 + gap * (i + 0.5), half = (x + edge) / 2;
        svg.appendChild(s('path', { d: 'M' + x + ' ' + y + 'C' + half + ' ' + y + ' ' + half + ' ' + mid + ' ' + edge + ' ' + mid,
          'class': 'kg-line is-on ' + (item.cls || '') + (item.sure === false ? ' is-possible' : ''), 'stroke-width': 1.6 }));
        var at = x + (anchor === 'end' ? -12 : 12);
        if (item.more) {
          svg.appendChild(s('text', { x: at, y: y + 4, 'text-anchor': anchor, 'class': 'kg-rest' }, '还有 ' + item.more + ' 个，见下面'));
          return;
        }
        var a = s('a', { 'class': 'kg-end', href: href(item.node) });
        a.appendChild(s('title', {}, item.node.name + (item.node.kind === 'requirement' ? ' ' + item.node.row[1] : '')));
        a.appendChild(s('circle', { cx: x, cy: y, r: 5, 'class': 'k-' + item.node.kind }));
        a.appendChild(s('text', { x: at, y: y + 4, 'text-anchor': anchor }, (item.what ? item.what + ' ' : '') + short(item.node.name, 32)));
        svg.appendChild(a);
      });
    }
    side(left, 290, 'end', 400);
    side(right, 670, 'start', 560);
    svg.appendChild(s('rect', { x: 400, y: mid - 18, width: 160, height: 36, rx: 9, 'class': 'kg-self k-' + node.kind }));
    svg.appendChild(s('text', { x: 480, y: mid + 5, 'text-anchor': 'middle', 'class': 'kg-self-text' }, short(node.name, 20)));
    return el('div', 'kg-figure is-wide', svg);
  }
  /* One for each neighbour, the certain ones first. */
  function neighbours(edges, end) {
    var seen = new Map();
    edges.forEach(function (e) {
      var other = e[end], known = seen.get(other);
      if (!known) seen.set(other, known = { node: other, sure: false, edges: [], what: '', cls: '' });
      known.edges.push(e);
      known.sure = known.sure || e.sure;
      if (TOUCH[e.type] && known.what.indexOf(TOUCH[e.type]) < 0) known.what += (known.what ? '、' : '') + TOUCH[e.type];
      if (e.type === 'writes') known.cls = 'is-write'; else if (TOUCH[e.type] && !known.cls) known.cls = 'is-read';
    });
    return Array.from(seen.values()).sort(bySure);
  }
  function only(types, edges) { return edges.filter(function (e) { return types.indexOf(e.type) >= 0; }); }
  var TABLE = ['writes', 'reads', 'alters', 'mentions'];

  /* ---- A thing */
  function relation(n) {
    var ways = [];
    n.edges.forEach(function (e) { var w = WAY[e.way]; if (w && ways.indexOf(w) < 0) ways.push(w); });
    return row(n.what ? el('span', 'kg-touch ' + n.cls, n.what) : null, nodeLink(n.node), maybe(n.sure),
      ways.length ? el('span', 'kg-way', ways.join('、')) : null,
      el('span', 'kg-places', n.edges.reduce(function (all, e) { return all.concat(places(e)); }, []).slice(0, 4)));
  }
  function plain(n) { return row(nodeLink(n.node), maybe(n.sure), el('span', 'kg-places', placeLink(n.node.project, n.node.file, n.node.line))); }
  function reached(found, kind) {
    var all = [];
    found.forEach(function (how, node) { if (how.edge && node.kind === kind) all.push({ node: node, sure: how.sure }); });
    return all.sort(bySure);
  }
  var pages = {
    entry: function (node) {
      var steps = spread([node]), tables = neighbours(only(TABLE, node.out), 'to');
      var runs = neighbours(only(['runs', 'calls'], node.out), 'to'), prs = neighbours(only(['changed'], node.into), 'from');
      var above = neighbours(only(['runs', 'calls'], node.into), 'from');
      // Each function under the one it was first reached from.
      var under = new Map(), order = [];
      steps.forEach(function (how, n) {
        if (how.edge) { if (!under.has(how.edge.from)) under.set(how.edge.from, []); under.get(how.edge.from).push(n); }
      });
      (function walk(from, depth) {
        (under.get(from) || []).forEach(function (n) { order.push({ node: n, how: steps.get(n), depth: depth }); walk(n, depth + 1); });
      })(node, 0);
      return [
        around(node, above.concat(prs), runs.concat(tables)),
        section('涉及的表', tables, function (t) {
          // The lines are those of the functions on the way.
          var at = [];
          steps.forEach(function (_, n) { n.out.forEach(function (e) { if (n !== node && e.to === t.node) at = at.concat(places(e)); }); });
          return row(el('span', 'kg-touch ' + t.cls, t.what), nodeLink(t.node), maybe(t.sure), el('span', 'kg-places', at.slice(0, 4)));
        }, '这个起点可能用到的表，不是每次都会用到。'),
        section('经过的函数', order, function (o) {
          var item = row(nodeLink(o.node), maybe(o.how.sure), WAY[o.how.edge.way] ? el('span', 'kg-way', WAY[o.how.edge.way]) : null,
            neighbours(only(TABLE, o.node.kind === 'code' ? o.node.out : []), 'to').map(function (t) { return el('span', 'kg-touch ' + t.cls, t.what + ' ' + t.node.name); }),
            el('span', 'kg-places', places(o.how.edge).slice(0, 1)));
          item.style.setProperty('--depth', Math.min(o.depth, 8));
          return item;
        }, '缩进表示谁调用谁，每个函数只列一次，后面是调用它的那一行。', 'is-tree'),
        section('谁会走到它', above, relation),
        section('改过它的 PR 和 issue', prs, plain)
      ];
    },
    code: function (node) {
      var used = neighbours(only(['calls', 'runs', 'uses'], node.into), 'from');
      var uses = neighbours(only(['calls', 'uses'], node.out), 'to');
      var tables = neighbours(only(TABLE, node.out), 'to'), prs = neighbours(only(['changed'], node.into), 'from');
      return [
        around(node, used.concat(prs), tables.concat(uses)),
        section('会影响的接口和任务', reached(spread([node], true), 'entry'), plain, '顺着调用往上，能走到它的起点。'),
        section('谁在用它', used, relation),
        section('它读写的表', tables, relation),
        section('它用到的', uses, relation),
        section('还有它写的行的 PR 和 issue', prs, plain)
      ];
    },
    table: function (node) {
      var all = neighbours(only(TABLE, node.into), 'from'), prs = neighbours(only(['changed'], node.into), 'from');
      var direct = all.filter(function (n) { return n.node.kind === 'code'; });
      var entries = all.filter(function (n) { return n.node.kind === 'entry'; });
      var same = index.table.find(function (t) { return index.projects[t[0]].name === node.project.name && t[1] === node.row[0]; });
      var others = same && sharing(same[3]) > 1;
      return [
        others ? el('p', '', link('', address('', 'concept', same[3]), '别的项目里也有同名的表，对比一下')) : null,
        around(node, entries.concat(prs), direct),
        section('直接读写它的函数', direct, relation),
        section('会用到它的接口和任务', entries, function (n) {
          return row(el('span', 'kg-touch ' + n.cls, n.what), nodeLink(n.node), maybe(n.sure), el('span', 'kg-places', placeLink(n.node.project, n.node.file, n.node.line)));
        }),
        section('改过它的 PR 和 issue', prs, plain)
      ];
    },
    requirement: function (node) {
      var by = { code: [], entry: [], table: [], file: [] };
      neighbours(only(['changed'], node.out), 'to').forEach(function (n) { by[n.node.kind].push(n); });
      var direct = by.entry.map(function (n) { return n.node; });
      var passed = reached(spread(by.code.map(function (n) { return n.node; }), true), 'entry')
        .filter(function (n) { return direct.indexOf(n.node) < 0; });
      return [
        around(node, [], by.entry.concat(by.table, by.code, by.file)),
        section('改过的接口和任务', by.entry, plain), section('改过的表', by.table, plain),
        section('写过的函数和类', by.code, plain, '现在还有它写的行。'),
        section('没改过、但会走到这些函数的接口和任务', passed, plain),
        section('改过的文件', by.file, plain)
      ];
    },
    file: function (node) {
      var inside = node.project.nodes.filter(function (n) { return n.file === node.number && n !== node; });
      function of(kind) { return inside.filter(function (n) { return n.kind === kind; }).sort(function (a, b) { return a.line - b.line; }).map(function (n) { return { node: n, sure: true }; }); }
      var prs = neighbours(only(['changed'], node.into), 'from');
      return [
        node.row[1] || inside.length ? null : el('p', 'muted', '没有分析这个文件的调用关系。'),
        section('接口和任务', of('entry'), plain), section('数据表', of('table'), plain), section(isTemplate(node) ? '模板里的部分' : '函数和类', of('code'), plain),
        section('改过它的 PR 和 issue', prs, plain)
      ];
    }
  };
  function isTemplate(node) { return /\.(?:html?|txt|xml)$/.test(node.project.path(node.file)); }
  function kindOf(node) {
    if (node.kind === 'entry' && !node.row[1]) return ENTRY[node.row[2]] || node.row[2];
    return node.kind === 'code' && isTemplate(node) ? '模板' : ONE[node.kind];
  }
  function showNode(project, kind, key) {
    var node = project.byKey[kind + '/' + key];
    if (!node) return missing('这个图谱里没有“' + key + '”。项目更新后，名字可能变了。');
    trail([[project.name, address(project.name)], [LABEL[kind], address(project.name, kind)], [short(node.name, 40)]]);
    var head = el('header', 'kg-head', el('p', 'kg-kind', dot(kind), kindOf(node)),
      el('h2', 'kg-name', kind === 'requirement' ? node.name + ' ' + node.row[1] : node.name));
    var about = el('p', 'muted');
    if (kind === 'requirement') {
      // GitHub leads from the number of an issue to the pull request.
      var a = link('', project.data.url + '/issues/' + node.name.replace(/\D/g, ''), '在 GitHub 上看');
      a.target = '_blank'; a.rel = 'noopener noreferrer';
      add(about, [a, '，' + node.row[2] + ' 个提交']);
    } else {
      add(about, placeLink(project, node.file, node.line));
      if (kind === 'entry') add(about, [node.row[3] ? '，' + node.row[3] : '', node.row[6] ? '，' + node.row[6] : '']);
      if (kind === 'table') add(about, [node.row[1] ? '，模型 ' + node.row[1] : '', node.row[4] ? '，表名按框架规则推出' : '']);
      if (business(node)) add(head, el('p', '', business(node)[0] + '：' + business(node)[1], el('span', 'muted', '（AI 写的，没有经过项目方确认）')));
    }
    add(head, about);
    if (kind !== 'code' && kind !== 'file' && inMap(node)) add(head, el('p', '', link('', mapAddress(project, node), '在三维图里看')));
    if (node.unknown) add(head, el('p', 'kg-warn', '它有 ' + node.unknown + ' 处没查清，下面可能不全。'));
    var parts = pages[kind](node).filter(Boolean);
    show([head].concat(parts, parts.some(function (p) { return p.tagName === 'SECTION'; }) ? [] : el('p', 'muted', '没有查到它和别的东西的关系。不等于没有。')));
  }

  /* ---- A project */
  function group(name) {  // the first part of an address that tells something
    var parts = name.replace(/<dynamic>/g, '').split('/').filter(function (p) { return p && !/^(?:api|v\d+|rest|<.*|\{.*|:.*|\[.*|\(.*|\^.*|\*.*)$/i.test(p); });
    return parts.length ? '/' + parts[0] : '/';
  }
  /* ---- The map: a part of the project in layers. Without a centre, the
     tables that most entries and requirements lead to; else what is next to
     the centre, which is a node or {group, members}, entries put together by
     their address. site/graph/names/ has business names for some projects. */
  function business(node) { var names = node.project.data.names; return names && node.kind === 'table' ? names[node.name] : null; }
  function calledBy(table) { return neighbours(only(TABLE, table.into), 'from').filter(function (n) { return n.node.kind === 'entry'; }); }
  function tablesOf(node) { return neighbours(only(node.kind === 'entry' ? TABLE : ['changed'], node.out), 'to').filter(function (n) { return n.node.kind === 'table'; }); }
  function changers(node) {
    return neighbours(only(['changed'], node.into), 'from').sort(function (a, b) { return b.node.name.replace(/\D/g, '') - a.node.name.replace(/\D/g, ''); });
  }
  function changedEntries(node) { return neighbours(only(['changed'], node.out), 'to').filter(function (n) { return n.node.kind === 'entry'; }); }
  function certain(found) { return found.filter(function (n) { return n.sure; }); }
  function groupOf(entry) { return entry.row[1] ? group(entry.row[0]) : ENTRY[entry.row[2]] || entry.row[2]; }
  function inMap(node) {
    return node.kind === 'table' || (node.kind === 'entry' && (tablesOf(node).length || changers(node).length)) ||
      (node.kind === 'requirement' && (tablesOf(node).length || changedEntries(node).length));
  }
  /* The most frequent of what each of these leads to; with use, a count of
     all that lead to one, what is mostly for these comes before what all have. */
  function common(from, to, but, use) {
    var seen = new Map();
    from.forEach(function (node) { to(node).forEach(function (n) { if (n.node !== but) seen.set(n.node, (seen.get(n.node) || 0) + 1); }); });
    if (use) seen.forEach(function (count, node) { seen.set(node, count * count / use(node)); });
    return Array.from(seen.keys()).sort(function (a, b) { return seen.get(b) - seen.get(a) || a.number - b.number; });
  }
  /* Entries as they are if there is room, else put together by address. */
  function together(entries, most) {
    if (entries.length <= most) return entries.map(function (e) { return { node: e, members: [e] }; });
    var by = Object.create(null);
    entries.forEach(function (e) { (by[groupOf(e)] = by[groupOf(e)] || []).push(e); });
    var names = Object.keys(by).sort(function (a, b) { return by[b].length - by[a].length || (a < b ? -1 : 1); });
    if (names.length === 1) return together(entries.slice(0, most), most);
    return names.slice(0, most).map(function (name) {
      return by[name].length === 1 ? { node: by[name][0], members: by[name] } : { group: name, members: by[name] };
    });
  }
  function picture(project, centre, narrow) {
    var most = centre ? (narrow ? 4 : 12) : (narrow ? 8 : 12), sure = !centre;
    function fits(found) { return sure ? certain(found) : found; }
    function nodesOf(found) { return found.map(function (n) { return n.node; }); }
    var tables, entries, prs, all = {};
    if (!centre) {
      var weight = new Map();
      project.nodes.forEach(function (n) {
        if (n.kind === 'table' && n.name !== '<dynamic>') weight.set(n, certain(calledBy(n)).length + changers(n).length);
      });
      tables = Array.from(weight.keys()).sort(function (a, b) { return weight.get(b) - weight.get(a) || a.number - b.number; }).slice(0, most);
      prs = common(tables, changers);
      entries = common(tables, function (t) { return certain(calledBy(t)); });
    } else if (centre.kind === 'table') {
      var users = calledBy(centre);
      entries = nodesOf(users);
      all.possible = users.length - certain(users).length;
      prs = nodesOf(changers(centre));
      all.beside = common(entries, function (e) { return certain(tablesOf(e)); }, centre, function (t) { return certain(calledBy(t)).length; }).slice(0, narrow ? 2 : 4);
      tables = [centre].concat(all.beside);
    } else if (centre.kind === 'requirement') {
      tables = nodesOf(tablesOf(centre));
      entries = nodesOf(changedEntries(centre));
      prs = [centre];
    } else {
      entries = centre.group ? centre.members.slice().sort(function (a, b) { return tablesOf(b).length - tablesOf(a).length || a.number - b.number; }) : [centre];
      tables = common(entries, tablesOf);
      prs = common(entries, changers);
    }
    all.tables = tables.length; all.entries = entries.length; all.prs = prs.length;
    tables = tables.slice(0, narrow ? 6 : most); prs = prs.slice(0, Math.min(most, 8));  // their names are long
    var pages = centre && centre.group ? together(entries.slice(0, most), most) : together(entries, most);

    var named = !!project.data.names, layers = [['req', '需求', '当初为什么做']].concat(
      named ? [['object', '业务对象', '业务上叫什么']] : [], [['table', '数据表', '存在哪里'], ['page', '页面和接口', '谁在用']]);
    var nodes = [], links = [], at = new Map(), cut = narrow ? 14 : 22;
    function put(layer, label, title, target, over) {
      var node = { layer: layer, label: label, title: title, target: target, over: over, centre: !!centre && target === centre };
      nodes.push(node);
      return node;
    }
    prs.forEach(function (r) { at.set(r, put(0, short(r.name + ' ' + r.row[1], cut), r.name + ' ' + r.row[1], r)); });
    tables.forEach(function (t) {
      var node = put(layers.length - 2, short(t.name, cut), t.name, t), known = business(t);
      at.set(t, node);
      if (!known) return;
      node.top = put(1, known[0], known[1], t, node);
      links.push({ a: node.top, b: node });
    });
    var bottom = pages.map(function (p) {
      if (p.group) return put(layers.length - 1, short(p.group, cut - 5) + '（' + p.members.length + '）', p.group + '：' + p.members.length + ' 个', p);
      // Addresses differ at the end.
      var name = p.node.name, method = p.node.row[1] ? p.node.row[1] + ' ' : '', room = cut - method.length - 1;
      return put(layers.length - 1, name.length > cut ? method + '…' + name.slice(-room) : name, name, p.node);
    });
    prs.forEach(function (r) {
      tablesOf(r).forEach(function (t) { var to = at.get(t.node); if (to) links.push({ a: at.get(r), b: to.top || to, maybe: !t.sure }); });
    });
    pages.forEach(function (p, i) {
      var seen = new Map();
      p.members.forEach(function (e) {
        fits(tablesOf(e)).forEach(function (t) { if (at.has(t.node)) seen.set(at.get(t.node), seen.get(at.get(t.node)) || t.sure); });
        // Straight to a requirement only if the picture is about one of the two.
        if (centre && centre.kind !== 'table') changers(e).forEach(function (r) { if (at.has(r.node)) seen.set(at.get(r.node), true); });
      });
      seen.forEach(function (certainly, node) { links.push({ a: node, b: bottom[i], maybe: !certainly }); });
    });
    if (centre && !centre.group) {  // of a group all is about it
      links.forEach(function (l) {
        l.lit = l.a.centre || l.b.centre || (l.a.over === l.b && links.some(function (o) {
          return (o.a.centre && o.b === l.a) || (o.b.centre && o.a === l.b);
        }));
        if (l.lit) l.a.lit = l.b.lit = true;
      });
      nodes.forEach(function (n) { if (n.centre) n.lit = true; });
    }
    return { layers: layers, nodes: nodes, links: links, tables: tables, prs: prs, pages: pages, all: all };
  }
  function mapAddress(project, centre) {
    var base = address(project.name);
    return centre ? base + '/map/' + (centre.group ? 'group/' + encodeURIComponent(centre.group) : centre.kind + '/' + encodeURIComponent(centre.key)) : base;
  }
  function calls(table) { var known = business(table); return known ? known[0] : table.name; }
  function describe(project, centre, drawn) {
    function part(shown, all, unit) { return num(all) + ' ' + unit + (shown < all ? '，画了 ' + num(shown) + ' ' + unit.charAt(0) : ''); }
    var entries = drawn.pages.reduce(function (sum, p) { return sum + p.members.length; }, 0);
    var grouped = drawn.pages.some(function (p) { return p.group; });
    if (!centre) {
      var d = project.data;
      return [el('p', '', '这里只是一部分：画了' + (drawn.tables.length < d.table.length ? '牵连最广的 ' + drawn.tables.length + ' 张表（全部 ' + num(d.table.length) + ' 张）' : '全部 ' + d.table.length + ' 张表') + '，和它们相连的 ' +
        drawn.prs.length + ' 个 PR / issue（全部 ' + num(d.requirement.length) + ' 个）、' + num(entries) + ' 个接口和任务' + (grouped ? '（按地址归成 ' + drawn.pages.length + ' 组，全部 ' : '（全部 ') + num(d.entry.length) + ' 个）。'),
        el('p', '', '点一个名称，或者在上面搜，就换成以它为中心。')];
    }
    var rows = el('dl', '');
    function say(head, value) { if (value) add(rows, [el('dt', '', head), el('dd', '', value)]); }
    var known = !centre.group && business(centre), title = centre.group ? centre.group : centre.name;
    var using = part(entries, drawn.all.entries, '个接口和任务') + (grouped ? '（按地址归成 ' + drawn.pages.length + ' 组）' : '') + (drawn.all.possible ? '，其中 ' + num(drawn.all.possible) + ' 个只是可能' : '');
    var changed = num(drawn.all.prs) + ' 个 PR / issue' + (drawn.prs.length < drawn.all.prs ? '，画了' + (centre.kind === 'table' ? '最近的 ' : '其中 ') + drawn.prs.length + ' 个' : '');
    var names = drawn.tables.map(calls).join('、') + (drawn.tables.length < drawn.all.tables ? ' 等 ' + drawn.all.tables + ' 张' : '');
    if (centre.kind === 'table') {
      if (known) { title = known[0]; say('是什么', known[1]); }
      say('存在哪里', centre.name + ' 表');
      say('谁在用', drawn.all.entries ? using : '没有查到，不等于没有');
      say('为什么改过', drawn.all.prs ? changed : '没有查到');
      if (drawn.all.beside.length) say('常一起用的', drawn.all.beside.map(calls).join('、'));
    } else if (centre.kind === 'requirement') {
      title = centre.name + ' ' + centre.row[1];
      say('改过的表', names); say('改过的接口', drawn.all.entries ? using : '');
    } else {
      if (centre.group) say('是什么', '地址或类型相同的 ' + using);
      say('用到什么', names || '没有查到'); say('为什么改过', drawn.all.prs ? changed : '没有查到');
    }
    return [el('h3', '', title), rows, el('p', '', link('', centre.group ? address(project.name, 'entry') + '?' + encodeURIComponent(centre.group) : href(centre),
      centre.group ? '列出这些接口' : '看全部关系和代码位置'))];
  }
  function mapOf(project, centre) {
    if (!project.nodes.some(function (n) { return n.kind === 'table'; })) return null;
    var box = el('div', 'omap'), stage = el('div', 'omap-stage', s('svg', { 'aria-hidden': 'true' }));
    var about = el('div', 'omap-about'), modes = el('div', 'omap-modes'), found = el('div', 'kg-found');
    [['3d', '三维'], ['flat', '平面']].forEach(function (m) {
      var b = el('button', '', m[1]);
      b.type = 'button'; b.dataset.mode = m[0]; b.setAttribute('aria-pressed', String(m[0] === '3d'));
      modes.appendChild(b);
    });
    modes.setAttribute('role', 'group'); modes.setAttribute('aria-label', '怎么看');
    var ask = el('input', 'kg-filter'), back = button('kg-more', '回到牵连最广的表', function () { go(null); });
    ask.type = 'search'; ask.placeholder = '换一个中心：' + (project.data.names ? '业务名、' : '') + '表、接口或 PR'; ask.setAttribute('aria-label', '换一个中心');
    add(box, [el('div', 'omap-bar', modes, ask, back, el('p', 'omap-tip', el('span', '', '左右拖动可以转。'), '虚线表示可能。')), found, stage, about]);
    var part = el('section', 'kg-part kg-map', el('h2', '', '三维图'), project.data.names
      ? el('p', 'muted', '业务对象的中文名和说明是 AI 根据代码里的表名和字段写的，没有经过 ' + project.name + ' 项目方确认，可能不准。') : null, box);
    var map = null, narrow = false;
    function draw() {
      narrow = stage.clientWidth < 640;
      var drawn = picture(project, centre, narrow);
      map.show(drawn.layers, drawn.nodes, drawn.links);
      about.textContent = '';
      add(about, describe(project, centre, drawn));
      back.hidden = !centre;
    }
    function go(next) {
      if (next === centre) return;
      centre = next; found.textContent = ''; ask.value = '';
      history.pushState(null, '', mapAddress(project, centre));
      draw();
    }
    var choices = [];
    ask.addEventListener('input', function () {
      var words = ask.value.toLowerCase().split(/\s+/).filter(Boolean);
      found.textContent = ''; choices = [];
      if (!words.length) return;
      choices = project.nodes.filter(function (n) {
        return (n.kind === 'table' || n.kind === 'entry' || n.kind === 'requirement') && words.every(function (w) { return textOf(n).indexOf(w) >= 0; }) && inMap(n);
      }).map(function (n) { return { node: n, rank: Math.min(rank(n.name, words), rank(calls(n), words)) }; })
        .sort(function (a, b) { return (b.node.kind === 'table') - (a.node.kind === 'table') || a.rank - b.rank || a.node.name.length - b.node.name.length; });
      add(found, choices.length ? choices.slice(0, 8).map(function (c) {
        var n = c.node, known = business(n);
        return button('', [dot(n.kind), known ? known[0] + ' ' : '', short(n.name + (n.kind === 'requirement' ? ' ' + n.row[1] : ''), 60)], function () { go(n); });
      }).concat(choices.length > 8 ? el('span', 'muted', '还有 ' + (choices.length - 8) + ' 个，多写几个字') : []) : el('span', 'muted', '没有找到和表、接口或 PR 有关系的。'));
    });
    ask.addEventListener('keydown', function (e) { if (e.key === 'Enter' && choices.length) { e.preventDefault(); go(choices[0].node); } });
    // It is measured once it is in the page.
    part.start = function () {
      map = window.LayerMap(box, function (node) { go(node.target); });
      draw();
      var wide = stage.clientWidth;
      if (window.ResizeObserver) new ResizeObserver(function () {
        if (!stage.clientWidth || stage.clientWidth === wide) return;
        wide = stage.clientWidth;
        if ((wide < 640) !== narrow) draw(); else map.size();
      }).observe(stage);
    };
    return part;
  }
  function overview(project) {
    var groups = Object.create(null), tables = new Map(), links = Object.create(null);
    project.nodes.forEach(function (n) {
      if (n.kind !== 'entry') return;
      var name = groupOf(n);
      only(['writes', 'reads'], n.out).forEach(function (e) {
        groups[name] = (groups[name] || 0) + 1;
        tables.set(e.to, (tables.get(e.to) || 0) + 1);
        var l = links[name + '\n' + e.to.number] = links[name + '\n' + e.to.number] || [name, e.to, 0, ''];
        l[2]++;
        if (e.type === 'writes') l[3] = 'is-write';
      });
    });
    var left = Object.keys(groups).sort(function (a, b) { return groups[b] - groups[a]; }).slice(0, 18);
    var right = Array.from(tables.keys()).sort(function (a, b) { return tables.get(b) - tables.get(a); }).slice(0, 20);
    if (!left.length) return null;
    var cut = Object.keys(groups).length > left.length || tables.size > right.length;
    return el('section', 'kg-part', el('h2', '', '哪些接口用哪些表'),
      el('p', 'muted', '左边是按地址归组的接口，右边是表。橙色线会写，蓝色线只读，越粗接口越多。' + (cut ? '只画了关系最多的 ' + left.length + ' 组和 ' + right.length + ' 张表。' : '')),
      pairs(left.map(function (name) { return { label: name, kind: 'entry', href: address(project.name, 'entry') + '?' + encodeURIComponent(name) }; }),
        right.map(function (t) { return { label: t.name, kind: 'table', href: href(t) }; }),
        Object.keys(links).map(function (k) { return links[k]; }).map(function (l) { return [left.indexOf(l[0]), right.indexOf(l[1]), l[2], l[3] || 'is-read']; })
          .filter(function (l) { return l[0] >= 0 && l[1] >= 0; }), '接口和表的关系'));
  }
  function showProject(project, kind, filter, centre) {
    var d = project.data, info = index.projects.find(function (p) { return p.name === project.name; });
    trail([[project.name, kind ? address(project.name) : null]].concat(kind ? [[LABEL[kind]]] : []));
    var gh = link('', d.url, d.url.replace('https://github.com/', ''));
    var commit = link('', d.url + '/tree/' + d.commit, d.commit.slice(0, 7));
    [gh, commit].forEach(function (a) { a.target = '_blank'; a.rel = 'noopener noreferrer'; });
    var head = el('header', 'kg-head', el('h2', 'kg-name', project.name),
      el('p', 'muted', gh, '，提交 ', commit, '（' + d.date + '），' + d.license[0] + ' 许可' + (info.frameworks.length ? '，用 ' + info.frameworks.join('、') : '')));
    var tabs = el('div', 'kg-tabs');
    ['entry', 'table', 'code', 'requirement', 'library', 'file'].forEach(function (k) {
      var count = k === 'library' ? d.libraries.length : d[k].length;
      var tab = link(k === kind ? 'is-on' : '', address(project.name, k), [dot(k), LABEL[k] + ' ' + num(count)]);
      if (k === kind) tab.setAttribute('aria-current', 'page');
      tabs.appendChild(tab);
    });
    if (!kind) {
      var missed = {};
      d.unknown.forEach(function (u) { missed[u[0]] = (missed[u[0]] || 0) + 1; });
      var told = { call: '处调用查不到去向', entry: '个接口有一部分看不懂', declaration: '处声明看不懂', request: '处页面请求没对上接口', language: '种语言没有分析' };
      var what = Object.keys(told).filter(function (k) { return missed[k]; }).map(function (k) { return num(missed[k]) + ' ' + told[k]; });
      var map = mapOf(project, centre || null);
      var about = info.about[1] ? el('section', 'kg-about', el('h3', '', '这个项目是做什么的'), el('p', '', info.about[1]),
        el('p', 'muted', '这段介绍由 AI 根据项目自己的说明文档写成。')) : null;
      show([head, about, tabs, map, overview(project) || el('p', 'muted', '没有查到接口读写表的关系，可以从上面的分类往下看。'),
        what.length ? el('p', 'kg-warn', '没查清的：' + what.join('，') + '。') : null]);
      if (map) map.start();
      return;
    }
    if (kind === 'library') {
      return show([head, tabs, list(d.libraries, function (l) {
        return row(dot('library'), link('kg-node', address('library', l[0], l[1]), l[1]), el('span', 'kg-way', l[0]), el('span', 'muted', l[2]), el('span', 'kg-places', fileLink(info, l[3])));
      })]);
    }
    var box = el('input', 'kg-filter'), result = el('div', '');
    box.type = 'search'; box.placeholder = '筛选' + LABEL[kind]; box.setAttribute('aria-label', box.placeholder);
    box.value = filter || '';
    var nodes = project.nodes.filter(function (n) { return n.kind === kind; });
    function apply() {
      var words = box.value.toLowerCase().split(/\s+/).filter(Boolean);
      var fits = nodes.filter(function (n) { var text = textOf(n); return words.every(function (w) { return text.indexOf(w) >= 0; }); });
      result.textContent = '';
      add(result, fits.length ? list(fits, function (n) { return plain({ node: n, sure: true }); }) : el('p', 'muted', '没有符合的。'));
    }
    box.addEventListener('input', apply);
    apply();
    show([head, tabs, box, result]);
  }
  function fileLink(info, path) {
    var a = link('kg-place', info.url + '/blob/' + info.commit + '/' + path.split('/').map(encodeURIComponent).join('/'), path);
    a.target = '_blank'; a.rel = 'noopener noreferrer';
    return a;
  }
  function textOf(node) {
    if (!node.text) {
      var known = business(node);
      var more = known ? node.row[1] + ' ' + known[0] : node.kind === 'requirement' || node.kind === 'table' ? node.row[1] : node.kind === 'code' ? node.project.path(node.file) : '';
      node.text = (node.name + ' ' + more).toLowerCase();
    }
    return node.text;
  }

  /* ---- Across the projects */
  function sharing(key) {
    return new Set(index.table.filter(function (t) { return t[3] === key; }).map(function (t) { return t[0]; })).size;
  }
  function showLibrary(kind, name) {
    var found = index.library.find(function (l) { return l[0] === kind && l[1] === name; });
    if (!found) return missing('收录的项目都没有直接依赖“' + name + '”。');
    trail([['依赖库'], [name]]);
    show([el('header', 'kg-head', el('p', 'kg-kind', dot('library'), '依赖库，' + kind), el('h2', 'kg-name', name)),
      section('直接依赖它的项目', found[2], function (use) {
        var info = index.projects[use[0]];
        return row(dot('project'), link('kg-node', address(info.name), info.name), el('span', 'muted', use[1]), el('span', 'kg-places', fileLink(info, use[2])));
      }, '版本是依赖文件里写的范围，不一定是实际装的。')]);
  }
  function showFramework(name) {
    var found = index.projects.map(function (p, n) {
      return { info: p, count: index.entry.filter(function (e) { return e[0] === n && e[4] === name; }).length };
    }).filter(function (f) { return f.count; }).sort(function (a, b) { return b.count - a.count; });
    if (!found.length) return missing('收录的项目都没有用“' + name + '”声明接口或任务。');
    trail([['框架'], [name]]);
    show([el('header', 'kg-head', el('p', 'kg-kind', dot('framework'), '框架'), el('h2', 'kg-name', name)),
      section('用它声明接口和任务的项目', found, function (f) {
        return row(dot('project'), link('kg-node', address(f.info.name, 'entry'), f.info.name), el('span', 'muted', num(f.count) + ' 个'));
      })]);
  }
  function showConcept(key) {
    var found = index.table.filter(function (t) { return t[3] === key; });
    if (!found.length) return missing('没有叫这个名字的表。');
    trail([['同名的表'], [found[0][2] || found[0][1]]]);
    show([el('header', 'kg-head', el('p', 'kg-kind', dot('table'), '同名的表'), el('h2', 'kg-name', found[0][2] || found[0][1])),
      section('各项目里的', found, function (t) {
        var info = index.projects[t[0]];
        return row(dot('project'), link('', address(info.name), info.name), dot('table'), link('kg-node', address(info.name, 'table', t[1]), t[1]), t[2] ? el('span', 'muted', '模型 ' + t[2]) : null);
      }, '只按名字归到一起，单复数算一样。各项目里的含义和字段可能不同。')]);
  }
  function drawShared() {
    var box = document.getElementById('kg-shared'), figure = el('div', '');
    function gather(items, most) {  // items: [key, label, href, project]
      var seen = Object.create(null);
      items.forEach(function (i) { (seen[i[0]] = seen[i[0]] || { label: i[1], href: i[2], of: new Set() }).of.add(i[3]); });
      var all = Object.keys(seen).map(function (k) { return seen[k]; }).filter(function (x) { return x.of.size > 1; })
        .sort(function (a, b) { return b.of.size - a.of.size || (a.label < b.label ? -1 : 1); });
      return { all: all.length, shown: all.slice(0, most) };
    }
    var views = [
      ['框架', 'framework', function () {
        var seen = Object.create(null);
        index.projects.forEach(function (p, n) { p.frameworks.forEach(function (f) { (seen[f] = seen[f] || []).push(n); }); });
        return { all: 0, shown: Object.keys(seen).map(function (f) { return { label: f, href: address('', 'framework', f), of: new Set(seen[f]) }; }) };
      }, '项目用什么框架声明接口和任务。'],
      ['同名的表', 'table', function () {
        return gather(index.table.map(function (t) { return [t[3], t[2] || t[1], address('', 'concept', t[3]), t[0]]; }), 28);
      }, '至少两个项目里都有的表。只按名字归到一起，含义可能不同。'],
      ['共同的依赖库', 'library', function () {
        var items = [];
        index.library.forEach(function (l) { l[2].forEach(function (u) { items.push([l[0] + l[1], l[1], address('library', l[0], l[1]), u[0]]); }); });
        return gather(items, 28);
      }, '至少两个项目直接依赖的库。']
    ];
    var tabs = el('div', 'kg-tabs');
    function pick(at) {
      Array.from(tabs.children).forEach(function (b, i) { b.classList.toggle('is-on', i === at); b.setAttribute('aria-pressed', i === at); });
      var v = views[at], found = v[2](), links = [], used = new Set();
      found.shown.forEach(function (x) { x.of.forEach(function (p) { used.add(p); }); });
      var left = Array.from(used).sort(function (a, b) { return a - b; });
      found.shown.forEach(function (x, r) { x.of.forEach(function (p) { links.push([left.indexOf(p), r, 1, '']); }); });
      figure.textContent = '';
      add(figure, [el('p', 'muted', v[3] + (found.all > found.shown.length ? '共 ' + found.all + ' 个，画了最常见的 ' + found.shown.length + ' 个。' : '')),
        pairs(left.map(function (p) { return { label: index.projects[p].name, kind: 'project', href: address(index.projects[p].name) }; }),
          found.shown.map(function (x) { return { label: x.label, kind: v[1], href: x.href, title: x.label + '，' + x.of.size + ' 个项目' }; }), links, '项目和' + v[0])]);
    }
    views.forEach(function (v, i) { tabs.appendChild(button('', v[0], function () { pick(i); })); });
    add(box, [el('h2', '', '项目之间的联系'), tabs, figure]);
    pick(1);
  }

  /* ---- Search */
  function rank(label, words) {
    var low = label.toLowerCase(), first = words[0];
    return low === words.join(' ') ? 0 : low.indexOf(first) === 0 ? 1 : new RegExp('[^a-z0-9]' + first.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).test(low) ? 2 : 3;
  }
  function search(question) {
    var words = question.toLowerCase().split(/\s+/).filter(Boolean), mine = ++turn, name = scope.value;
    if (!words.length) return route();
    home.hidden = true;
    trail([['搜索'], [question]]);
    function fits(text) { return words.every(function (w) { return text.toLowerCase().indexOf(w) >= 0; }); }
    function sorted(items) {
      items.forEach(function (i) { i.rank = rank(i.label, words); });
      return items.sort(function (a, b) { return a.rank - b.rank || a.label.length - b.label.length || (a.label < b.label ? -1 : 1); });
    }
    function result(groups, more) {
      var parts = groups.map(function (g) { return section(LABEL[g[0]], sorted(g[1]), g[2]); }).filter(Boolean);
      show(parts.concat(parts.length ? [] : el('p', '', '没有找到“' + question + '”。只比较字面，不懂意思；代码多是英文，可以换英文词试试。'), more || []), true);
    }
    function inProjects(projects) {
      if (mine !== turn) return;
      var groups = ['entry', 'table', 'code', 'requirement', 'file'].map(function (kind) {
        var items = [];
        projects.forEach(function (p) {
          p.nodes.forEach(function (n) { if (n.kind === kind && words.every(function (w) { return textOf(n).indexOf(w) >= 0; })) items.push({ label: n.name, node: n }); });
        });
        return [kind, items, function (i) {
          return row(projects.length > 1 ? el('span', 'kg-from', i.node.project.name) : null, nodeLink(i.node), el('span', 'kg-places', i.node.kind === 'file' ? null : placeLink(i.node.project, i.node.file, i.node.line)));
        }];
      });
      result(groups.concat([libraries()]));
    }
    function libraries() {
      return ['library', index.library.filter(function (l) {
        return fits(l[1]) && (!name || l[2].some(function (u) { return index.projects[u[0]].name === name; }));
      }).map(function (l) { return { label: l[1], library: l }; }), function (i) {
        return row(dot('library'), link('kg-node', address('library', i.library[0], i.library[1]), i.label), el('span', 'kg-way', i.library[0]), el('span', 'muted', i.library[2].length + ' 个项目'));
      }];
    }
    if (name) return open(name).then(function (p) { inProjects([p]); }, failed);
    if (index.projects.every(function (p) { return loaded[p.name] && loaded[p.name].ready; })) return everything();
    function row1(kind, label, t, key) {
      var p = index.projects[t[0]].name;
      return row(el('span', 'kg-from', p), dot(kind), link('kg-node', address(p, kind, key), short(label, 90)));
    }
    function everything() {
      Promise.all(index.projects.map(function (p) { var l = open(p.name); return l.then(function (x) { l.ready = true; return x; }); })).then(inProjects, failed);
    }
    result([
      ['entry', index.entry.map(function (e) { return { label: entryName(e[1], e[2], e[3]), t: e }; }).filter(function (i) { return fits(i.label); }), function (i) { return row1('entry', i.label, i.t, i.t[5]); }],
      ['table', index.table.filter(function (t) { return fits(t.slice(1).join(' ')); }).map(function (t) { return { label: t[1], t: t }; }), function (i) { var item = row1('table', i.label, i.t, i.t[1]); if (i.t[4]) add(item, el('span', 'muted', i.t[4])); return item; }],
      libraries()
    ], el('p', 'kg-all', button('btn btn-secondary', '在函数、PR 和文件里也查', function (event) {
      event.target.disabled = true; event.target.textContent = '正在读取全部项目…';
      everything();
    }), el('span', 'muted', '要读取全部 ' + index.projects.length + ' 个项目的图谱，选一个项目会快很多。')));
  }

  /* ---- Moving around */
  function trail(parts) {
    crumbs.textContent = '';
    add(crumbs, link('', '#/', '全部项目'));
    parts.forEach(function (p) { add(crumbs, [' / ', p[1] ? link('', p[1], p[0]) : el('span', '', p[0])]); });
  }
  function show(parts, stay) {
    view.textContent = '';
    add(view, parts);
    if (!stay && view.getBoundingClientRect().top < 0) window.scrollTo(0, 0);
  }
  function missing(text) { trail([]); show([el('p', '', text), link('btn btn-secondary', '#/', '回到全部项目')]); }
  function failed(error) { show([el('p', 'kg-warn', '没有读到图谱数据（' + error.message + '）。请检查网络后刷新。')]); }
  function route() {
    var mine = ++turn, at = location.hash.indexOf('?');
    var parts, filter;
    try {
      parts = location.hash.slice(0, at < 0 ? undefined : at).split('/').slice(1).filter(Boolean).map(decodeURIComponent);
      filter = at < 0 ? '' : decodeURIComponent(location.hash.slice(at + 1));
    } catch (e) { parts = []; }
    home.hidden = parts.length > 0;
    crumbs.textContent = '';
    view.textContent = '';
    if (!parts.length) { scope.value = ''; return; }
    if (parts[0] === 'library' && parts.length === 3) return showLibrary(parts[1], parts[2]);
    if (parts[0] === 'concept') return showConcept(parts[1]);
    if (parts[0] === 'framework') return showFramework(parts[1]);
    if (!index.projects.some(function (p) { return p.name === parts[0]; })) return missing('没有收录这个项目。');
    scope.value = parts[0];
    show([el('p', 'muted', '正在读取 ' + parts[0] + ' 的图谱…')]);
    open(parts[0]).then(function (project) {
      if (mine !== turn) return;
      if (parts[1] === 'map') {
        var centre = parts[2] === 'group' ? { group: parts[3], members: project.nodes.filter(function (n) { return n.kind === 'entry' && groupOf(n) === parts[3]; }) }
          : project.byKey[parts[2] + '/' + parts[3]];
        if (!centre || (centre.group ? !centre.members.length : !inMap(centre))) return missing('三维图里没有“' + (parts[3] || '') + '”。项目更新后，名字可能变了。');
        showProject(project, '', '', centre);
      } else if (parts.length > 2) showNode(project, parts[1], parts[2]);
      else showProject(project, LABEL[parts[1]] ? parts[1] : '', filter);
    }, failed);
  }

  get('index.json').then(function (data) {
    index = data;
    index.projects.forEach(function (p) { var o = el('option', '', p.name); o.value = p.name; scope.appendChild(o); });
    drawShared();
    window.addEventListener('hashchange', function () { input.value = ''; route(); });
    var timer;
    input.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(function () { search(input.value); }, 200); });
    document.getElementById('kg-form').addEventListener('submit', function (e) { e.preventDefault(); clearTimeout(timer); search(input.value); });
    scope.addEventListener('change', function () {
      if (input.value.trim()) search(input.value);
      else location.hash = scope.value ? address(scope.value) : '#/';
    });
    route();
  }).catch(failed);
})();
