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
    radius: null,
    page: 1,
    pageSize: 20,
    layers: { district: true, facilities: true, buffer: true, gaps: false, hotspot: false, supply: false },
    basemap: 'vector',
    meta: null,
    analysis: null,
    supply: null,
    lastFacilities: null
  };

  var map = null;
  var layerDistrict = null;
  var groupPoints = null;
  var groupBuffer = null;
  var groupGap = null;
  var groupHot = null;
  var groupNearby = null;
  var groupSiting = null;
  var charts = {};
  var catColors = {};
  var districtRatios = {};
  var isBusy = false;

  /* ------------------------------ 可分享视图（URL hash） ------------------------------
     把筛选条件、图层、底图与地图视野写进地址栏：复制链接给别人，对方打开就是
     同一张图；报告里也能写“复现链接”，比只贴截图更有说服力。
     写法用 history.replaceState，不产生历史记录，浏览器回退不会一步一步退。 */
  var DEFAULT_LAYERS = ['district', 'facilities', 'buffer'];
  var hashView = { lat: null, lng: null, zoom: null };
  var viewReady = false; // 初始视野就位后才开始记录，避免把自动合成写进链接
  var hashTimer = null;
  var lastHash = '';

  // 解析 #c=医疗卫生&d=海州区&… 形式的键值对，畸形 hash 一律当没有
  function readHash() {
    var raw = String(location.hash || '').replace(/^#/, '');
    var out = {};
    if (!raw) return out;
    try {
      new URLSearchParams(raw).forEach(function (v, k) { out[k] = v; });
    } catch (e) { return {}; }
    return out;
  }

  // 首次加载时把 hash 里的状态灌进 state（必须在建控件之前执行）
  function applyHashToState(o) {
    if (!o) return;
    if (o.c) state.category = o.c;
    if (o.d) state.district = o.d;
    if (o.l) state.level = o.l;
    if (o.k) state.keyword = o.k;
    var r = parseInt(o.r, 10);
    if (r >= 300 && r <= 3000) state.radius = r;
    var ps = parseInt(o.ps, 10);
    if (ps === 10 || ps === 20 || ps === 50) state.pageSize = ps;
    var page = parseInt(o.p, 10);
    if (page >= 1) state.page = page;
    if (['vector', 'imagery', 'none'].indexOf(o.b) >= 0) state.basemap = o.b;
    if (o.ly) {
      var on = o.ly.split(',');
      Object.keys(state.layers).forEach(function (k) { state.layers[k] = on.indexOf(k) >= 0; });
    }
    // 视野只在带 ll+z 时采用，否则仍按全市域自动合成
    if (o.ll && o.z) {
      var pt = o.ll.split(',').map(Number);
      var z = Number(o.z);
      if (pt.length === 2 && !isNaN(pt[0]) && !isNaN(pt[1]) && z) {
        hashView = { lat: pt[0], lng: pt[1], zoom: z };
      }
    }
  }

  function serializeHash() {
    var p = new URLSearchParams();
    if (state.category !== 'all') p.set('c', state.category);
    if (state.district !== 'all') p.set('d', state.district);
    if (state.level !== 'all') p.set('l', state.level);
    if (state.radius && state.category !== 'all') p.set('r', state.radius);
    if (state.keyword) p.set('k', state.keyword);
    if (state.page > 1) p.set('p', state.page);
    if (state.pageSize !== 20) p.set('ps', state.pageSize);
    if (state.basemap !== 'vector') p.set('b', state.basemap);
    var on = Object.keys(state.layers).filter(function (k) { return state.layers[k]; });
    if (on.join(',') !== DEFAULT_LAYERS.join(',')) p.set('ly', on.join(','));
    if (hashView.lat != null) {
      p.set('ll', hashView.lat.toFixed(4) + ',' + hashView.lng.toFixed(4));
      p.set('z', String(hashView.zoom));
    }
    return p.toString();
  }

  // 合并短时间内的多次状态变化（滑块拖动、连续点图层），避免刷爆地址栏
  function writeHash(immediate) {
    if (hashTimer) { clearTimeout(hashTimer); hashTimer = null; }
    var run = function () {
      var next = serializeHash();
      if (!next && !location.hash) return;
      if (next === lastHash) return;
      lastHash = next;
      try {
        history.replaceState(null, '', location.pathname + location.search + (next ? '#' + next : ''));
      } catch (e) { location.hash = next; }
    };
    if (immediate) run();
    else hashTimer = setTimeout(run, 260);
  }

  applyHashToState(readHash());

  // 复制当前视图链接：写一次 hash 再取整条地址
  function shareView() {
    writeHash(true);
    var url = location.href;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(function () {
        toast('已复制，别人打开就是这张图');
      }).catch(function () { fallbackCopy(url); });
    } else {
      fallbackCopy(url);
    }
  }

  /* ------------------------------ 手机端底部抽屉 ------------------------------
     手机上地图占满屏，检索/研判/结果三块面板改成抽屉，由底部四个按钮切换；
     DOM 不复制，只切 class，桌面端完全不受影响。 */
  var mobileQuery = window.matchMedia('(max-width:820px)');
  var sheetMap = { left: '#panelLeft', right: '#panelRight', table: '#panelTable' };
  var openSheetName = null;

  function isMobileView() { return mobileQuery.matches; }

  // 给三块面板注入抓手条（标题 + 关闭），只在手机端显示
  function initMobileSheets() {
    var titles = { left: '数据检索与图层', right: '智能研判', table: '检索结果' };
    Object.keys(sheetMap).forEach(function (key) {
      var el = $(sheetMap[key]);
      if (!el || $('.sheet-grip', el)) return;
      var grip = document.createElement('div');
      grip.className = 'sheet-grip';
      grip.innerHTML = '<i class="grip-bar"></i><b>' + titles[key] + '</b>' +
        '<button class="icon-btn" aria-label="收起">×</button>';
      grip.querySelector('.icon-btn').addEventListener('click', function () { closeSheet(); });
      el.insertBefore(grip, el.firstChild);
    });
  }

  function openSheet(name) {
    if (!isMobileView() || !sheetMap[name]) return;
    Object.keys(sheetMap).forEach(function (key) {
      var el = $(sheetMap[key]);
      if (el) el.classList.toggle('open', key === name);
    });
    openSheetName = name;
    $$('.mob-btn').forEach(function (b) { b.classList.toggle('active', b.getAttribute('data-sheet') === name); });
    if (name === 'right') setTimeout(resizeCharts, 280);
    if (name === 'table') setTimeout(function () { if (map) map.invalidateSize(); }, 280);
  }

  function closeSheet() {
    Object.keys(sheetMap).forEach(function (key) {
      var el = $(sheetMap[key]);
      if (el) el.classList.remove('open');
    });
    openSheetName = null;
    $$('.mob-btn').forEach(function (b) { b.classList.remove('active'); });
  }

  function toggleSheet(name) {
    if (openSheetName === name) closeSheet(); else openSheet(name);
  }

  // 视口从手机切回桌面时，清掉抽屉状态，避免面板停在半空
  mobileQuery.addEventListener('change', function () {
    if (!isMobileView()) {
      closeSheet();
      setTimeout(function () { if (map) map.invalidateSize(); resizeCharts(); }, 60);
    }
  });

  /* ------------------------------ 工具函数 ------------------------------ */
  // HTML 转义：凡是要塞进 innerHTML 的字符串都过这一层，防止字段里带 < > 破坏结构
  function escapeHtml(text) {
    return String(text == null ? '' : text)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  // 百分比显示：空值/非法值统一显示 —，避免出现 NaN%
  function pct(v, digits) {
    if (v == null || isNaN(v)) return '—';
    return (v * 100).toFixed(digits == null ? 1 : digits) + '%';
  }

  // 数值显示：按位数四舍五入，空值显示 —
  function num(v, digits) {
    if (v == null || isNaN(v)) return '—';
    return Number(v).toFixed(digits == null ? 0 : digits);
  }

  var toastTimer = null;
  // 轻提示：3.2 秒自动淡出，type='err' 显示红色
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
  // 统一请求封装：默认 15 秒超时、解析后端 {error:{message}} 结构，
  //  把网络错误翻译成能看懂的中文提示，调用方只处理成功分支与提示文案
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

  // 地图上的“正在测算”遮罩；同时置 isBusy，避免用户连点触发并发请求
  function setLoading(on) {
    isBusy = on;
    var el = $('#mapLoading');
    if (on) el.classList.remove('hidden'); else el.classList.add('hidden');
  }

  /* ------------------------------ 初始化 ------------------------------ */
  // 冷启动提示：公网免费实例休眠后首访要 30–60 秒才响应，
  // 这里显示遮罩 + 进度条 + 自动重试，避免用户误以为服务不可用。
  var bootTimer = null;

  // 更新冷启动遮罩的提示文案
  function setBootTip(text) {
    var el = $('#bootTip');
    if (el) el.textContent = text;
  }

  // 冷启动进度条：60 秒内推进到 90%（表示还在等），连通后由 finishBoot 补满
  function startBootProgress() {
    var started = Date.now();
    var bar = $('#bootBar');
    clearInterval(bootTimer);
    bootTimer = setInterval(function () {
      // 60 秒内进度走到 90%，真正连通时直接补满
      var p = Math.min(90, ((Date.now() - started) / 60000) * 90);
      if (bar) bar.style.width = p.toFixed(1) + '%';
    }, 500);
  }

  // 连接成功：进度补满、遮罩淡出并隐藏，让位给主界面
  function finishBoot() {
    clearInterval(bootTimer);
    var bar = $('#bootBar');
    if (bar) bar.style.width = '100%';
    var veil = $('#bootVeil');
    if (veil) {
      veil.classList.add('done');
      setTimeout(function () { veil.classList.add('hidden'); }, 260);
    }
  }

  // 启动入口：带 3 次自动重试地拉 /api/meta（覆盖公网免费实例冷启动），成功后进入 onMeta
  function boot() {
    var tries = 0;
    startBootProgress();

    // 单次连接尝试：超时放宽到 90 秒；失败 5 秒后重试，连续 3 次才提示手动重连
    function connect() {
      tries += 1;
      if (tries === 1) setBootTip('首次访问需唤醒云端实例（约 30–60 秒），请稍候…');
      else setBootTip('第 ' + tries + ' 次尝试连接，服务可能仍在唤醒…');

      // 单次超时放宽到 90 秒，覆盖冷启动
      api('/api/meta', null, 90000).then(function (meta) {
        finishBoot();
        onMeta(meta);
      }).catch(function (err) {
        if (tries < 3) {
          setBootTip('服务正在唤醒，5 秒后自动重试（第 ' + tries + ' / 3 次）…');
          setTimeout(connect, 5000);
          return;
        }
        clearInterval(bootTimer);
        $('#bootTitle').textContent = '暂时无法连接服务';
        setBootTip(err && err.message ? err.message : '请检查网络后重试');
        $('#bootRetry').classList.remove('hidden');
        $('#bootRetry').onclick = function () { location.reload(); };
      });
    }

    connect();
  }

  // 元信息到手后的正式初始化：填顶栏、建控件、初始化地图、拉数据
  function onMeta(meta) {
    state.meta = meta;
    meta.categories_meta.forEach(function (c) { catColors[c.name] = c.color; });

    $('#pillFacility').textContent = meta.facility_total;
    $('#pillDistrict').textContent = meta.districts.length;
    $('#pillService').textContent = '服务在线';
    $('#dotService').className = 'dot ok';
    renderLlmStatus(meta.llm);
    renderSnapshot(meta);

    buildCategoryChips();
    buildDistrictSelect();
    buildLayerList();
    buildLegend();
    initMap();
    bindEvents();

    // 从链接进入时把状态回填到控件上，避免“地图按海州画、控件却写着全部”
    $('#inpKeyword').value = state.keyword || '';
    $('#selLevel').value = state.level;
    $('#selPageSize').value = String(state.pageSize);

    Promise.all([loadDistricts(), refreshAll()]).then(function () {
      loadServices(); // 服务发布信息在后台静默加载
      loadChatSuggestions(['哪个区覆盖最差？', '还有哪些覆盖盲区？', '医疗设施正在往哪里集聚？']);
      writeHash(true); // 首屏把当前状态写进地址，直接复制就是一可用链接
    }).catch(function (err) {
      $('#pillService').textContent = '数据加载失败';
      $('#dotService').className = 'dot bad';
      toast(err.message || '数据加载失败', 'err');
    });
  }

  /* ------------------------------ 左栏控件 ------------------------------ */
  // 半径滑块与类别联动：全部类别只能按类型默认，单类别才允许统一半径
  function syncRadiusControl() {
    var rng = $('#rngRadius');
    var lbl = $('#lblRadius');
    if (!rng || !lbl || !state.meta) return;
    if (state.category === 'all') {
      rng.disabled = true;
      rng.value = 1000;
      lbl.textContent = '按设施类型默认';
      return;
    }
    rng.disabled = false;
    rng.value = state.radius || (state.meta.default_radius[state.category] || 1000);
    lbl.textContent = state.radius ? state.radius + ' 米' : '按设施类型默认';
  }

  // 生成五类设施筛选按钮，点击切换 state.category 并重新检索
  function buildCategoryChips() {
    var wrap = $('#chipsCategory');
    var html = '<button class="chip' + (state.category === 'all' ? ' active' : '') + '" data-cat="all">全部类别</button>';
    state.meta.categories_meta.forEach(function (c) {
      html += '<button class="chip' + (state.category === c.name ? ' active' : '') + '" data-cat="' + escapeHtml(c.name) + '">' +
        '<i class="cdot" style="background:' + c.color + '"></i>' + escapeHtml(c.name) + '</button>';
    });
    wrap.innerHTML = html;
    syncRadiusControl();
    $$('.chip', wrap).forEach(function (chip) {
      chip.addEventListener('click', function () {
        $$('.chip', wrap).forEach(function (c) { c.classList.remove('active'); });
        chip.classList.add('active');
        state.category = chip.getAttribute('data-cat');
        state.radius = null;
        state.page = 1;
        syncRadiusControl();
        refreshAll();
      });
    });
  }

  // 区县下拉框：区县名来自后端 /api/meta，不在前端写死
  function buildDistrictSelect() {
    var sel = $('#selDistrict');
    var html = '<option value="all">全部区县</option>';
    state.meta.districts.forEach(function (name) {
      html += '<option value="' + escapeHtml(name) + '">' + escapeHtml(name) + '</option>';
    });
    sel.innerHTML = html;
    // 若链接里带了区县，下拉框要显示同一项，避免“地图是海州、下拉写着全部”
    sel.value = state.district;
    if (sel.value !== state.district) { state.district = 'all'; sel.value = 'all'; }
  }

  // 图层开关列表（行政区划/点位/服务圈/盲区/热点/达标率分级）
  function buildLayerList() {
    var rows = [
      { key: 'district', name: '行政区划', color: '#14507d' },
      { key: 'facilities', name: '设施点位', color: '#2f8bd6' },
      { key: 'buffer', name: '服务半径缓冲区', color: '#8fc3e8' },
      { key: 'gaps', name: '覆盖盲区', color: '#d9534f' },
      { key: 'hotspot', name: '热点格网', color: '#c0392b' },
      { key: 'supply', name: '达标率分级', color: '#2f9e6e' }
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

  // 图例：五类设施配色，颜色由后端统一给出，保证图例与点位一致
  function buildLegend() {
    var html = state.meta.categories_meta.map(function (c) {
      return '<span><i style="background:' + c.color + '"></i>' + escapeHtml(c.name) + '</span>';
    }).join('');
    $('#legendCats').innerHTML = html;
  }

  // 数据快照卡：说明点位来源、快照年份与清洗口径，也解释为什么没有逐年时序
  function renderSnapshot(meta) {
    // 地图左上角的数据快照卡：把来源、快照年份和点数摆在明面上，
    // 避免使用者把 POI 快照误读成逐年统计
    var year = meta.data_snapshot || '2025';
    $('#lblSnap').textContent = year + ' 年快照';
    var src = meta.data_source === 'amap' ? '高德开放平台 POI' : (meta.data_source || '本地数据');
    $('#snapNote').innerHTML = src + ' · ' + meta.facility_total + ' 个设施点位<br><span class="tiny">不含竣工年份，改看半径敏感性</span>';
  }

  /* ------------------------------ 地图 ------------------------------ */
  var groupLabels = null;

  // 初始化 Leaflet：底图、专题图层分组（点/服务圈/盲区/热点/建议点/身边设施）、缩放与比例尺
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
    // 缩放变化时重刷格网、服务圈与点位样式，避免放大后盲区/服务圈糊满整屏
    map.on('zoomend', function () { restyleGrids(); restyleBuffers(); restylePoints(); });

    groupPoints = L.layerGroup().addTo(map);
    groupBuffer = L.layerGroup().addTo(map);
    groupGap = L.layerGroup();
    groupHot = L.layerGroup();
    groupNearby = L.layerGroup().addTo(map);
    groupSiting = L.layerGroup().addTo(map);
    groupLabels = L.layerGroup().addTo(map);

    setBasemap(state.basemap);
    // 视野记录：用户拖动或缩放后，把中心与层级写进链接（初始自动合成阶段不记）
    map.on('moveend', function () {
      if (!viewReady) return;
      var c = map.getCenter();
      hashView = { lat: c.lat, lng: c.lng, zoom: map.getZoom() };
      writeHash();
    });
    // 调试出口：浏览器控制台可用 GeoAccess.map / GeoAccess.state / GeoAccess.layers()
    // 检查图层与状态；scripts/diag_map.py 也靠它定位视野
    window.GeoAccess = { map: map, state: state, layers: function () {
      return { district: layerDistrict, gap: groupGap, hot: groupHot, points: groupPoints };
    } };
  }

  var baseLayers = {};

  // 瓦片容错：高德有 4 个瓦片子域，某一个节点偶发断连（网络抖动、节点被限流）时，
  // 换下一个子域重试，避免底图上留下灰色空白块；重试 3 次仍失败就放弃，不无限刷。
  function resilientTiles(layer) {
    var order = ['1', '3', '2', '4'];
    layer.on('tileerror', function (e) {
      var img = e.tile;
      if (!img || !img.src) return;
      var tries = parseInt(img.getAttribute('data-retry') || '0', 10);
      if (tries >= 3) return;
      img.setAttribute('data-retry', String(tries + 1));
      var src = String(img.src).split('&_r=')[0];
      var cur = (src.match(/web(?:rd|st)0([1-4])/) || [])[1] || '1';
      var next = order[(order.indexOf(cur) + 1) % order.length];
      src = src.replace(/(web(?:rd|st)0)[1-4]/, '$1' + next);
      // Leaflet 只在自身回调里加 leaflet-tile-loaded 才让瓦片可见；
      // 手工换 src 重取成功后要自己补这个类，否则图片下载到了也还是隐藏的
      img.addEventListener('load', function () {
        img.classList.add('leaflet-tile-loaded');
      }, { once: true });
      window.setTimeout(function () { img.src = src + '&_r=' + Date.now(); }, 400 + tries * 500);
    });
    // 兜底：首屏 3.5 秒后若仍有没加载出来的瓦片，整体重取一次（只做一次，不循环）
    window.setTimeout(function () {
      if (!layer._map) return;
      var pane = layer._map.getPane('tilePane');
      if (!pane) return;
      var bad = pane.querySelectorAll('.leaflet-tile:not(.leaflet-tile-loaded)');
      if (bad.length) layer.redraw();
    }, 3500);
    return layer;
  }

  // 底图切换：矢量 / 影像 / 无底图（无底图用于纯数据分析和断网演示）
  function setBasemap(kind) {
    if (!map) return;
    Object.keys(baseLayers).forEach(function (k) {
      if (baseLayers[k] && map.hasLayer(baseLayers[k])) map.removeLayer(baseLayers[k]);
    });
    if (!baseLayers.vector) {
      baseLayers.vector = resilientTiles(L.tileLayer('https://webrd0{s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}', {
        subdomains: ['1', '2', '3', '4'], maxZoom: 18, attribution: ''
      }));
      baseLayers.imagery = resilientTiles(L.tileLayer('https://webst0{s}.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}', {
        subdomains: ['1', '2', '3', '4'], maxZoom: 18, attribution: ''
      }));
    }
    if (kind === 'vector') baseLayers.vector.addTo(map);
    if (kind === 'imagery') baseLayers.imagery.addTo(map);
    document.getElementById('map').classList.toggle('no-basemap', kind === 'none');
    writeHash();
  }

  // 加载区县边界，按覆盖率或达标率着色，绑定悬浮高亮与点击定位
  var fittedOnce = false;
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
      // 首次加载把视野对齐整个市域，保证六个区县（含最北的赣榆区）都在画面内，
      // 而不是用固定中心+缩放把北部的赣榆区切在画面外
      if (!fittedOnce) {
        fittedOnce = true;
        // 带视野参数的链接按原视野打开，否则自动合成到整个市域
        if (hashView.lat != null) map.setView([hashView.lat, hashView.lng], hashView.zoom);
        else map.fitBounds(layerDistrict.getBounds(), { padding: [12, 12] });
        setTimeout(function () { viewReady = true; }, 500);
      }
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
  // 覆盖率 → 颜色：单色由浅到深的顺序色阶，避免多色误导分类
  function ratioColor(r) {
    var idx = Math.min(ramp.length - 1, Math.max(0, Math.round((r || 0) * (ramp.length - 1))));
    return ramp[idx];
  }

  // 区县样式：打开“达标率分级”时按四档上色，否则按覆盖率着色
  function districtStyle(feature) {
    var name = feature.properties.name;
    // 打开“达标率分级”时，用 15 分钟步行达标率给区县分级设色（四档色带）
    if (state.layers.supply && state.supply) {
      var s = (state.supply.districts || []).filter(function (d) { return d.name === name; })[0];
      if (s) {
        return { color: '#3f6f9c', weight: 1.1, opacity: 0.7, fillColor: s.color, fillOpacity: 0.5 };
      }
    }
    var ratio = districtRatios[name];
    return {
      color: '#3f6f9c',
      weight: 1.1,
      opacity: 0.75,
      fillColor: ratio == null ? '#eef4fb' : ratioColor(ratio),
      fillOpacity: ratio == null ? 0.12 : 0.32
    };
  }

  // 图层总开关：按 state.layers 增删图层，并联动图例显隐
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

    // 达标率分级必须叠在行政区划上，因此同时保证区划图层可见
    var legendSupply = $('#legendSupply');
    if (state.layers.supply) {
      if (!map.hasLayer(layerDistrict)) layerDistrict.addTo(map);
      layerDistrict.eachLayer(function (l) { l.setStyle(districtStyle(l.feature)); });
      if (legendSupply) legendSupply.classList.remove('hidden');
    } else if (legendSupply) {
      legendSupply.classList.add('hidden');
      if (state.layers.district) layerDistrict.eachLayer(function (l) { l.setStyle(districtStyle(l.feature)); });
    }
    writeHash();
  }

  /* ------------------------------ 检索与表格 ------------------------------ */
  // 并行刷新检索结果 + 覆盖分析 + 供需达标率，统一开关遮罩
  // 免费实例刚唤醒时接口偶发超时，失败后先静默重试一次，仍失败才提示
  function refreshAll() {
    if (isBusy) return Promise.resolve();
    setLoading(true);
    var run = function () { return Promise.all([loadFacilities(), loadAnalysis(), loadSupply()]); };
    return run()
      .catch(function () {
        return new Promise(function (resolve) { setTimeout(resolve, 3000); }).then(run);
      })
      .catch(function (err) {
        toast((err.message || '数据加载失败') + '，稍等几秒后重试即可', 'err');
      })
      .then(function () { setLoading(false); });
  }

  // 按当前筛选条件拉检索结果（分页 20/50 条），同时刷新表格与地图点位
  function loadFacilities() {
    var q = new URLSearchParams({
      keyword: state.keyword, category: state.category, district: state.district,
      level: state.level, page: state.page, page_size: state.pageSize
    });
    return api('/api/facilities?' + q.toString(), {}, 60000).then(function (data) {
      state.lastFacilities = data;
      renderTable(data);
      renderPoints(data.map_items || []);
      $('#miniStats').innerHTML = '<span><b>' + data.total + '</b> 条命中</span>' +
        '<span>覆盖 <b>' + data.aggregate.districts + '</b> 个区县</span>';
      if (state.layers.buffer) renderBuffers(data.map_items || []);
      writeHash();
    });
  }

  // 取类别配色，未知类别给默认蓝
  function catColor(cat) { return catColors[cat] || '#2f8bd6'; }

  // 渲染结果表：名称/类别/区县/等级/地址/坐标 + 每行“定位”按钮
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
          '<td class="addr-cell">' + escapeHtml(f.address || '—') + '</td>' +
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

  // 渲染分页器：上一页、页码、下一页；页数多时省略中间页码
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

  // 点位半径随缩放收敛：全市概览时 4000 多个点会糊成一片，缩小圆点才看得出分布
  function pointRadius() {
    var z = map ? map.getZoom() : 9;
    if (z <= 9) return isMobileView() ? 2.6 : 3.4;
    if (z <= 10.5) return isMobileView() ? 3.2 : 4.0;
    return 4.6;
  }

  function restylePoints() {
    var r = pointRadius();
    groupPoints.eachLayer(function (l) { if (l.setRadius) l.setRadius(r); });
  }

  // 把当前页设施画成点，按类别着色，点击弹出信息卡
  function renderPoints(items) {
    groupPoints.clearLayers();
    var r = pointRadius();
    items.forEach(function (f) {
      var marker = L.circleMarker([f.lat, f.lon], {
        pane: 'points', radius: r, color: '#fff', weight: 1.1,
        fillColor: catColor(f.category), fillOpacity: 0.95
      });
      marker.bindPopup(
        '<div class="popup-card"><b>' + escapeHtml(f.name) + '</b><br>' +
        escapeHtml(f.category) + ' · ' + escapeHtml(f.district) + '<br>' +
        '等级：' + escapeHtml(f.level || '—') + '<br>' +
        '地址：' + escapeHtml(f.address || '—') + '<br>' +
        '服务半径：' + f.radius + ' m<br>坐标：' + f.lon.toFixed(4) + ', ' + f.lat.toFixed(4) + '</div>',
        { closeButton: true }
      );
      marker.addTo(groupPoints);
    });
  }

  // 服务圈的填充强度随缩放自适应：放大后单个圆就占满一屏，几十个圆叠起来会糊成一片，
  // 因此高缩放只留描边（看得清半径形状），低缩放才用淡填充表达覆盖密度
  function bufferStyle() {
    var z = map ? map.getZoom() : 9;
    if (z >= 12) return { weight: 1.0, opacity: 0.55, fillOpacity: 0, dashArray: '4 3' };
    if (z >= 10.5) return { weight: 0.8, opacity: 0.45, fillOpacity: 0.02, dashArray: null };
    return { weight: 0.7, opacity: 0.45, fillOpacity: 0.055, dashArray: null };
  }

  function restyleBuffers() {
    var st = bufferStyle();
    groupBuffer.eachLayer(function (l) {
      l.setStyle({ weight: st.weight, opacity: st.opacity, fillOpacity: st.fillOpacity, dashArray: st.dashArray });
    });
  }

  // 按设施类型半径画服务圈（半透明圆），半径差异直接可见
  function renderBuffers(items) {
    groupBuffer.clearLayers();
    if (!items.length) return;
    var st = bufferStyle();
    items.forEach(function (f) {
      L.circle([f.lat, f.lon], {
        pane: 'buffer',
        radius: f.radius,
        color: catColor(f.category),
        weight: st.weight,
        opacity: st.opacity,
        fillColor: catColor(f.category),
        fillOpacity: st.fillOpacity,
        dashArray: st.dashArray,
        interactive: false
      }).addTo(groupBuffer);
    });
  }

  // 点击“定位”：地图飞到该设施并短暂闪烁标记
  function locateFacility(id) {
    var data = state.lastFacilities;
    if (!data) return;
    // 手机上结果表是抽屉，定位后收起抽屉，让用户直接看到地图
    if (isMobileView()) closeSheet();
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
    marker.bindPopup('<b>' + escapeHtml(f.name) + '</b><br>' + escapeHtml(f.district) + ' · ' + escapeHtml(f.category)).openPopup();
    setTimeout(function () { map.removeLayer(marker); }, 4500);
  }

  /* ---------------------- 身边设施（15 分钟生活圈） ---------------------- */
  // 身边设施入口：请求浏览器定位；用户拒绝或超时则退回地图中心点再查询
  function locateNearby() {
    var btn = $('#btnNearby');
    $('#nearbyPanel').classList.remove('hidden');
    $('#nearbyLoc').textContent = '正在获取位置…';
    $('#nearbyList').innerHTML = '';
    $('#nearbyFoot').textContent = '';
    btn.disabled = true;

    if (!navigator.geolocation) {
      queryNearby(map.getCenter().lng, map.getCenter().lat, '浏览器不支持定位，按地图中心查询');
      btn.disabled = false;
      return;
    }
    navigator.geolocation.getCurrentPosition(
      function (pos) {
        queryNearby(pos.coords.longitude, pos.coords.latitude);
        btn.disabled = false;
      },
      function () {
        // 用户拒绝授权或定位超时：不弹死，改用地图中心，保证功能可用
        queryNearby(map.getCenter().lng, map.getCenter().lat, '未获得定位权限，按地图中心查询');
        btn.disabled = false;
      },
      { enableHighAccuracy: true, timeout: 8000, maximumAge: 60000 }
    );
  }

  // 按坐标查询身边设施并渲染面板
  function queryNearby(lon, lat, note) {
    if (note) $('#nearbyLoc').textContent = note;
    api('/api/nearby?lon=' + lon + '&lat=' + lat + '&radius=1500').then(function (data) {
      renderNearby(data, note);
    }).catch(function (err) {
      $('#nearbyLoc').textContent = '查询失败：' + (err.message || '未知错误');
    });
  }

  // 距离显示：1 km 以上换算成公里，避免"1000 m 却判为超出步行圈"看起来自相矛盾
  function fmtDist(m) {
    return m >= 1000 ? (m / 1000).toFixed(2) + ' km' : Math.round(m) + ' m';
  }

  // 渲染身边设施面板：五类命中数与最近距离，步行圈内没有的类别标红提示缺失
  function renderNearby(data, note) {
    var loc = data.loc;
    $('#nearbyLoc').textContent = (note ? note + '；' : '') + (loc.district || '研究区外') +
      ' · ' + loc.lon.toFixed(4) + ', ' + loc.lat.toFixed(4);
    $('#nearbyList').innerHTML = data.groups.map(function (g) {
      var first = g.items[0];
      return '<li class="nearby-row ' + (g.ok ? 'ok' : 'miss') + '">' +
        '<i style="background:' + g.color + '"></i>' +
        '<div><b>' + escapeHtml(g.category) + '</b>' +
        (first
          ? '<div class="meta">' + escapeHtml(first.name) + ' · ' + fmtDist(first.dist) +
            (first.grade ? ' · ' + escapeHtml(first.grade) : '') + '</div>'
          : '<div class="meta">1.5 km 内没有该类设施</div>') +
        '<div class="meta">步行圈内 ' + g.in_walk + ' 处 · 半径内 ' + g.total + ' 处</div></div>' +
        '<span class="flag">' + (g.ok ? '已覆盖' : '缺少') + '</span></li>';
    }).join('');
    $('#nearbyFoot').textContent = data.summary.popup;

    // 地图表现：位置点 + 1000 m 步行圈（虚线）+ 1500 m 搜索圈
    groupNearby.clearLayers();
    L.circleMarker([loc.lat, loc.lon], {
      pane: 'points', radius: 7, color: '#fff', weight: 2.5, fillColor: '#14507d', fillOpacity: 1
    }).bindTooltip('我的位置', { direction: 'top' }).addTo(groupNearby);
    L.circle([loc.lat, loc.lon], {
      pane: 'buffer', radius: loc.walk_m, color: '#14507d', weight: 1.4, dashArray: '4 3',
      fillOpacity: 0.045, fillColor: '#14507d', interactive: false
    }).addTo(groupNearby);
    L.circle([loc.lat, loc.lon], {
      pane: 'buffer', radius: loc.radius, color: '#14507d', weight: 0.8, opacity: 0.5,
      fillOpacity: 0.02, fillColor: '#14507d', interactive: false
    }).addTo(groupNearby);
    map.setView([loc.lat, loc.lon], Math.max(map.getZoom(), 13), { animate: true });
  }

  /* ---------------------- 盲区补点选址（贪心最大覆盖） ---------------------- */
  // 生成盲区补点建议：调 /api/siting，按钮置灰防重复点击
  function runSiting() {
    var btn = $('#btnSiting');
    btn.disabled = true;
    $('#sitingBody').innerHTML = '<p class="placeholder">正在比较候选点位…</p>';
    api('/api/siting?k=5&radius=1000').then(function (data) {
      renderSiting(data);
      btn.disabled = false;
      btn.textContent = '重新生成';
    }).catch(function (err) {
      $('#sitingBody').innerHTML = '<p class="placeholder">生成失败：' + escapeHtml(err.message || '未知错误') + '</p>';
      btn.disabled = false;
    });
  }

  // 渲染补点结果：补点前后人口覆盖率、每个备选点的区县/建议类型/新增人口
  function renderSiting(data) {
    var b = data.before, a = data.after;
    $('#sitingBody').innerHTML =
      '<div class="siting-sum">补 <b>' + data.picks.length + '</b> 处，人口覆盖率 ' +
      pct(b.pop_ratio) + ' → <b>' + pct(a.pop_ratio) + '</b>（+' + num(data.gain_pop, 1) + ' 万人）</div>' +
      data.picks.map(function (p) {
        return '<div class="siting-row"><span class="no">' + p.rank + '</span>' +
          '<span class="txt"><b>' + escapeHtml(p.district) + '</b> ' +
          p.lon.toFixed(3) + ', ' + p.lat.toFixed(3) +
          '<br><em>建议建 ' + escapeHtml(p.suggest || '综合设施') + ' · 新增 ' +
          num(p.gain_pop, 2) + ' 万人 · 累计 ' + pct(p.cum_pop_ratio) + '</em></span></div>';
      }).join('');

    groupSiting.clearLayers();
    data.picks.forEach(function (p) {
      L.marker([p.lat, p.lon], {
        pane: 'points',
        icon: L.divIcon({ className: '', html: '<div class="pin">' + p.rank + '</div>',
                          iconSize: [20, 20], iconAnchor: [10, 10] })
      }).bindTooltip('建议点位 ' + p.rank + '：' + p.district + ' · 新增 ' + num(p.gain_pop, 2) + ' 万人',
                     { direction: 'top' }).addTo(groupSiting);
      L.circle([p.lat, p.lon], {
        pane: 'buffer', radius: data.radius, color: '#d9534f', weight: 1, dashArray: '3 3',
        fillColor: '#d9534f', fillOpacity: 0.06, interactive: false
      }).addTo(groupSiting);
    });
    if (data.picks.length) {
      map.fitBounds(L.latLngBounds(data.picks.map(function (p) { return [p.lat, p.lon]; })), { padding: [60, 60] });
    }
  }

  /* ------------------------------ 分析 ------------------------------ */
  // 地图底部口径条：类别 · 半径方案 · 数据快照，让读图的人知道口径
  function caliberText(data) {
    var cat = state.category === 'all' ? '全部类别' : state.category;
    var r = data && data.coverage && data.coverage.radii;
    var rt = (r && r.policy === 'uniform') ? ('统一半径 ' + r.uniform + ' 米') : '按设施类型半径';
    return cat + ' · ' + rt + ' · 2025 年快照';
  }

  // 拉取覆盖分析，刷新 KPI、区县配色、盲区、热点与两张图表
  // 免费实例刚唤醒时 CPU 被限流，首帧分析可能远超 15 秒，这里放宽到 60 秒
  function loadAnalysis() {
    var q = new URLSearchParams({ category: state.category });
    if (state.radius) q.set('radius', state.radius);
    return api('/api/analysis?' + q.toString(), {}, 60000).then(function (data) {
      state.analysis = data;
      renderKpis(data);
      renderDistrictStyles(data);
      renderGaps(data.gaps);
      renderHotspots(data.hotspots);
      updateCharts(data);
      $('#caliber').textContent = caliberText(data);
      $('#kpiHotFoot').textContent = '占区内格网 ' + pct(data.hotspots.hot_cells / Math.max(1, (data.meta.cells_inside || 1)), 0);
      writeHash();
    });
  }

  // 拉取供需与达标率，刷新右侧达标率卡和图例（同样放宽到 60 秒）
  function loadSupply() {
    return api('/api/supply?walk=1000&target=0.8', {}, 60000).then(function (data) {
      state.supply = data;
      renderSupply(data);
      if (state.layers.supply && map) {
        layerDistrict.eachLayer(function (l) { l.setStyle(districtStyle(l.feature)); });
      }
    });
  }

  // 渲染 15 分钟步行达标率卡：全市一行 + 6 个区县按覆盖率降序
  function renderSupply(data) {
    var c = data.city;
    $('#supplyCity').innerHTML = '全市 <b>' + pct(c.pop_ratio, 1) + '</b> 人口在 1 km 步行圈内 · ' +
      '每万人 ' + c.per_wan + ' 处 · 缺口 ' + num(c.gap_pop, 1) + ' 万人';
    $('#supplyList').innerHTML = '<div class="supply-row supply-head"><span class="nm">区县</span>' +
      '<span></span><span class="pct">覆盖</span><span class="wan">处/万</span></div>' +
      data.districts.map(function (d) {
      return '<div class="supply-row" title="' + escapeHtml(d.name + ' · ' + d.tier + ' · 设施 ' + d.count + ' 处') + '">' +
        '<span class="nm">' + escapeHtml(d.name) + '</span>' +
        '<span class="track"><i style="width:' + Math.max(2, d.pop_ratio * 100) + '%;background:' + d.color + '"></i></span>' +
        '<span class="pct">' + pct(d.pop_ratio, 1) + '</span>' +
        '<span class="wan">' + d.per_wan.toFixed(1) + '</span></div>';
    }).join('');
  }

  // 顶部四个 KPI：面积覆盖率、人口覆盖率、盲区、热点格网
  function renderKpis(data) {
    var c = data.coverage;
    $('#kpiCoverage').textContent = pct(c.ratio);
    $('#kpiCoverageFoot').textContent = '覆盖 ' + num(c.covered_area) + ' / ' + num(c.total_area) + ' km²';
    $('#kpiPop').textContent = pct(c.pop_ratio);
    $('#kpiPopFoot').textContent = '覆盖 ' + num(c.covered_pop, 1) + ' 万人（总 ' + num(c.total_pop, 0) + ' 万）';
    $('#kpiGap').textContent = num(data.gaps.area) + ' km²';
    // 盲区连片数说明两件事：全图共多少片、图上标出的是面积最大的几片
    $('#kpiGapFoot').textContent = '占 ' + pct(data.gaps.percent) + ' · 前 ' +
      (data.gaps.patches ? data.gaps.patches.length : 8) + ' 片 / 共 ' + data.gaps.patch_count + ' 片';
    $('#kpiHot').textContent = data.hotspots.hot_cells;
  }

  // 缓存各区县覆盖率，作为区县图层默认着色依据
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

  // 格网类图层（盲区 / 热点）的不透明度随缩放自适应：
  // 概览时给足颜色强度，放大到街区尺度时几乎只剩格网描边，避免整屏糊成一片红/一片色
  function gridStyle() {
    var z = map ? map.getZoom() : 10;
    if (z <= 11) return { gapFill: 0.24, gapWeight: 0, hotFill: 0.55 };
    if (z <= 12.5) return { gapFill: 0.10, gapWeight: 0.3, hotFill: 0.4 };
    return { gapFill: 0.04, gapWeight: 0.7, hotFill: 0.28 };
  }

  // 按当前缩放重刷格网样式（缩放结束、重新分析后都会调用）
  function restyleGrids() {
    var g = gridStyle();
    if (groupGap) groupGap.eachLayer(function (l) {
      l.setStyle({ fillOpacity: g.gapFill, weight: g.gapWeight, opacity: 0.5 });
    });
    if (groupHot) groupHot.eachLayer(function (l) {
      l.setStyle({ fillOpacity: g.hotFill });
    });
  }

  // 渲染盲区格网（红色半透明），只画盲区，减少数据量
  function renderGaps(gaps) {
    groupGap.clearLayers();
    if (!gaps || !gaps.cells) return;
    var g = gridStyle();
    gaps.cells.forEach(function (c) {
      L.rectangle([[c.lat - 0.01, c.lon - 0.01], [c.lat + 0.01, c.lon + 0.01]], {
        pane: 'gap', color: '#d9534f', weight: g.gapWeight, opacity: 0.5,
        fillColor: '#d9534f', fillOpacity: g.gapFill, interactive: false
      }).addTo(groupGap);
    });
    if (state.layers.gaps && !map.hasLayer(groupGap)) groupGap.addTo(map);
  }

  var hotColors = { '热点': '#c0392b', '次热': '#e8834a', '次冷': '#7aa9d8', '冷点': '#3d6fa8' };

  // 渲染热点格网（五级色带），密度按分位数分级
  function renderHotspots(hot) {
    groupHot.clearLayers();
    if (!hot || !hot.cells) return;
    hot.cells.forEach(function (c) {
      L.rectangle([[c.lat - 0.005, c.lon - 0.005], [c.lat + 0.005, c.lon + 0.005]], {
        pane: 'hotspot', color: hotColors[c.level], weight: 0,
        fillColor: hotColors[c.level], fillOpacity: gridStyle().hotFill, interactive: false
      }).addTo(groupHot);
    });
    if (state.layers.hotspot && !map.hasLayer(groupHot)) groupHot.addTo(map);
  }

  /* ------------------------------ 图表 ------------------------------ */
  // 图表惰性初始化：ECharts 实例只建一次，切页签回来不会重复建
  function ensureCharts() {
    if (!charts.district) charts.district = echarts.init($('#chartDistrict'));
    if (!charts.timeline) charts.timeline = echarts.init($('#chartTimeline'));
  }

  // 刷新两张图：分区覆盖率条形图 + 半径敏感性双折线图（面积口径 / 人口口径）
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

    // 服务半径敏感性：横轴是统一半径（米），两条线分别看面积与人口覆盖率。
    // 用非均匀的半径档位作为类目轴，刻度上直接标米数，避免对数轴造成的误读。
    var sn = data.sensitivity || [];
    charts.timeline.setOption({
      grid: { left: 42, right: 16, top: 26, bottom: 20 },
      legend: { top: 0, right: 4, itemWidth: 10, itemHeight: 8, textStyle: { fontSize: 9, color: '#7a8899' } },
      tooltip: { trigger: 'axis', valueFormatter: function (v) { return v + '%'; } },
      xAxis: {
        type: 'category', data: sn.map(function (t) { return t.radius + 'm'; }),
        axisLabel: { fontSize: 9, color: '#9aa8ba' }, axisLine: { lineStyle: { color: '#e5ebf3' } },
        axisTick: { show: false }
      },
      yAxis: {
        type: 'value', max: 100, min: 0,
        axisLabel: { formatter: '{value}%', fontSize: 8, color: '#9aa8ba' },
        splitLine: { lineStyle: { color: '#f0f5fa' } }, axisLine: { show: false }, axisTick: { show: false }
      },
      series: [
        {
          name: '面积覆盖率', type: 'line', smooth: true,
          data: sn.map(function (t) { return +(t.ratio * 100).toFixed(1); }),
          symbol: 'circle', symbolSize: 5,
          lineStyle: { width: 2, color: '#14507d' }, itemStyle: { color: '#14507d' },
          areaStyle: { color: 'rgba(20,80,125,.07)' }
        },
        {
          name: '人口覆盖率', type: 'line', smooth: true,
          data: sn.map(function (t) { return +((t.pop_ratio || 0) * 100).toFixed(1); }),
          symbol: 'circle', symbolSize: 4,
          lineStyle: { width: 2, color: '#e0533d', type: 'dashed' }, itemStyle: { color: '#e0533d' }
        }
      ]
    }, true);
  }

  /* ------------------------------ AI 问答 ------------------------------ */
  // 追加一条对话气泡（user / ai）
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

  // 设置快捷提问按钮，点击即发送
  function loadChatSuggestions(items) {
    var wrap = $('#chatSuggest');
    wrap.innerHTML = items.map(function (q) {
      return '<button data-q="' + escapeHtml(q) + '">' + escapeHtml(q) + '</button>';
    }).join('');
    $$('button', wrap).forEach(function (btn) {
      btn.addEventListener('click', function () { sendChat(btn.getAttribute('data-q')); });
    });
  }

  // 发送提问：禁用发送键防重复提交，成功渲染回答 + 工具痕迹，失败给提示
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
      body: JSON.stringify({ question: text, category: state.category, radius: state.radius })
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
  // 显示当前模式：大模型在线（带模型名）或离线规则引擎，并说明降级原因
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

  // 把工具调用痕迹、token 消耗等元信息挂到回答下面，方便答辩时展示“真的调了模型”
  function appendMeta(el, html) {
    var extra = document.createElement('div');
    extra.className = 'msg-meta';
    extra.innerHTML = html;
    el.appendChild(extra);
  }

  /* ------------------------------ API 服务页 ------------------------------ */
  var wmsLayer = null;
  var WMS_ENDPOINT = 'https://ows.terrestris.de/osm/service';

  // 写 API 页的输出区
  function apiOut(id, html) { $('#' + id).innerHTML = html; }

  // 刷新外部 API / 大模型调用日志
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

  // 地址地理编码：调 Nominatim 代理，命中后地图定位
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

  // 路网可达：调 OSRM 代理算驾车距离与时间，并在地图上画路径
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

  // 读取 WMS GetCapabilities 并列出可用图层
  function wmsLoad() {
    apiOut('outWms', '正在读取 GetCapabilities…');
    api('/api/geo/wms').then(function (res) {
      apiOut('outWms', '服务：' + escapeHtml(res.service) + '，可用图层 ' + res.count + ' 个：<br>' +
        res.layers.slice(0, 5).map(function (l) { return '· ' + escapeHtml(l.name); }).join('<br>'));
      loadCalls();
    }).catch(function (err) { apiOut('outWms', '调用失败：' + escapeHtml(err.message)); loadCalls(); });
  }

  // 把 WMS 图层叠加到地图或从地图移除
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
  // 执行大模型返回的地图动作：切类别/改半径/定位区县/高亮设施，
  //  让“模型回答”和“地图变化”联动起来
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

  // 地图飞到指定区县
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
  // 生成六段式研判报告；失败时展示原因并允许重试，不留下空白面板
  function generateReport() {
    var body = $('#reportBody');
    var btn = $('#btnReport');
    btn.disabled = true;
    body.innerHTML = '<p class="placeholder">正在按六段式结构生成报告…</p>';
    switchTab('insight');
    // 手机上报告在右侧抽屉里，生成时自动把抽屉拉开
    if (isMobileView()) openSheet('right');
    var q = new URLSearchParams({ category: state.category });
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
  // 加载服务发布目录，并显示服务是否可用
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

  // 浏览器不给剪贴板权限时的兜底复制（临时 textarea + execCommand）
  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (e) { /* 忽略：剪贴板不可用时不影响主流程 */ }
    document.body.removeChild(ta);
  }

  /* ------------------------------ 标签页 ------------------------------ */
  // 右侧页签切换（研判 / 问答 / API / 服务发布）
  function switchTab(name) {
    $$('.tab').forEach(function (t) { t.classList.toggle('active', t.getAttribute('data-tab') === name); });
    $$('.tab-pane').forEach(function (p) { p.classList.add('hidden'); });
    var pane = $('#pane-' + name);
    if (pane) pane.classList.remove('hidden');
    if (name === 'insight') setTimeout(resizeCharts, 60);
    if (name === 'api') loadCalls();
  }

  // 窗口尺寸变化后重排图表，避免拉伸变形
  function resizeCharts() {
    Object.keys(charts).forEach(function (k) { if (charts[k]) charts[k].resize(); });
  }

  /* ------------------------------ 事件绑定 ------------------------------ */
  // 集中绑定所有控件事件：一处维护，避免事件散落在各渲染函数里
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
      // 与链接里的底图保持同步：进入时先把当前底图标亮
      btn.classList.toggle('active', btn.getAttribute('data-base') === state.basemap);
      btn.addEventListener('click', function () {
        $$('#segBasemap button').forEach(function (b) { b.classList.remove('active'); });
        btn.classList.add('active');
        state.basemap = btn.getAttribute('data-base');
        setBasemap(state.basemap);
      });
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
    $('#btnShare').addEventListener('click', shareView);

    /* 手机端：底部四个按钮切换抽屉；说明键直接弹帮助 */
    initMobileSheets();
    $$('.mob-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var name = btn.getAttribute('data-sheet');
        if (name === 'none') {
          $('#modalHelp').classList.remove('hidden');
          return;
        }
        toggleSheet(name);
      });
    });

    // 地址栏 hash 被外部改动（粘贴别人发的链接）时，界面跟着还原
    window.addEventListener('hashchange', function () {
      var raw = String(location.hash || '').replace(/^#/, '');
      if (raw === lastHash) return;
      lastHash = raw;
      applyHashToState(readHash());
      // 在已打开的页面里粘贴另一个人的链接：视野也要跟着跳，否则只换了筛选
      if (hashView.lat != null && map) {
        viewReady = false;
        map.setView([hashView.lat, hashView.lng], hashView.zoom, { animate: true });
        setTimeout(function () { viewReady = true; }, 800);
      }
      $('#selDistrict').value = state.district;
      $('#selLevel').value = state.level;
      $('#inpKeyword').value = state.keyword || '';
      $$('.chip').forEach(function (c) {
        c.classList.toggle('active', c.getAttribute('data-cat') === state.category);
      });
      $$('input[data-layer]').forEach(function (i) {
        i.checked = !!state.layers[i.getAttribute('data-layer')];
      });
      $$('#segBasemap button').forEach(function (b) {
        b.classList.toggle('active', b.getAttribute('data-base') === state.basemap);
      });
      syncRadiusControl();
      setBasemap(state.basemap);
      syncLayers();
      refreshAll();
    });

    $('#btnNearby').addEventListener('click', function () { locateNearby(); });
    $('#btnCloseNearby').addEventListener('click', function () {
      $('#nearbyPanel').classList.add('hidden');
      groupNearby.clearLayers();
    });

    $('#btnSiting').addEventListener('click', function () { runSiting(); });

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

  // 执行检索：重置到第 1 页并刷新结果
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
