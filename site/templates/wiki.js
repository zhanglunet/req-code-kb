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

  /* 6. Portal search, stack/source filter pills, and progressive R2 manifest hydration */
  var portalGrid = document.getElementById('wiki-portal-grid');
  var portalSearch = document.getElementById('wiki-portal-search');
  var portalCards = Array.prototype.slice.call(document.querySelectorAll('[data-wiki-card]'));
  var filterBtns = Array.prototype.slice.call(document.querySelectorAll('[data-wiki-filter]'));
  if ((portalGrid || portalCards.length) && (portalSearch || filterBtns.length)) {
    var portalCount = document.getElementById('wiki-portal-count');
    var portalEmpty = document.getElementById('wiki-portal-empty');
    var activeFilter = 'all';
    var SOURCE_LABELS = { curated: '精编样板', llm: 'AI 编写', draft: '图谱自动生成' };
    var PORTAL_CHIPS = [
      ['section-overview', '项目总览'],
      ['section-architecture', '架构与模块地图'],
      ['section-models', '业务对象与数据模型'],
      ['section-chains', '入口与关键调用链']
    ];

    var mkEl = function (tag, cls, text) {
      var node = document.createElement(tag);
      if (cls) node.className = cls;
      if (text !== undefined && text !== null) node.textContent = String(text);
      return node;
    };

    var buildPortalCard = function (item) {
      var srcKind = item.source || 'draft';
      var srcLabel = SOURCE_LABELS[srcKind] || SOURCE_LABELS.draft;
      var srcCls = srcKind === 'draft' ? 'wiki-badge is-source is-draft' : 'wiki-badge is-source';
      var langs = (item.languages || []).join(' ');
      var frameworks = (item.frameworks || []).join(' ');
      var hay = [item.project, item.repo_slug, item.tagline, frameworks, langs, srcLabel].join(' ');
      var counts = item.counts || {};
      var verif = item.verified || { passed: 0, total: 0 };
      var encName = encodeURIComponent(item.project);

      var card = mkEl('article', 'wiki-portal-card');
      card.setAttribute('data-project', item.project);
      card.setAttribute('data-wiki-card', hay);
      card.setAttribute('data-langs', langs);
      card.setAttribute('data-source', srcKind);

      var top = mkEl('div', 'wiki-portal-top');
      var titleBox = mkEl('div');
      titleBox.appendChild(mkEl('p', 'wiki-repo-slug', item.repo_slug || item.project));
      var h3 = mkEl('h3');
      var titleLink = mkEl('a', '', item.project);
      titleLink.href = encName + '/index.html';
      h3.appendChild(titleLink);
      titleBox.appendChild(h3);
      var badges = mkEl('div', 'wiki-portal-badges');
      badges.appendChild(mkEl('span', srcCls, srcLabel));
      badges.appendChild(mkEl('span', 'wiki-verified-pill', '✓ ' + verif.passed + '/' + verif.total + ' 已核验'));
      top.appendChild(titleBox);
      top.appendChild(badges);
      card.appendChild(top);

      card.appendChild(mkEl('p', 'wiki-prose', item.tagline || ''));

      var stats = mkEl('div', 'wiki-portal-stats');
      var pairs = [
        [counts.entry || 0, ' 入口'],
        [counts.table || 0, ' 数据表'],
        [counts.requirement || 0, ' PR'],
        [Number(counts.relations || 0).toLocaleString('en-US'), ' 关系'],
        [String(item.commit || '').slice(0, 7), ' 提交']
      ];
      pairs.forEach(function (pair) {
        var sp = mkEl('span');
        sp.appendChild(mkEl('b', '', pair[0]));
        sp.appendChild(document.createTextNode(pair[1]));
        stats.appendChild(sp);
      });
      card.appendChild(stats);

      var chipWrap = mkEl('div', 'wiki-chip-wrap');
      PORTAL_CHIPS.forEach(function (pair) {
        var a = mkEl('a', 'chip', pair[1]);
        a.href = encName + '/index.html#' + pair[0];
        chipWrap.appendChild(a);
      });
      card.appendChild(chipWrap);

      var actions = mkEl('div', 'wiki-portal-actions');
      var btnRead = mkEl('a', 'btn btn-primary', '阅读代码百科 →');
      btnRead.href = encName + '/index.html';
      var btnLlms = mkEl('a', 'btn btn-secondary', 'llms.txt');
      btnLlms.href = encName + '/llms.txt';
      var btnGraph = mkEl('a', 'btn btn-secondary', '全量图谱');
      btnGraph.href = '../graph/index.html#/' + encName;
      actions.appendChild(btnRead);
      actions.appendChild(btnLlms);
      actions.appendChild(btnGraph);
      card.appendChild(actions);
      return card;
    };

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
              : langs.split(' ').indexOf(activeFilter) !== -1);  // "java" is also in "javascript"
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

    var hydrateFromManifest = function () {
      if (!portalGrid || typeof window.fetch !== 'function') return;
      if (window.location && window.location.protocol === 'file:') return;
      var byProject = Object.create(null);
      portalCards.forEach(function (card) {
        var name = card.getAttribute('data-project');
        if (name) byProject[name] = card;
      });
      fetch('./manifest.json')
        .then(function (resp) { return resp.ok ? resp.json() : null; })
        .then(function (manifest) {
          if (!manifest || !Array.isArray(manifest.projects)) return;
          var changed = false;
          manifest.projects.forEach(function (item) {
            if (!item || !item.project) return;
            var existing = byProject[item.project];
            var srcKind = item.source || 'draft';
            var srcLabel = SOURCE_LABELS[srcKind] || SOURCE_LABELS.draft;
            var srcCls = srcKind === 'draft' ? 'wiki-badge is-source is-draft' : 'wiki-badge is-source';
            if (existing) {
              if (existing.getAttribute('data-source') !== srcKind) {
                var langs = (item.languages || []).join(' ');
                var frameworks = (item.frameworks || []).join(' ');
                var hay = [item.project, item.repo_slug, item.tagline, frameworks, langs, srcLabel].join(' ');
                existing.setAttribute('data-source', srcKind);
                existing.setAttribute('data-langs', langs);
                existing.setAttribute('data-wiki-card', hay);
                var badge = existing.querySelector('.wiki-badge.is-source');
                if (badge) {
                  badge.className = srcCls;
                  badge.textContent = srcLabel;
                }
                changed = true;
              }
            } else {
              var created = buildPortalCard(item);
              portalGrid.appendChild(created);
              portalCards.push(created);
              byProject[item.project] = created;
              changed = true;
            }
          });
          if (changed) applyPortal();
        })
        .catch(function () { /* offline / static fallback */ });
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
    hydrateFromManifest();
  }
})();
