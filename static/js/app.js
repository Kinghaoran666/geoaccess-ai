/* ============================================================
   GeoAccess AI · 前端主逻辑
   模块顺序：工具函数 → 状态 → 地图初始化 → 检索 → 分析 →
             图表 → AI 问答/报告 → 服务发布 → 事件绑定
   约定：所有请求走统一的 api() 封装，失败时给出可读提示，不白屏。
   ============================================================ */
(function () {
  'use strict';

  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  var EPOCHS = [2000, 2010, 2015, 2020, 2025];

  var state = {
    keyword: '',
    category: 'all',
    district: 'all',
    level: 'all',
    year: 2025,
    radius: null,
    page: 1,
    pageSize: 20,
    layers: { district: true, facilities: true, buffer: true, gaps: false, hotspot: false },
    basemap: 'vector',
    meta: null,
    analysis: null,
    lastFacilities: null
  };

  var map = null;
  var layerDistrict = null;
  var groupPoints = null;
  var groupBuffer = null;
  var groupGap = null;
  var groupHot = null;
  var charts = {};
  var catColors = {};
  var districtRatios = {};
  var isBusy = false;

  /* ------------------------------ 工具函数 ------------------------------ */
  function escapeHtml(text) {
    return String(text == null ? '' : text)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function pct(v, digits) {
    if (v == null || isNaN(v)) return '—';
    return (v * 100).toFixed(digits == null ? 1 : digits) + '%';
  }

  function num(v, digits) {
    if (v == null || isNaN(v)) return '—';
    return Number(v).toFixed(digits == null ? 0 : digits);
  }

  var toastTimer = null;
  function toast(message, type) {
    var el = $('#toast');
    el.textContent = message;
    el.className = 'toast show' + (type === 'err' ? ' err' : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.className = 'toast'; }, 3200);
  }

  /**
   * 统一请求封装：15 秒超时 + 解析后端统一错误体
   */
  function api(path, options, timeoutMs) {
    options = options || {};
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, timeoutMs || 15000);
    return fetch(path, Object.assign({}, options, { signal: controller.signal }))
      .then(function (resp) {
        return resp.json().catch(function () { return null; }).then(function (data) {
          if (!resp.ok) {
            var msg = (data && data.error && data.error.message) || ('请求失败（HTTP ' + resp.status + '）');
            throw new Error(msg);
          }
          return data;
        });
      })
      .catch(function (err) {
        if (err.name === 'AbortError') throw new Error('请求超时，请检查服务是否仍在运行');
        throw err;
      })
      .then(function (data) { clearTimeout(timer); return data; }, function (err) { clearTimeout(timer); throw err; });
  }

  function setLoading(on) {
    isBusy = on;
    var el = $('#mapLoading');
    if (on) el.classList.remove('hidden'); else el.classList.add('hidden');
  }

  /* ------------------------------ 初始化 ------------------------------ */
  function boot() {
    api('/api/meta').then(function (meta) {
      state.meta = meta;
      state.year = meta.epochs[meta.epochs.length - 1];
      meta.categories_meta.forEach(function (c) { catColors[c.name] = c.color; });

      $('#pillFacility').textContent = meta.facility_total;
      $('#pillDistrict').textContent = meta.districts.length;
      $('#pillService').textContent = '服务在线';
      $('#dotService').className = 'dot ok';
      renderLlmStatus(meta.llm);

      buildCategoryChips();
      buildDistrictSelect();
      buildLayerList();
      buildLegend();
      buildYearTicks();
      initMap();
      bindEvents();

      return Promise.all([loadDistricts(), refreshAll()]).then(function () {
        loadServices(); // 服务发布信息在后台静默加载
        loadChatSuggestions(['哪个区覆盖最差？', '还有哪些覆盖盲区？', '医疗设施正在往哪里集聚？']);
      });
    }).catch(function (err) {
      $('#pillService').textContent = '服务未连接';
      $('#dotService').className = 'dot bad';
      document.getElementById('map').innerHTML =
        '<div style="padding:40px;color:#b3403a;font-size:13px;line-height:1.9">' +
        '<b>无法加载系统数据</b><br>' + escapeHtml(err.message) +
        '<br><br>请确认已在项目目录执行 <b>python serve.py</b>，然后刷新页面。</div>';
      toast(err.message, 'err');
    });
  }

  /* ------------------------------ 左栏控件 ------------------------------ */
  function buildCategoryChips() {
    var wrap = $('#chipsCategory');
    var html = '<button class="chip active" data-cat="all">全部类别</button>';
    state.meta.categories_meta.forEach(function (c) {
      html += '<button class="chip" data-cat="' + escapeHtml(c.name) + '">' +
        '<i class="cdot" style="background:' + c.color + '"></i>' + escapeHtml(c.name) + '</button>';
    });
    wrap.innerHTML = html;
    $$('.chip', wrap).forEach(function (chip) {
      chip.addEventListener('click', function () {
        $$('.chip', wrap).forEach(function (c) { c.classList.remove('active'); });
        chip.classList.add('active');
        state.category = chip.getAttribute('data-cat');
        state.radius = null;
        state.page = 1;
        var rng = $('#rngRadius');
        var lbl = $('#lblRadius');
        if (state.category === 'all') {
          rng.disabled = true;
          lbl.textContent = '按设施类型默认';
        } else {
          rng.disabled = false;
          var def = state.meta.default_radius[state.category] || 1000;
          rng.value = def;
          lbl.textContent = '按设施类型默认';
        }
        refreshAll();
      });
    });
    $('#rngRadius').disabled = true;
  }

  function buildDistrictSelect() {
    var sel = $('#selDistrict');
    var html = '<option value="all">全部区县</option>';
    state.meta.districts.forEach(function (name) {
      html += '<option value="' + escapeHtml(name) + '">' + escapeHtml(name) + '</option>';
    });
    sel.innerHTML = html;
  }

  function buildLayerList() {
    var rows = [
      { key: 'district', name: '行政区划', color: '#14507d' },
      { key: 'facilities', name: '设施点位', color: '#2f8bd6' },
      { key: 'buffer', name: '服务半径缓冲区', color: '#8fc3e8' },
      { key: 'gaps', name: '覆盖盲区', color: '#d9534f' },
      { key: 'hotspot', name: '热点格网', color: '#c0392b' }
    ];
    $('#layerList').innerHTML = rows.map(function (r) {
      return '<div class="layer-row">' +
        '<span class="layer-name"><i style="background:' + r.color + '"></i>' + r.name + '</span>' +
        '<label class="switch"><input type="checkbox" data-layer="' + r.key + '"' +
        (state.layers[r.key] ? ' checked' : '') + '><span></span></label></div>';
    }).join('');
    $$('input[data-layer]').forEach(function (input) {
      input.addEventListener('change', function () {
        state.layers[input.getAttribute('data-layer')] = input.checked;
        syncLayers();
      });
    });
  }

  function buildLegend() {
    var html = state.meta.categories_meta.map(function (c) {
      return '<span><i style="background:' + c.color + '"></i>' + escapeHtml(c.name) + '</span>';
    }).join('');
    $('#legendCats').innerHTML = html;
  }

  function buildYearTicks() {
    $('#tlTicks').innerHTML = state.meta.epochs.map(function (y) { return '<span>' + y + '</span>'; }).join('');
    var rng = $('#rngYear');
    rng.max = state.meta.epochs.length - 1;
    rng.value = state.meta.epochs.length - 1;
    $('#lblYear').textContent = state.year + ' 年';
  }

  /* ------------------------------ 地图 ------------------------------ */
  var groupLabels = null;

  function initMap() {
    map = L.map('map', {
      // 配置里的 center 是 [经度, 纬度]，Leaflet 需要 [纬度, 经度]，此处做一次换算
      center: [state.meta.center[1], state.meta.center[0]],
      zoom: state.meta.zoom,
      zoomControl: false,
      preferCanvas: true
    });

    L.control.zoom({ position: 'bottomright' }).addTo(map);
    L.control.attribution({ position: 'bottomleft', prefix: false })
      .addAttribution('底图：高德地图 / Esri World Imagery · 边界：DataV.GeoAtlas')
      .addTo(map);

    ['hotspot', 'gap', 'districts', 'labels', 'buffer', 'points'].forEach(function (name, i) {
      var pane = map.createPane(name);
      pane.style.zIndex = 390 + i * 12;
    });
    map.getPane('districts').style.pointerEvents = 'auto';

    groupPoints = L.layerGroup().addTo(map);
    groupBuffer = L.layerGroup().addTo(map);
    groupGap = L.layerGroup();
    groupHot = L.layerGroup();
    groupLabels = L.layerGroup().addTo(map);

    setBasemap(state.basemap);
  }

  var baseLayers = {};
  function setBasemap(kind) {
    if (!map) return;
    Object.keys(baseLayers).forEach(function (k) {
      if (baseLayers[k] && map.hasLayer(baseLayers[k])) map.removeLayer(baseLayers[k]);
    });
    if (!baseLayers.vector) {
      baseLayers.vector = L.tileLayer('https://webrd0{s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}', {
        subdomains: ['1', '2', '3', '4'], maxZoom: 18, attribution: ''
      });
      baseLayers.imagery = L.tileLayer('https://webst0{s}.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}', {
        subdomains: ['1', '2', '3', '4'], maxZoom: 18, attribution: ''
      });
    }
    if (kind === 'vector') baseLayers.vector.addTo(map);
    if (kind === 'imagery') baseLayers.imagery.addTo(map);
    document.getElementById('map').classList.toggle('no-basemap', kind === 'none');
  }

  function loadDistricts() {
    return api('/api/layers/districts').then(function (gj) {
      layerDistrict = L.geoJSON(gj, {
        pane: 'districts',
        style: districtStyle,
        onEachFeature: function (feature, layer) {
          var name = feature.properties.name;
          layer.bindTooltip(escapeHtml(name), { sticky: true, direction: 'auto', className: 'district-tip' });
          layer.on('mouseover', function () { layer.setStyle({ weight: 2.2, fillOpacity: 0.42 }); });
          layer.on('mouseout', function () { layerDistrict.resetStyle(layer); });
          layer.on('click', function () {
            state.district = (state.district === name) ? 'all' : name;
            state.page = 1;
            $('#selDistrict').value = state.district;
            refreshAll();
          });
        }
      });
      if (state.layers.district) layerDistrict.addTo(map);
      // 区县名称标签：用 divIcon 画在区县中心，随“行政区划”图层一起开关
      gj.features.forEach(function (f) {
        var c = f.properties.center || [0, 0];
        L.marker([c[1], c[0]], {
          pane: 'labels',
          interactive: false,
          icon: L.divIcon({
            className: 'district-label',
            html: escapeHtml(f.properties.name),
            iconSize: [0, 0],
            iconAnchor: [0, 0]
          })
        }).addTo(groupLabels);
      });
    });
  }

  var ramp = ['#f4f8fd', '#dbe9f6', '#a8cdea', '#6aa6d4', '#2f74a8', '#14507d'];
  function ratioColor(r) {
    var idx = Math.min(ramp.length - 1, Math.max(0, Math.round((r || 0) * (ramp.length - 1))));
    return ramp[idx];
  }

  function districtStyle(feature) {
    var name = feature.properties.name;
    var ratio = districtRatios[name];
    return {
      color: '#3f6f9c',
      weight: 1.1,
      opacity: 0.75,
      fillColor: ratio == null ? '#eef4fb' : ratioColor(ratio),
      fillOpacity: ratio == null ? 0.12 : 0.32
    };
  }

  function syncLayers() {
    if (!map) return;
    if (state.layers.district) {
      if (!map.hasLayer(layerDistrict)) layerDistrict.addTo(map);
      if (!map.hasLayer(groupLabels)) groupLabels.addTo(map);
      layerDistrict.eachLayer(function (l) { l.setStyle(districtStyle(l.feature)); });
    } else {
      if (map.hasLayer(layerDistrict)) map.removeLayer(layerDistrict);
      if (map.hasLayer(groupLabels)) map.removeLayer(groupLabels);
    }
    if (state.layers.facilities) { if (!map.hasLayer(groupPoints)) groupPoints.addTo(map); }
    else if (map.hasLayer(groupPoints)) map.removeLayer(groupPoints);
    if (state.layers.buffer) { if (!map.hasLayer(groupBuffer)) groupBuffer.addTo(map); }
    else if (map.hasLayer(groupBuffer)) map.removeLayer(groupBuffer);
    if (state.layers.gaps) { if (!map.hasLayer(groupGap)) groupGap.addTo(map); }
    else if (map.hasLayer(groupGap)) map.removeLayer(groupGap);
    if (state.layers.hotspot) { if (!map.hasLayer(groupHot)) groupHot.addTo(map); }
    else if (map.hasLayer(groupHot)) map.removeLayer(groupHot);
  }

  /* ------------------------------ 检索与表格 ------------------------------ */
  function refreshAll() {
    if (isBusy) return Promise.resolve();
    setLoading(true);
    return Promise.all([loadFacilities(), loadAnalysis()])
      .catch(function (err) { toast(err.message || '数据加载失败', 'err'); })
      .then(function () { setLoading(false); });
  }

  function loadFacilities() {
    var q = new URLSearchParams({
      keyword: state.keyword, category: state.category, district: state.district,
      level: state.level, year: state.year, page: state.page, page_size: state.pageSize
    });
    return api('/api/facilities?' + q.toString()).then(function (data) {
      state.lastFacilities = data;
      renderTable(data);
      renderPoints(data.map_items || []);
      $('#miniStats').innerHTML = '<span><b>' + data.total + '</b> 条命中</span>' +
        '<span>覆盖 <b>' + data.aggregate.districts + '</b> 个区县</span>';
      if (state.layers.buffer) renderBuffers(data.map_items || []);
    });
  }

  function catColor(cat) { return catColors[cat] || '#2f8bd6'; }

  function renderTable(data) {
    var tbody = $('#tableBody');
    if (!data.total) {
      var filters = [];
      if (state.keyword) filters.push('关键词“' + state.keyword + '”');
      if (state.category !== 'all') filters.push('类别“' + state.category + '”');
      if (state.district !== 'all') filters.push('区县“' + state.district + '”');
      if (state.level !== 'all') filters.push('等级“' + state.level + '”');
      var hint = filters.length ? '（当前筛选：' + filters.join('、') + '）' : '';
      tbody.innerHTML = '<tr><td colspan="8" class="empty">没有符合条件的设施' + escapeHtml(hint) +
        '，试试放宽筛选条件</td></tr>';
    } else {
      var start = (data.page - 1) * data.page_size;
      tbody.innerHTML = data.items.map(function (f, i) {
        return '<tr data-id="' + escapeHtml(f.id) + '">' +
          '<td class="th-idx">' + (start + i + 1) + '</td>' +
          '<td class="name-cell"><i class="cat-dot" style="background:' + catColor(f.category) + '"></i>' + escapeHtml(f.name) + '</td>' +
          '<td>' + escapeHtml(f.category) + '</td>' +
          '<td>' + escapeHtml(f.district) + '</td>' +
          '<td>' + escapeHtml(f.level) + '</td>' +
          '<td>' + f.year + '</td>' +
          '<td class="coord">' + f.lon.toFixed(4) + ', ' + f.lat.toFixed(4) + '</td>' +
          '<td><button class="row-btn" data-locate="' + escapeHtml(f.id) + '">定位</button></td>' +
          '</tr>';
      }).join('');
      $$('#tableBody .row-btn').forEach(function (btn) {
        btn.addEventListener('click', function (e) {
          e.stopPropagation();
          var id = btn.getAttribute('data-locate');
          locateFacility(id);
        });
      });
    }
    $('#tableSummary').textContent = '共 ' + data.total + ' 条' +
      (data.total ? ' · 第 ' + data.page + '/' + data.pages + ' 页' : '');
    renderPager(data);
  }

  function renderPager(data) {
    var pager = $('#pager');
    if (!data.total) { pager.innerHTML = ''; return; }
    var pages = data.pages, page = data.page;
    var html = '<button data-page="' + (page - 1) + '"' + (page <= 1 ? ' disabled' : '') + '>‹</button>';
    var from = Math.max(1, page - 2), to = Math.min(pages, from + 4);
    from = Math.max(1, to - 4);
    if (from > 1) html += '<button data-page="1">1</button><span class="page-info">…</span>';
    for (var p = from; p <= to; p++) {
      html += '<button data-page="' + p + '"' + (p === page ? ' class="active"' : '') + '>' + p + '</button>';
    }
    if (to < pages) html += '<span class="page-info">…</span><button data-page="' + pages + '">' + pages + '</button>';
    html += '<button data-page="' + (page + 1) + '"' + (page >= pages ? ' disabled' : '') + '>›</button>';
    pager.innerHTML = html;
    $$('#pager button').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var p = parseInt(btn.getAttribute('data-page'), 10);
        if (p >= 1 && p <= pages) { state.page = p; loadFacilities(); }
      });
    });
  }

  function renderPoints(items) {
    groupPoints.clearLayers();
    items.forEach(function (f) {
      var marker = L.circleMarker([f.lat, f.lon], {
        pane: 'points', radius: 4.6, color: '#fff', weight: 1.1,
        fillColor: catColor(f.category), fillOpacity: 0.95
      });
      marker.bindPopup(
        '<div class="popup-card"><b>' + escapeHtml(f.name) + '</b><br>' +
        escapeHtml(f.category) + ' · ' + escapeHtml(f.district) + '<br>' +
        '等级：' + escapeHtml(f.level || '—') + ' ｜ 建设年份：' + f.year + '<br>' +
        '服务半径：' + f.radius + ' m<br>坐标：' + f.lon.toFixed(4) + ', ' + f.lat.toFixed(4) + '</div>',
        { closeButton: true }
      );
      marker.addTo(groupPoints);
    });
  }

  function renderBuffers(items) {
    groupBuffer.clearLayers();
    if (!items.length) return;
    items.forEach(function (f) {
      L.circle([f.lat, f.lon], {
        pane: 'buffer',
        radius: f.radius,
        color: catColor(f.category),
        weight: 0.7,
        opacity: 0.45,
        fillColor: catColor(f.category),
        fillOpacity: 0.055,
        interactive: false
      }).addTo(groupBuffer);
    });
  }

  function locateFacility(id) {
    var data = state.lastFacilities;
    if (!data) return;
    var all = (data.map_items || []).concat(data.items || []);
    var f = null;
    for (var i = 0; i < all.length; i++) { if (all[i].id === id) { f = all[i]; break; } }
    if (!f) return;
    map.setView([f.lat, f.lon], Math.max(map.getZoom(), 13), { animate: true });
    state.picked = { lon: f.lon, lat: f.lat, name: f.name };
    $('#inpRouteTo').value = f.lon.toFixed(6) + ',' + f.lat.toFixed(6);
    var marker = L.circleMarker([f.lat, f.lon], {
      radius: 9, color: '#fff', weight: 2.5, fillColor: catColor(f.category), fillOpacity: 1
    }).addTo(map);
    marker.bindPopup('<b>' + escapeHtml(f.name) + '</b><br>' + escapeHtml(f.district) + ' · ' + f.year + ' 年').openPopup();
    setTimeout(function () { map.removeLayer(marker); }, 4500);
  }

  /* ------------------------------ 分析 ------------------------------ */
  function caliberText(data) {
    var cat = state.category === 'all' ? '全部类别' : state.category;
    var r = data && data.coverage && data.coverage.radii;
    var rt = (r && r.policy === 'uniform') ? ('统一半径 ' + r.uniform + ' 米') : '按设施类型半径';
    return cat + ' · ' + rt + ' · ' + state.year + ' 年';
  }

  function loadAnalysis() {
    var q = new URLSearchParams({ category: state.category, year: state.year });
    if (state.radius) q.set('radius', state.radius);
    return api('/api/analysis?' + q.toString()).then(function (data) {
      state.analysis = data;
      renderKpis(data);
      renderDistrictStyles(data);
      renderGaps(data.gaps);
      renderHotspots(data.hotspots);
      updateCharts(data);
      $('#caliber').textContent = caliberText(data);
      $('#kpiHotFoot').textContent = '占区内格网 ' + pct(data.hotspots.hot_cells / Math.max(1, (data.meta.cells_inside || 1)), 0);
    });
  }

  function renderKpis(data) {
    var c = data.coverage;
    $('#kpiCoverage').textContent = pct(c.ratio);
    $('#kpiCoverageFoot').textContent = '覆盖 ' + num(c.covered_area) + ' / ' + num(c.total_area) + ' km²';
    $('#kpiPop').textContent = pct(c.pop_ratio);
    $('#kpiPopFoot').textContent = '覆盖 ' + num(c.covered_pop, 1) + ' 万人（总 ' + num(c.total_pop, 0) + ' 万）';
    $('#kpiGap').textContent = num(data.gaps.area) + ' km²';
    $('#kpiGapFoot').textContent = '占 ' + pct(data.gaps.percent) + ' · ' + data.gaps.patch_count + ' 片';
    $('#kpiHot').textContent = data.hotspots.hot_cells;
  }

  function renderDistrictStyles(data) {
    districtRatios = {};
    data.districts.forEach(function (d) { districtRatios[d.name] = d.ratio; });
    if (!layerDistrict) return;
    layerDistrict.eachLayer(function (l) {
      if (!l.feature) return;
      l.setStyle(districtStyle(l.feature));
      var st = data.districts.filter(function (d) { return d.name === l.feature.properties.name; })[0];
      if (st) {
        l.setTooltipContent('<b>' + escapeHtml(st.name) + '</b><br>覆盖率 ' + pct(st.ratio) +
          '<br>设施 ' + st.count + ' 个 · 面积 ' + num(st.area) + ' km²');
      }
    });
  }

  function renderGaps(gaps) {
    groupGap.clearLayers();
    if (!gaps || !gaps.cells) return;
    gaps.cells.forEach(function (c) {
      L.rectangle([[c.lat - 0.01, c.lon - 0.01], [c.lat + 0.01, c.lon + 0.01]], {
        pane: 'gap', color: '#d9534f', weight: 0, fillColor: '#d9534f', fillOpacity: 0.24, interactive: false
      }).addTo(groupGap);
    });
    if (state.layers.gaps && !map.hasLayer(groupGap)) groupGap.addTo(map);
  }

  var hotColors = { '热点': '#c0392b', '次热': '#e8834a', '次冷': '#7aa9d8', '冷点': '#3d6fa8' };

  function renderHotspots(hot) {
    groupHot.clearLayers();
    if (!hot || !hot.cells) return;
    hot.cells.forEach(function (c) {
      L.rectangle([[c.lat - 0.005, c.lon - 0.005], [c.lat + 0.005, c.lon + 0.005]], {
        pane: 'hotspot', color: hotColors[c.level], weight: 0,
        fillColor: hotColors[c.level], fillOpacity: 0.55, interactive: false
      }).addTo(groupHot);
    });
    if (state.layers.hotspot && !map.hasLayer(groupHot)) groupHot.addTo(map);
  }

  /* ------------------------------ 图表 ------------------------------ */
  function ensureCharts() {
    if (!charts.district) charts.district = echarts.init($('#chartDistrict'));
    if (!charts.timeline) charts.timeline = echarts.init($('#chartTimeline'));
  }

  function updateCharts(data) {
    ensureCharts();
    var ds = data.districts;
    charts.district.setOption({
      grid: { left: 62, right: 40, top: 4, bottom: 4 },
      xAxis: {
        type: 'value', max: 100, min: 0,
        axisLabel: { formatter: '{value}%', fontSize: 9, color: '#9aa8ba' },
        splitLine: { lineStyle: { color: '#f0f5fa' } },
        axisLine: { show: false }, axisTick: { show: false }
      },
      yAxis: {
        type: 'category', inverse: true, data: ds.map(function (d) { return d.name; }),
        axisTick: { show: false }, axisLine: { show: false },
        axisLabel: { fontSize: 10, color: '#41536b' }
      },
      series: [{
        type: 'bar', barWidth: 9,
        data: ds.map(function (d) { return +(d.ratio * 100).toFixed(1); }),
        itemStyle: {
          borderRadius: [0, 5, 5, 0],
          color: new echarts.graphic.LinearGradient(0, 0, 1, 0, [
            { offset: 0, color: '#8fc3e8' }, { offset: 1, color: '#175582' }
          ])
        },
        label: { show: true, position: 'right', fontSize: 9, color: '#77869a', formatter: '{c}%' }
      }]
    }, true);

    var tl = data.timeline;
    charts.timeline.setOption({
      grid: { left: 38, right: 34, top: 12, bottom: 18 },
      tooltip: { trigger: 'axis' },
      xAxis: {
        type: 'category', data: tl.map(function (t) { return t.year; }),
        axisLabel: { fontSize: 9, color: '#9aa8ba' }, axisLine: { lineStyle: { color: '#e5ebf3' } },
        axisTick: { show: false }
      },
      yAxis: [
        { type: 'value', max: 60, axisLabel: { formatter: '{value}%', fontSize: 8, color: '#9aa8ba' }, splitLine: { lineStyle: { color: '#f0f5fa' } }, axisLine: { show: false }, axisTick: { show: false } },
        { type: 'value', axisLabel: { fontSize: 8, color: '#c7d3e0' }, splitLine: { show: false }, axisLine: { show: false }, axisTick: { show: false } }
      ],
      series: [
        {
          name: '设施数', type: 'bar', yAxisIndex: 1, barWidth: 14,
          data: tl.map(function (t) { return t.count; }),
          itemStyle: { color: '#dbe9f7', borderRadius: [4, 4, 0, 0] }
        },
        {
          name: '覆盖率', type: 'line', yAxisIndex: 0, smooth: true,
          data: tl.map(function (t) { return +(t.ratio * 100).toFixed(1); }),
          symbol: 'circle', symbolSize: 5,
          lineStyle: { width: 2, color: '#14507d' }, itemStyle: { color: '#14507d' },
          areaStyle: { color: 'rgba(20,80,125,.07)' }
        }
      ]
    }, true);
  }

  /* ------------------------------ AI 问答 ------------------------------ */
  function appendMessage(role, text) {
    var log = $('#chatLog');
    var el = document.createElement('div');
    el.className = 'msg ' + role;
    el.innerHTML = '<div class="msg-role">' + (role === 'user' ? '我' : '智能助手') + '</div>' +
      '<div class="msg-text">' + escapeHtml(text).replace(/\n/g, '<br>') + '</div>';
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;
    return el;
  }

  function loadChatSuggestions(items) {
    var wrap = $('#chatSuggest');
    wrap.innerHTML = items.map(function (q) {
      return '<button data-q="' + escapeHtml(q) + '">' + escapeHtml(q) + '</button>';
    }).join('');
    $$('button', wrap).forEach(function (btn) {
      btn.addEventListener('click', function () { sendChat(btn.getAttribute('data-q')); });
    });
  }

  function sendChat(text) {
    text = (text || '').trim();
    if (!text) { toast('请输入问题'); return; }
    appendMessage('user', text);
    $('#inpChat').value = '';
    var typing = appendMessage('ai', '正在检索指标并生成回答…');
    typing.querySelector('.msg-text').style.color = '#77869a';

    api('/api/ai/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: text, category: state.category, radius: state.radius, year: state.year })
    }, 60000).then(function (res) {
      typing.remove();
      var msg = appendMessage('ai', res.answer);
      if (res.mode === 'llm') {
        var tools = (res.tool_calls || []).map(function (t) { return t.name; });
        var meta = '大模型 <b>' + escapeHtml(res.model || '') + '</b> · ' +
          (tools.length ? '调用工具 <b>' + escapeHtml(tools.join('、')) + '</b>' : '未调用工具') +
          ' · ' + Math.round(res.ms || 0) + ' ms';
        if (res.usage && res.usage.total_tokens) meta += ' · ' + res.usage.total_tokens + ' tokens';
        appendMeta(msg, meta);
      } else if (res.llm_error) {
        appendMeta(msg, '大模型调用失败，已回落离线引擎：' + escapeHtml(res.llm_error));
      } else {
        appendMeta(msg, '当前离线规则引擎作答');
      }
      if (res.suggestions && res.suggestions.length) loadChatSuggestions(res.suggestions.slice(0, 4));
      applyActions(res.actions || []);
    }).catch(function (err) {      typing.remove();
      appendMessage('ai', '抱歉，暂时无法回答：' + err.message);
    });
  }

  /* ------------------------------ 大模型状态 ------------------------------ */
  function renderLlmStatus(llm) {
    state.llm = llm || {};
    var mode = $('#llmMode'), dot = $('#llmDot');
    if (!llm) return;
    if (llm.enabled) {
      dot.className = 'dot ok';
      mode.textContent = '大模型 · ' + (llm.provider || 'LLM') + ' · ' + (llm.model || '');
      mode.title = '已启用大模型 API：' + (llm.base_url || '');
    } else {
      dot.className = 'dot off';
      mode.textContent = '离线规则引擎 · 未配置大模型 API';
      mode.title = llm.reason || '';
    }
    $('#inpLlmProvider').value = llm.provider || '';
    $('#inpLlmBase').value = llm.base_url || '';
    $('#inpLlmModel').value = llm.model || '';
    $('#inpLlmKey').value = '';
    $('#inpLlmKey').placeholder = llm.key ? ('已保存 ' + llm.key + '，留空则不修改') : '填入 API Key（仅保存在本机）';
  }

  function appendMeta(el, html) {
    var extra = document.createElement('div');
    extra.className = 'msg-meta';
    extra.innerHTML = html;
    el.appendChild(extra);
  }

  /* ------------------------------ API 服务页 ------------------------------ */
  var wmsLayer = null;
  var WMS_ENDPOINT = 'https://ows.terrestris.de/osm/service';

  function apiOut(id, html) { $('#' + id).innerHTML = html; }

  function loadCalls() {
    api('/api/ext/calls?limit=12').then(function (res) {
      var list = $('#callList');
      if (!res.calls || !res.calls.length) {
        list.innerHTML = '<p class="placeholder">暂无调用记录，先做一次地址检索或路网计算。</p>';
        return;
      }
      list.innerHTML = res.calls.map(function (c) {
        var ok = c.state === 'error' || !c.status ? 'bad' : 'ok';
        var extra = [];
        if (c.model) extra.push(c.model);
        if (c.tokens) extra.push(c.tokens + ' tokens');
        if (c.cached) extra.push('缓存命中');
        var url = c.url || '';
        try { url = decodeURIComponent(url); } catch (e) { /* 保留原样 */ }
        if (url.length > 92) url = url.slice(0, 92) + '…';
        return '<div class="call-item">' +
          '<div class="c-top"><span>' + escapeHtml(c.service || '') + '</span>' +
          '<span style="color:' + (ok === 'ok' ? '#2f8f5b' : '#b3403a') + '">' +
          (c.status || 'ERR') + ' · ' + c.ms + ' ms</span></div>' +
          '<div class="c-sub">' + escapeHtml(c.time || '') + ' · ' +
          escapeHtml((extra.join(' · ') || (c.bytes + ' B')) + ' · ' + url) + '</div></div>';
      }).join('');
    }).catch(function (err) { $('#callList').innerHTML = '<p class="placeholder">' + escapeHtml(err.message) + '</p>'; });
  }

  function geoSearch() {
    var q = (($('#inpGeo') || {}).value || '').trim();
    if (q.length < 2) { toast('地址关键词至少 2 个字'); return; }
    apiOut('outGeo', '正在调用 Nominatim…');
    api('/api/geo/geocode?q=' + encodeURIComponent(q) + '&limit=5').then(function (res) {
      if (!res.items.length) { apiOut('outGeo', '未匹配到地址，换一个更常见的写法试试。'); return; }
      apiOut('outGeo', res.items.map(function (p) {
        return '<div class="call-item"><b>' + escapeHtml(p.name) + '</b><br>' +
          '<span class="c-sub">' + escapeHtml(p.address || '') + '</span><br>' +
          p.lat.toFixed(5) + ', ' + p.lon.toFixed(5) +
          ' <button class="btn tiny goto" data-lon="' + p.lon + '" data-lat="' + p.lat + '">定位</button></div>';
      }).join(''));
      $$('#outGeo .goto').forEach(function (b) {
        b.addEventListener('click', function () {
          map.setView([parseFloat(b.getAttribute('data-lat')), parseFloat(b.getAttribute('data-lon'))], 15);
          $('#inpRouteFrom').value = (+b.getAttribute('data-lon')).toFixed(6) + ',' + (+b.getAttribute('data-lat')).toFixed(6);
        });
      });
      loadCalls();
    }).catch(function (err) { apiOut('outGeo', '调用失败：' + escapeHtml(err.message)); loadCalls(); });
  }

  function routeCalc() {
    var from = ($('#inpRouteFrom').value || '').trim();
    var to = ($('#inpRouteTo').value || '').trim();
    if (!from && state.picked) from = state.picked.lon.toFixed(6) + ',' + state.picked.lat.toFixed(6);
    if (!to && state.picked) to = state.picked.lon.toFixed(6) + ',' + state.picked.lat.toFixed(6);
    if (!from || !to) { toast('请先定位起点与终点（或在地图上选中设施）'); return; }
    apiOut('outRoute', '正在调用 OSRM 路网服务…');
    api('/api/geo/route?from=' + encodeURIComponent(from) + '&to=' + encodeURIComponent(to)).then(function (res) {
      apiOut('outRoute', '<b>' + res.distance_km.toFixed(2) + ' km</b> · 驾车约 <b>' +
        res.duration_min.toFixed(1) + ' 分钟</b><br><span class="c-sub">直线之外的绕行已按真实路网计算，' +
        '轨迹点 ' + (res.geometry.coordinates || []).length + ' 个</span>');
      if (state.routeLine) map.removeLayer(state.routeLine);
      state.routeLine = L.geoJSON(res.geometry, { style: { color: '#14507d', weight: 4, opacity: .85 } }).addTo(map);
      map.fitBounds(state.routeLine.getBounds(), { padding: [26, 26] });
      loadCalls();
    }).catch(function (err) { apiOut('outRoute', '调用失败：' + escapeHtml(err.message)); loadCalls(); });
  }

  function wmsLoad() {
    apiOut('outWms', '正在读取 GetCapabilities…');
    api('/api/geo/wms').then(function (res) {
      apiOut('outWms', '服务：' + escapeHtml(res.service) + '，可用图层 ' + res.count + ' 个：<br>' +
        res.layers.slice(0, 5).map(function (l) { return '· ' + escapeHtml(l.name); }).join('<br>'));
      loadCalls();
    }).catch(function (err) { apiOut('outWms', '调用失败：' + escapeHtml(err.message)); loadCalls(); });
  }

  function wmsToggle() {
    var btn = $('#btnWmsLayer');
    if (wmsLayer) {
      map.removeLayer(wmsLayer); wmsLayer = null; btn.textContent = '叠加到地图';
      return;
    }
    wmsLayer = L.tileLayer.WMS(WMS_ENDPOINT, {
      layers: 'OSM-WMS', format: 'image/png', transparent: true,
      version: '1.3.0', attribution: 'terrestris OSM-WMS'
    }).addTo(map);
    btn.textContent = '移除叠加';
    apiOut('outWms', '已叠加 terrestris OSM-WMS 底图，可与本地矢量图层对照。');
  }


  /**
   * 把 AI 返回的动作落到界面：联动筛选、定位区县、切换图层等
   */
  function applyActions(actions) {
    if (!actions.length) return;
    var needRefresh = false;
    actions.forEach(function (a) {
      if (a.type === 'filter' && a.category) {
        state.category = a.category; state.page = 1; needRefresh = true;
        $$('#chipsCategory .chip').forEach(function (c) {
          c.classList.toggle('active', c.getAttribute('data-cat') === a.category);
        });
        $('#rngRadius').disabled = false;
        $('#lblRadius').textContent = '按设施类型默认';
      }
      if (a.type === 'radius') {
        state.radius = a.radius;
        $('#rngRadius').value = Math.min(3000, Math.max(300, a.radius));
        $('#lblRadius').textContent = a.radius + ' 米';
        needRefresh = true;
      }
      if (a.type === 'year') {
        state.year = a.year;
        var idx = state.meta.epochs.indexOf(a.year);
        if (idx >= 0) $('#rngYear').value = idx;
        $('#lblYear').textContent = a.year + ' 年';
        needRefresh = true;
      }
      if (a.type === 'layer') {
        var key = a.layer;
        if (key === 'none') return;
        state.layers[key] = true;
        var input = $('input[data-layer="' + key + '"]');
        if (input) input.checked = true;
        syncLayers();
      }
      if (a.type === 'focus') {
        focusDistrict(a.district);
      }
      if (a.type === 'search') {
        state.keyword = a.keyword;
        $('#inpKeyword').value = a.keyword;
        state.page = 1;
        needRefresh = true;
      }
    });
    if (needRefresh) refreshAll();
  }

  function focusDistrict(name) {
    if (!layerDistrict) return;
    var target = null;
    layerDistrict.eachLayer(function (l) { if (l.feature && l.feature.properties.name === name) target = l; });
    if (target) map.fitBounds(target.getBounds(), { padding: [24, 24] });
    if (state.district !== name) {
      state.district = name;
      $('#selDistrict').value = name;
      state.page = 1;
      refreshAll();
    }
  }

  /* ------------------------------ 研判报告 ------------------------------ */
  function generateReport() {
    var body = $('#reportBody');
    var btn = $('#btnReport');
    btn.disabled = true;
    body.innerHTML = '<p class="placeholder">正在按六段式结构生成报告…</p>';
    switchTab('insight');
    var q = new URLSearchParams({ category: state.category, year: state.year });
    if (state.radius) q.set('radius', state.radius);
    api('/api/ai/report?' + q.toString(), null, 120000).then(function (rep) {
      var html = '<div class="report-headline">' + escapeHtml(rep.headline) + '</div>';
      rep.sections.forEach(function (sec, i) {
        html += '<div class="report-section" style="animation-delay:' + (i * 60) + 'ms">' +
          '<h4>' + escapeHtml(sec.title) + '<span class="report-tag">' + escapeHtml(sec.tag) + '</span></h4>' +
          sec.text.split('\n\n').map(function (p) {
            return '<p>' + escapeHtml(p).replace(/\n/g, '<br>') + '</p>';
          }).join('') + '</div>';
      });
      html += '<p class="tiny" style="margin-top:6px">生成方式：' +
        escapeHtml(rep.mode === 'llm' ? ('大模型 ' + (rep.model || '') + '（依据本地分析结果成文）')
          : (rep.generated_by || '离线模板')) + '</p>';
      body.innerHTML = html;
    }).catch(function (err) {
      body.innerHTML = '<p class="placeholder">报告生成失败：' + escapeHtml(err.message) + '</p>';
    }).then(function () { btn.disabled = false; });
  }

  /* ------------------------------ 服务发布 ------------------------------ */
  function loadServices() {
    api('/api/services').then(function (res) {
      var list = $('#serviceList');
      list.innerHTML = res.services.map(function (s) {
        return '<div class="service-item">' +
          '<div class="service-top"><span class="service-name">' + escapeHtml(s.name) + '</span>' +
          '<span class="service-type">' + escapeHtml(s.type) + '</span></div>' +
          '<div class="service-desc">' + escapeHtml(s.desc) + '</div>' +
          '<div class="service-url"><input readonly value="' + escapeHtml(s.url) + '">' +
          '<button class="copy-btn" data-url="' + escapeHtml(s.url) + '">复制</button></div>' +
          '</div>';
      }).join('');
      $$('.copy-btn', list).forEach(function (btn) {
        btn.addEventListener('click', function () {
          var url = btn.getAttribute('data-url');
          var done = function () { toast('已复制服务地址'); };
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(url).then(done, function () { fallbackCopy(url); done(); });
          } else { fallbackCopy(url); done(); }
        });
      });
      $('#serviceBadge').textContent = '运行中';
      $('#serviceBadge').className = 'badge ok';
    }).catch(function (err) {
      $('#serviceBadge').textContent = '异常';
      $('#serviceBadge').className = 'badge bad';
      toast('服务目录加载失败：' + err.message, 'err');
    });
  }

  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (e) { /* 忽略：剪贴板不可用时不影响主流程 */ }
    document.body.removeChild(ta);
  }

  /* ------------------------------ 标签页 ------------------------------ */
  function switchTab(name) {
    $$('.tab').forEach(function (t) { t.classList.toggle('active', t.getAttribute('data-tab') === name); });
    $$('.tab-pane').forEach(function (p) { p.classList.add('hidden'); });
    var pane = $('#pane-' + name);
    if (pane) pane.classList.remove('hidden');
    if (name === 'insight') setTimeout(resizeCharts, 60);
    if (name === 'api') loadCalls();
  }

  function resizeCharts() {
    Object.keys(charts).forEach(function (k) { if (charts[k]) charts[k].resize(); });
  }

  /* ------------------------------ 事件绑定 ------------------------------ */
  function bindEvents() {
    $('#btnSearch').addEventListener('click', doSearch);
    $('#inpKeyword').addEventListener('keydown', function (e) { if (e.key === 'Enter') doSearch(); });
    $('#selDistrict').addEventListener('change', function (e) {
      state.district = e.target.value; state.page = 1; refreshAll();
    });
    $('#selLevel').addEventListener('change', function (e) {
      state.level = e.target.value; state.page = 1; refreshAll();
    });
    $('#selPageSize').addEventListener('change', function (e) {
      state.pageSize = parseInt(e.target.value, 10); state.page = 1; loadFacilities();
    });

    $$('#segBasemap button').forEach(function (btn) {
      btn.addEventListener('click', function () {
        $$('#segBasemap button').forEach(function (b) { b.classList.remove('active'); });
        btn.classList.add('active');
        state.basemap = btn.getAttribute('data-base');
        setBasemap(state.basemap);
      });
    });

    $('#rngYear').addEventListener('input', function (e) {
      var y = state.meta.epochs[parseInt(e.target.value, 10)];
      $('#lblYear').textContent = y + ' 年';
    });
    $('#rngYear').addEventListener('change', function (e) {
      state.year = state.meta.epochs[parseInt(e.target.value, 10)];
      state.page = 1;
      refreshAll();
    });

    $('#rngRadius').addEventListener('input', function (e) {
      state.radius = parseInt(e.target.value, 10);
      $('#lblRadius').textContent = state.radius + ' 米';
    });
    $('#rngRadius').addEventListener('change', function () { if (state.category !== 'all') loadAnalysis(); });
    $('#btnRadiusReset').addEventListener('click', function () {
      state.radius = null;
      $('#lblRadius').textContent = '按设施类型默认';
      var def = state.meta.default_radius[state.category] || 1000;
      $('#rngRadius').value = def;
      if (state.category !== 'all') loadAnalysis(); else refreshAll();
    });
    $('#btnRecalc').addEventListener('click', function () { refreshAll(); });

    $$('.tab').forEach(function (tab) {
      tab.addEventListener('click', function () { switchTab(tab.getAttribute('data-tab')); });
    });

    $('#btnSend').addEventListener('click', function () { sendChat($('#inpChat').value); });
    $('#inpChat').addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendChat($('#inpChat').value); }
    });

    // 大模型配置
    $('#btnLlmCfg').addEventListener('click', function () { $('#llmForm').classList.toggle('hidden'); });
    $('#btnLlmCancel').addEventListener('click', function () { $('#llmForm').classList.add('hidden'); });
    $('#btnLlmSave').addEventListener('click', function () {
      var payload = {
        provider: $('#inpLlmProvider').value.trim(),
        base_url: $('#inpLlmBase').value.trim(),
        model: $('#inpLlmModel').value.trim(),
        api_key: $('#inpLlmKey').value.trim()
      };
      if (!payload.base_url || !payload.model) { toast('Base URL 与模型名不能为空'); return; }
      api('/api/llm/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
      }).then(function (res) {
        renderLlmStatus(res);
        $('#llmForm').classList.add('hidden');
        toast(res.enabled ? '大模型已启用：' + res.model : '已保存，但仍未启用：' + res.reason);
      }).catch(function (err) { toast(err.message, 'err'); });
    });

    // API 服务页
    $('#btnGeo').addEventListener('click', geoSearch);
    $('#inpGeo').addEventListener('keydown', function (e) { if (e.key === 'Enter') geoSearch(); });
    $('#btnRoute').addEventListener('click', routeCalc);
    $('#btnRouteSel').addEventListener('click', function () {
      var c = map.getCenter();
      $('#inpRouteFrom').value = c.lng.toFixed(6) + ',' + c.lat.toFixed(6);
      toast('起点已设为当前地图中心');
    });
    $('#btnWms').addEventListener('click', wmsLoad);
    $('#btnWmsLayer').addEventListener('click', wmsToggle);
    $('#btnCalls').addEventListener('click', loadCalls);

    $('#btnReport').addEventListener('click', generateReport);
    $('#btnHeaderReport').addEventListener('click', generateReport);

    $('#btnHelp').addEventListener('click', function () { $('#modalHelp').classList.remove('hidden'); });
    $('#btnCloseHelp').addEventListener('click', function () { $('#modalHelp').classList.add('hidden'); });
    $('#modalHelp').addEventListener('click', function (e) {
      if (e.target.id === 'modalHelp') $('#modalHelp').classList.add('hidden');
    });

    window.addEventListener('resize', function () { resizeCharts(); if (map) map.invalidateSize(); });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') $('#modalHelp').classList.add('hidden');
    });
  }

  function doSearch() {
    state.keyword = $('#inpKeyword').value.trim();
    state.page = 1;
    refreshAll();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
