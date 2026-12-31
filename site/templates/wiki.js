/* Progressive enhancements for /wiki/ pages (zero external dependencies). */
(function () {
  'use strict';

  /* 1. Responsive drawer state for mobile sidebar */
  var drawer = document.querySelector('.wiki-nav-drawer');
  if (drawer) {
    var mq = window.matchMedia('(max-width: 820px)');
    var syncDrawer = function () { drawer.open = !mq.matches; };
    syncDrawer();
    if (mq.addEventListener) mq.addEventListener('change', syncDrawer);
  }

  /* 2. Mount interactive 3D/2D LayerMap inside wiki architecture section */
  var mapBox = document.getElementById('wiki-layer-map');
  var mapDataEl = document.getElementById('wiki-map-data');
  var mapAbout = document.getElementById('wiki-map-about');
  if (mapBox && mapDataEl && typeof window.LayerMap === 'function') {
    var payload = null;
    try {
      payload = JSON.parse(mapDataEl.textContent);
    } catch (e) {
      payload = null;
    }
    if (payload && payload.layers && payload.nodes) {
      var mapNodes = payload.nodes.map(function (n) {
        return {
          layer: n.layer,
          label: n.label,
          title: n.title,
          kind: n.kind,
          desc: n.desc,
          meta: n.meta,
          href: n.href
        };
      });
      var mapLinks = (payload.links || []).map(function (lk) {
        return {
          a: mapNodes[lk.a],
          b: mapNodes[lk.b],
          maybe: !!lk.maybe
        };
      }).filter(function (lk) { return lk.a && lk.b; });

      function showAbout(node) {
        if (!mapAbout) return;
        mapAbout.textContent = '';
        var h = document.createElement('h3');
        h.textContent = (node.kind ? node.kind + ' · ' : '') + (node.title || node.label);
        var p = document.createElement('p');
        p.textContent = node.desc || '';
        mapAbout.appendChild(h);
        if (node.desc) mapAbout.appendChild(p);
        if (node.meta) {
          var m = document.createElement('p');
          m.className = 'muted';
          m.textContent = node.meta;
          mapAbout.appendChild(m);
        }
        if (node.href) {
          var a = document.createElement('a');
          a.href = node.href;
          a.textContent = node.href.indexOf('http') === 0 ? '在 GitHub 查看 ↗' : '查看详情 / 图谱 →';
          if (node.href.indexOf('http') === 0) {
            a.target = '_blank';
            a.rel = 'noopener noreferrer';
          }
          mapAbout.appendChild(a);
        }
      }

      var map = window.LayerMap(mapBox, function (node) {
        mapNodes.forEach(function (n) {
          n.lit = n === node;
          n.centre = n === node;
        });
        mapLinks.forEach(function (lk) {
          lk.lit = lk.a === node || lk.b === node;
          if (lk.lit) { lk.a.lit = true; lk.b.lit = true; }
        });
        mapNodes.forEach(function (n) {
          if (n.el) {
            n.el.classList.toggle('on', !!n.lit);
            n.el.setAttribute('aria-pressed', n.centre ? 'true' : 'false');
          }
        });
        mapLinks.forEach(function (lk) {
          if (lk.el) lk.el.classList.toggle('on', !!lk.lit);
        });
        mapBox.classList.add('omap-chosen');
        showAbout(node);
      });

      map.show(payload.layers, mapNodes, mapLinks);
      var resizeTimer;
      window.addEventListener('resize', function () {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(function () { map.size(); }, 120);
      });
    }
  }

  /* 3. Data-table live filter */
  var tblInput = document.getElementById('wiki-table-filter');
  var tblCount = document.getElementById('wiki-table-count');
  if (tblInput) {
    var rows = Array.prototype.slice.call(document.querySelectorAll('tr[data-filter-row]'));
    var totalRows = rows.length;
    var applyTbl = function () {
      var q = tblInput.value.trim().toLowerCase();
      var shown = 0;
      rows.forEach(function (tr) {
        var match = !q || (tr.getAttribute('data-filter-row') || '').indexOf(q) !== -1;
        tr.hidden = !match;
        if (match) shown++;
      });
      if (tblCount) {
        tblCount.textContent = q ? ('匹配 ' + shown + ' / ' + totalRows + ' 张表') : ('共 ' + totalRows + ' 张表');
      }
    };
    tblInput.addEventListener('input', applyTbl);
  }

  /* 4. Entry-group live filter */
  var entryInput = document.getElementById('wiki-entry-filter');
  var entryCount = document.getElementById('wiki-entry-count');
  if (entryInput) {
    var groups = Array.prototype.slice.call(document.querySelectorAll('details[data-entry-group]'));
    var items = Array.prototype.slice.call(document.querySelectorAll('li[data-entry-item]'));
    var totalEntries = items.length;
    var applyEntry = function () {
      var q = entryInput.value.trim().toLowerCase();
      var shown = 0;
      groups.forEach(function (det) {
        var lis = Array.prototype.slice.call(det.querySelectorAll('li[data-entry-item]'));
        var groupHits = 0;
        lis.forEach(function (li) {
          var match = !q || (li.getAttribute('data-entry-item') || '').indexOf(q) !== -1;
          li.hidden = !match;
          if (match) { groupHits++; shown++; }
        });
        det.hidden = groupHits === 0;
        if (q && groupHits > 0) det.open = true;
      });
      if (entryCount) {
        entryCount.textContent = q ? ('匹配 ' + shown + ' / ' + totalEntries + ' 个入口') : ('共 ' + totalEntries + ' 个入口');
      }
    };
    entryInput.addEventListener('input', applyEntry);
  }

  /* 5. Sidebar chapter scroll-spy */
  var chLinks = Array.prototype.slice.call(document.querySelectorAll('.wiki-chapters a[href^="#"]'));
  if (chLinks.length && 'IntersectionObserver' in window) {
    var mapById = {};
    var targets = [];
    chLinks.forEach(function (a) {
      var id = decodeURIComponent(a.getAttribute('href').slice(1));
      var sec = document.getElementById(id);
      if (sec) {
        mapById[id] = a;
        targets.push(sec);
      }
    });
    if (targets.length) {
      var setActive = function (id) {
        chLinks.forEach(function (a) { a.classList.remove('is-active'); });
        if (mapById[id]) mapById[id].classList.add('is-active');
      };
      setActive(targets[0].id);
      var observer = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) setActive(entry.target.id);
        });
      }, { rootMargin: '-84px 0px -65% 0px', threshold: 0 });
      targets.forEach(function (t) { observer.observe(t); });
    }
  }

  /* 6. Portal search and stack/source filter pills */
  var portalSearch = document.getElementById('wiki-portal-search');
  var portalCards = Array.prototype.slice.call(document.querySelectorAll('[data-wiki-card]'));
  var filterBtns = Array.prototype.slice.call(document.querySelectorAll('[data-wiki-filter]'));
  if (portalCards.length && (portalSearch || filterBtns.length)) {
    var portalCount = document.getElementById('wiki-portal-count');
    var portalEmpty = document.getElementById('wiki-portal-empty');
    var activeFilter = 'all';

    var applyPortal = function () {
      var q = portalSearch ? portalSearch.value.trim().toLowerCase() : '';
      var shown = 0;
      portalCards.forEach(function (card) {
        var hay = (card.getAttribute('data-wiki-card') || '').toLowerCase();
        var langs = (card.getAttribute('data-langs') || '').toLowerCase();
        var source = (card.getAttribute('data-source') || '').toLowerCase();
        var matchText = !q || hay.indexOf(q) !== -1;
        var matchFilter = activeFilter === 'all'
          || (activeFilter === 'curated' || activeFilter === 'draft' || activeFilter === 'llm'
              ? source === activeFilter
              : langs.indexOf(activeFilter) !== -1);
        var visible = matchText && matchFilter;
        card.hidden = !visible;
        if (visible) shown++;
      });
      if (portalCount) {
        portalCount.textContent = (q || activeFilter !== 'all')
          ? ('匹配 ' + shown + ' / ' + portalCards.length + ' 个项目')
          : ('共 ' + portalCards.length + ' 个项目');
      }
      if (portalEmpty) portalEmpty.hidden = shown > 0;
    };

    if (portalSearch) portalSearch.addEventListener('input', applyPortal);
    filterBtns.forEach(function (btn) {
      btn.addEventListener('click', function () {
        activeFilter = (btn.getAttribute('data-wiki-filter') || 'all').toLowerCase();
        filterBtns.forEach(function (b) {
          var on = b === btn;
          b.classList.toggle('is-active', on);
          b.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
        applyPortal();
      });
    });
    applyPortal();
  }
})();
