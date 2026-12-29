/* The online demo: looks questions up in the stored answers of reqkb and
   makes the names in an answer clickable. Answers are only ever written as
   text, never as HTML. */
(function () {
  'use strict';
  var data = JSON.parse(document.getElementById('demo-data').textContent);
  var thread = document.getElementById('demo-thread');
  var input = document.getElementById('demo-input');
  var GROUPS = [['requirement', '需求'], ['entry', '接口'], ['table', '数据表'], ['code', '函数'],
    ['file', '文件'], ['command', '命令']];
  // What each kind is asked first, and what the answer says.
  var FIRST = { requirement: 'impact', file: 'impact', code: 'impact', entry: 'chain', table: 'chain', command: 'chain' };
  var LABEL = { impact: '会波及哪里', chain: '调用链' };
  var ABOUT = {
    'impact requirement': '这条需求改过的代码，以及再改会波及哪里。',
    'impact file': '这个文件为哪些需求改过，现在被谁用到。',
    'impact code': '这个函数为哪些需求改过，现在被谁用到，会影响哪些接口。',
    'impact table': '读写这张表的接口，以及和它有关的需求。',
    'chain entry': '从接口往下，逐层经过的函数和读写的表。',
    'chain command': '从命令往下，逐层经过的函数和读写的表。',
    'chain table': '从表往上，哪些接口会读它、写它。',
    'chain code': '从函数往上，哪些接口会走到它。'
  };

  // Without a prototype, so that a word like "constructor" is not found.
  var byKind = {}, tables = Object.create(null), code = Object.create(null), exact = Object.create(null);
  data.items.forEach(function (item) {
    (byKind[item.kind] = byKind[item.kind] || []).push(item);
    if (item.kind === 'table') tables[item.name] = item;
    if (item.kind === 'code') {
      code[item.name] = item;
      code[item.name.indexOf(':') < 0 ? item.title + ':' + item.name : item.name] = item;
    } else if (item.kind !== 'table') exact[item.name] = item;
  });

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function quoted(what) { return /[\s<>:#]/.test(what) ? '"' + what + '"' : what; }
  function command(item, how) { return 'reqkb ' + how + ' ' + quoted(item[how].what); }
  function askButton(cls, text, item, how) {
    var button = el('button', cls, text);
    button.type = 'button';
    button.title = command(item, how);
    button.addEventListener('click', function () { show(item, how); });
    return button;
  }

  /* ---- Names in an answer */
  var NAME = /(?:GET|POST|PUT|PATCH|DELETE|ANY) \/[^\s（]*|CHAPTER \d+|#\d+|manage\.py \w+|[\w\/-]+\.py|[A-Za-z_]\w*(?:\.\w+)*/g;
  function named(line, word, at) {
    if (/^\s*SQL /.test(line)) return null;
    if (exact[word]) return exact[word];
    var before = line.slice(0, at), after = line.slice(at + word.length);
    var place = /^\s+([\w\/-]+\.py):\d+/.exec(after);
    if (place && code[place[1] + ':' + word]) return code[place[1] + ':' + word];
    if (tables[word] && (/(?:^|[^用])表 $/.test(before) || /^（(?:读|写|提到|改过模型)/.test(after))) return tables[word];
    if (word.indexOf('.') > 0) return code[word] || null;
    // A bare name is a function only where the output lists functions.
    return /（经过 [^）]*$/.test(before) && code[word] ? code[word] : null;
  }
  function fill(pre, text, self) {
    text.split('\n').forEach(function (line, i) {
      if (i) pre.appendChild(document.createTextNode('\n'));
      var row = el('span', /^\S.*：/.test(line) ? 'd-head' : /^(?:只列|接口、任务|看的是)/.test(line) ? 'd-note' : '');
      var last = 0, match;
      NAME.lastIndex = 0;
      while ((match = NAME.exec(line))) {
        var item = named(line, match[0], match.index);
        if (!item || item === self) continue;
        words(row, line.slice(last, match.index));
        row.appendChild(askButton('d-link', match[0], item, FIRST[item.kind]));
        last = match.index + match[0].length;
      }
      words(row, line.slice(last));
      pre.appendChild(row);
    });
  }
  function words(row, text) {
    text.split(/(写表|读表|\[读、写\]|\[写\]|\[读\])/).forEach(function (part) {
      if (!part) return;
      if (/^(?:写表|\[读、写\]|\[写\])$/.test(part)) row.appendChild(el('span', 'd-write', part));
      else if (/^(?:读表|\[读\])$/.test(part)) row.appendChild(el('span', 'd-read', part));
      else row.appendChild(document.createTextNode(part));
    });
  }

  /* ---- The conversation */
  function turn(question) {
    var box = el('div', 'd-turn');
    box.appendChild(el('p', 'd-ask', question));
    thread.appendChild(box);
    return box;
  }
  function reveal(box) {
    var top = thread.scrollHeight > thread.clientHeight + 1 && getComputedStyle(thread).overflowY !== 'visible';
    if (top) thread.scrollTop = box.offsetTop - thread.offsetTop - 8;
    else if (thread.children.length > 1) box.scrollIntoView({ block: 'start' });
  }
  function show(item, how) {
    var box = turn(command(item, how));
    var card = el('div', 'd-card'), head = el('div', 'd-card-head');
    head.appendChild(el('p', '', ABOUT[how + ' ' + item.kind]));
    var other = how === 'impact' ? 'chain' : 'impact';
    if (item[other]) head.appendChild(askButton('d-chip', '换成看：' + LABEL[other], item, other));
    card.appendChild(head);
    var pre = el('pre');
    fill(pre, item[how].text, item);
    card.appendChild(pre);
    box.appendChild(card);
    if (pre.querySelector('.d-link')) box.appendChild(el('p', 'muted', '带下划线的名字可以点，接着往下查。'));
    reveal(box);
  }
  function showOverview() {
    var box = turn('reqkb chain');
    var card = el('div', 'd-card'), pre = el('pre');
    fill(pre, data.overview, null);
    card.appendChild(pre);
    box.appendChild(card);
    reveal(box);
  }

  /* ---- Free questions */
  // "/user/<username>" also answers "/user/alice". "<dynamic>" is a part that
  // the source does not tell, such as a prefix from the settings, or nothing.
  function pattern(url) {
    return new RegExp('^' + url.split(/(<[^>]*>)/).map(function (part) {
      return part === '<dynamic>' ? '.*' : /^<.*>$/.test(part) ? '[^/]+' : part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }).join('') + '$', 'i');
  }
  function literal(item) { return item.name.replace(/^\S+ /, '').replace(/<[^>]*>/g, '').length; }
  function find(what) {
    var low = what.toLowerCase();
    var same = data.items.filter(function (item) {
      return [item.name, item.impact && item.impact.what, item.chain && item.chain.what].some(function (name) {
        return name && name.toLowerCase() === low;
      }) || (item.kind === 'code' && (item.title + ':' + item.name).toLowerCase() === low);
    });
    if (same.length) return same;
    var route = /^(?:([a-z]+)\s+)?(\/\S*)$/i.exec(what);
    if (route) {
      var fits = (byKind.entry || []).filter(function (item) {
        var parts = item.name.split(' ');
        return (!route[1] || parts[0] === 'ANY' || route[1].toUpperCase() === parts[0]) && pattern(parts[1]).test(route[2]);
      });
      // The path that says the most wins, as in reqkb.
      var most = Math.max.apply(null, fits.map(literal));
      if (fits.length && (most > 1 || route[2] === '/')) return fits.filter(function (item) { return literal(item) === most; });
    }
    return data.items.filter(function (item) {
      return (item.name + ' ' + (item.kind === 'requirement' ? item.title : '')).toLowerCase().indexOf(low) >= 0;
    });
  }
  function ask(question) {
    var parts = /^(?:reqkb\s+)?(?:(impact|chain)(?:\s+|$))?(.*)$/i.exec(question.trim());
    var how = parts[1] && parts[1].toLowerCase(), what = parts[2].trim().replace(/^(["'])(.*)\1$/, '$2').trim();
    if (!what) {
      if (how === 'chain') showOverview();
      return;
    }
    var found = find(what);
    if (how && found.some(function (item) { return item[how]; })) found = found.filter(function (item) { return item[how]; });
    if (found.length === 1) return show(found[0], how && found[0][how] ? how : FIRST[found[0].kind]);
    var box = turn(question.trim());
    var card = el('div', 'd-card');
    card.appendChild(el('p', '', found.length
      ? '有 ' + found.length + ' 个符合，选一个：'
      : '这个演示里没有“' + what + '”。只能查 ' + thread.getAttribute('data-name') + ' 里的内容，可以从左边选，或输入接口、表名、函数名的一部分。'));
    var list = el('div', 'd-chips');
    found.slice(0, 24).forEach(function (item) {
      var use = how && item[how] ? how : FIRST[item.kind];
      list.appendChild(askButton('d-chip', item.name, item, use));
    });
    card.appendChild(list);
    if (found.length > 24) card.appendChild(el('p', 'muted', '只列了前 24 个，多输入几个字可以缩小范围。'));
    box.appendChild(card);
    reveal(box);
  }

  /* ---- The side */
  var groups = document.getElementById('demo-groups');
  GROUPS.forEach(function (group) {
    var items = byKind[group[0]] || [];
    var fold = el('details'), list = el('div', 'd-list');
    fold.appendChild(el('summary', '', group[1] + ' ' + items.length));
    items.forEach(function (item) {
      var text = item.name + (group[0] === 'requirement' ? '  ' + item.title : '');
      list.appendChild(askButton('d-item', text, item, FIRST[item.kind]));
    });
    fold.appendChild(list);
    groups.appendChild(fold);
  });
  document.querySelectorAll('[data-ask]').forEach(function (button) {
    button.addEventListener('click', function () { ask(button.getAttribute('data-ask')); });
  });
  document.getElementById('demo-form').addEventListener('submit', function (event) {
    event.preventDefault();
    if (!input.value.trim()) return;
    ask(input.value);
    input.value = '';
  });
  ask(document.querySelector('[data-ask]').getAttribute('data-ask'));
})();
