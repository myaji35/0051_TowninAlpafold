function createNationwideMap() {
  const korea = [[124.5, 32.95], [132.05, 38.72]];
  const mapContainer = $("nationwide-map");
  const province = $("map-province"), district = $("map-district");
  const layerNames = ["coverage", "trades", "lodging", "dongs", "lodging-points"];
  const presets = JSON.parse($("map-preset-data").textContent).map(item => ({...item, type:"예시 물건"}));
  let map, summary, cases = [], properties = [], markers = [];
  let started = false, ready = false, libraryReady = false, lodgingController;

  $("map-filters").open = !matchMedia("(max-width: 540px)").matches;

  function selectedDistricts() {
    return (summary?.districts || []).filter(row =>
      (!province.value || row.province === province.value) &&
      (!district.value || row.code === district.value));
  }

  function fillOptions(select, entries) {
    select.replaceChildren(select.options[0], ...entries.map(([value, label, missing]) => {
      const option = new Option(label, value);
      if (missing) option.style.color = "var(--muted)";
      return option;
    }));
  }

  function refreshDistricts() {
    const rows = (summary?.districts || []).filter(row => !province.value || row.province === province.value);
    fillOptions(district, rows.map(row => {
      const missing = row.trade_count == null && row.store_count == null;
      const name = province.value ? row.district || row.province : districtName(row);
      return [row.code, name + (missing ? " · 미수집" : ""), missing];
    }));
  }

  function districtName(row) {
    return [row.province, row.district].filter(Boolean).join(" ");
  }

  function moveTo(rows) {
    if (!map) return;
    const bounds = new maplibregl.LngLatBounds();
    rows.forEach(row => {
      if (row.bounds) bounds.extend(row.bounds);
      else if (row.lat != null) bounds.extend([row.lon, row.lat]);
    });
    map.fitBounds(bounds.isEmpty() ? korea : bounds, {padding:30, maxZoom:12});
  }

  function renderRanks(rows) {
    if (!summary) return;
    const key = $("map-sort").value;
    const collected = rows.filter(row => row[key] != null).sort((a, b) => b[key] - a[key]).slice(0, 12);
    const date = field => rows.map(row => row[field]).filter(Boolean).sort().at(-1) || "미수집";
    $("map-reference-date").textContent =
      "최근 자료 기준일 · 실거래 " + date("trade_date") + " · 상가 " + date("store_date");
    const listed = collected.length ? collected : rows.length === 1 ? rows : [];
    $("map-ranks").replaceChildren(...listed.map(row => {
      const item = node("li");
      const card = button(districtName(row), () => {
        moveTo([row]);
        mapContainer.scrollIntoView({block:"nearest"});
      });
      const price = row.median_price_per_pyeong == null ? "미확인" : amount(row.median_price_per_pyeong);
      const count = (value, unit) => value == null ? "미수집" : num(value) + unit;
      if (row[key] == null) card.classList.add("map-missing");
      card.append(node("small", "숙박 " + count(row.lodging_count, "곳") + " · 거래 " + count(row.trade_count, "건"), "muted"),
        node("small", "중위 토지 평당가 " + price + " · 상가 " + count(row.store_count, "곳"), "muted"));
      item.append(card);
      return item;
    }));
    if (!listed.length) $("map-ranks").append(node("li", "선택한 지역과 지표에 수집된 자료가 없습니다.", "muted"));
  }

  function features(rows) {
    return {type:"FeatureCollection", features:rows.filter(row => row.lat != null && row.lon != null).map(row => ({
      type:"Feature", geometry:{type:"Point", coordinates:[row.lon, row.lat]}, properties:row
    }))};
  }

  function setData(layer, rows) {
    map.getSource(layer).setData(features(rows));
  }

  function refreshLayers() {
    const rows = selectedDistricts();
    const codes = new Set(rows.map(row => row.code));
    renderRanks(rows);
    if (!ready) return;
    const tradesOn = $("map-show-trades").checked;
    const lodgingOn = $("map-show-lodging").checked;
    setData("coverage", rows.filter(row => row.trade_count == null && row.store_count == null));
    setData("trades", tradesOn ? rows.filter(row => row.trade_count > 0) : []);
    setData("lodging", lodgingOn ? rows.filter(row => row.lodging_count > 0) : []);
    setData("dongs", lodgingOn ? (summary?.lodging_dongs || []).filter(row => codes.has(row.code)) : []);
    refreshMarkers();
    refreshLodging();
  }

  async function refreshLodging() {
    lodgingController?.abort();
    if (!ready) return;
    setData("lodging-points", []);
    status("map-lodging-status", "");
    if ($("map-panel").hidden || !$("map-show-lodging").checked || map.getZoom() < 13) return;
    let bounds = map.getBounds().toArray().flat();
    if (bounds[2] <= -180 || bounds[0] >= 180) return;
    bounds = bounds.map((value, i) => Math.min(i % 2 ? 90 : 180, Math.max(i % 2 ? -90 : -180, value)));
    if (district.value || province.value) {
      const areas = selectedDistricts().map(row => row.bounds).filter(Boolean);
      if (areas.length) {
        bounds = [
          Math.max(bounds[0], Math.min(...areas.map(box => box[0]))),
          Math.max(bounds[1], Math.min(...areas.map(box => box[1]))),
          Math.min(bounds[2], Math.max(...areas.map(box => box[2]))),
          Math.min(bounds[3], Math.max(...areas.map(box => box[3])))
        ];
      }
    }
    if (bounds[0] >= bounds[2] || bounds[1] >= bounds[3]) return;
    const controller = new AbortController();
    lodgingController = controller;
    try {
      const data = await request("/api/map/lodging?" + new URLSearchParams({bbox:bounds.join(",")}),
        {signal:controller.signal});
      if (controller.signal.aborted) return;
      setData("lodging-points", data.points);
      status("map-lodging-status", data.truncated ? "숙박업소 최대 2,000곳 표시 중 · 지도를 확대해 주세요." : "");
    } catch (error) {
      if (!controller.signal.aborted) reportError("map-lodging-status", error);
    }
  }

  async function openProperty(item) {
    activateTab($("business-tab"));
    if (matchMedia("(max-width: 540px)").matches) $("business-tab").scrollIntoView({block:"nearest"});
    if (item.record) return openSaved(item.record);
    if (item.type === "예시 물건") return loadPreset(item.id);
    const version = ++loadVersion;
    status("register-status", "의뢰 물건을 불러오는 중입니다.");
    try {
      const data = await request("/api/admin/map/cases/" + encodeURIComponent(item.id));
      if (version !== loadVersion) return;
      selected = null;
      install(data);
      showSaved();
    } catch (error) {
      if (version === loadVersion) reportError("register-status", error);
    }
  }

  function refreshMarkers() {
    markers.forEach(marker => marker.remove());
    markers = [];
    if (!ready || !$("map-show-properties").checked) return;
    const codes = new Set(selectedDistricts().map(row => row.code));
    const grouped = new Map();
    for (const item of properties) {
      if (item.lat == null || item.lon == null) continue;
      if ((province.value || district.value) && !codes.has(item.code)) continue;
      const key = item.lon + "," + item.lat;
      if (!grouped.has(key)) grouped.set(key, []);
      grouped.get(key).push(item);
    }
    for (const group of grouped.values()) {
      const point = [group[0].lon, group[0].lat];
      const pin = button(group.length > 1 ? String(group.length) : "⌂", event => {
        event.stopPropagation();
        if (group.length === 1) return openProperty(group[0]);
        const choices = node("div", null, "map-popup");
        choices.append(node("strong", "이 위치의 물건"));
        group.forEach(item => choices.append(button(item.type + " · " + item.name, () => {
          popup.remove();
          openProperty(item);
        })));
        const popup = new maplibregl.Popup({closeButton:true}).setLngLat(point).setDOMContent(choices).addTo(map);
      });
      pin.className = "map-pin";
      pin.setAttribute("aria-label", group.length > 1 ? group[0].address + " · 물건 " + group.length + "건" :
        group[0].type + " · " + group[0].name);
      pin.title = pin.getAttribute("aria-label");
      markers.push(new maplibregl.Marker({element:pin}).setLngLat(point).addTo(map));
    }
  }

  function refreshProperties() {
    const saved = records.filter(record => record?.property?.site).map(record => {
      const site = record.property.site;
      const match = summary?.districts.filter(row => row.district && site.address?.includes(row.district));
      const rawCode = String(site.lawd_cd || site.pnu || "").slice(0, 5);
      const code = summary?.districts.some(row => row.code === rawCode) ? rawCode :
        match?.find(row => site.address.startsWith(row.province.slice(0, 2)))?.code ||
        (match?.length === 1 ? match[0].code : rawCode);
      return {record, type:"내 물건", name:record.property.meta.scenario || record.name || site.address,
        address:site.address, lat:site.latitude, lon:site.longitude, code};
    });
    properties = [...saved, ...presets, ...cases];
    $("map-property-options").replaceChildren(...properties.map(item =>
      new Option(item.type + " · " + item.address, item.name)));
    refreshMarkers();
  }

  function addCircle(id, options, paint) {
    map.addLayer({id, type:"circle", source:id, ...options, paint:{
      "circle-stroke-width":1, "circle-stroke-color":"white", ...paint
    }});
  }

  function buildLayers() {
    layerNames.forEach(id => map.addSource(id, {type:"geojson", data:features([])}));
    const css = getComputedStyle($("map-panel"));
    const color = name => css.getPropertyValue("--map-" + name).trim();
    const radius = (field, scale, max) => ["min", max, ["+", 3, ["*", scale, ["sqrt", ["get", field]]]]];
    addCircle("coverage", {}, {"circle-color":color("uncollected"), "circle-radius":3, "circle-opacity":0.65});
    addCircle("trades", {}, {"circle-radius":radius("trade_count", 0.95, 22), "circle-opacity":0.88,
      "circle-color":["interpolate", ["linear"], ["coalesce", ["get", "median_price_per_pyeong"], 0],
        0, "#a4bee9", 15000000, color("trade"), 80000000, "#142f69"]});
    addCircle("lodging", {maxzoom:11}, {"circle-radius":radius("lodging_count", 0.8, 20),
      "circle-color":color("lodging"), "circle-opacity":0.78, "circle-translate":[9, 8]});
    addCircle("dongs", {minzoom:11, maxzoom:13}, {"circle-radius":radius("count", 1.1, 16),
      "circle-color":color("lodging"), "circle-opacity":0.88});
    map.addLayer({id:"dong-labels", type:"symbol", source:"dongs", minzoom:11, maxzoom:13,
      layout:{"text-field":["concat", ["get", "name"], " ", ["to-string", ["get", "count"]]],
        "text-font":["Noto Sans Regular"], "text-size":12, "text-offset":[0, 1.6]},
      paint:{"text-color":"#125b4c", "text-halo-color":"white", "text-halo-width":2}});
    addCircle("lodging-points", {minzoom:13}, {"circle-color":color("lodging"), "circle-radius":4});
    map.on("click", event => {
      const feature = map.queryRenderedFeatures(event.point, {layers:layerNames})[0];
      if (!feature) return;
      const row = feature.properties;
      const detail = node("div", null, "map-popup");
      const heading = row.name || districtName(row);
      detail.append(node("strong", heading));
      if (feature.layer.id === "trades") {
        detail.append(node("p", "통째 거래 " + num(row.trade_count) + "건 · 중위 토지 평당가 " + amount(row.median_price_per_pyeong)));
      } else if (feature.layer.id === "coverage") {
        detail.append(node("p", "자료 미수집"));
      } else if (feature.layer.id !== "lodging-points") {
        detail.append(node("p", "숙박업소 " + num(row.count ?? row.lodging_count) + "곳"));
      }
      new maplibregl.Popup().setLngLat(feature.geometry.coordinates).setDOMContent(detail).addTo(map);
    });
    ready = true;
    refreshLayers();
  }

  function initMap() {
    try {
      map = new maplibregl.Map({container:mapContainer, bounds:korea, fitBoundsOptions:{padding:24},
        style:"https://tiles.openfreemap.org/styles/liberty", renderWorldCopies:false, scrollZoom:false,
        locale:{"NavigationControl.ZoomIn":"확대", "NavigationControl.ZoomOut":"축소",
          "NavigationControl.ResetBearing":"북쪽으로 회전", "Map.Title":"지도",
          "AttributionControl.ToggleAttribution":"지도 출처 보기", "Popup.Close":"닫기"}});
      map.addControl(new maplibregl.NavigationControl({showCompass:false}), "top-right");
      map.once("style.load", () => {
        status("map-basemap-status", "");
        buildLayers();
        if (province.value || district.value) moveTo(selectedDistricts());
      });
      map.on("error", () => {
        if (!ready) status("map-basemap-status", "지도 배경을 불러오지 못했습니다.", true);
      });
      map.on("moveend", refreshLodging);
    } catch {
      status("map-basemap-status", "지도를 표시할 수 없습니다. 아래 목록을 이용해 주세요.", true);
    }
  }

  function show() {
    if (started) {
      if (libraryReady && !map) initMap();
      requestAnimationFrame(() => {
        map?.resize();
        refreshLodging();
      });
      return;
    }
    started = true;
    refreshProperties();
    const progress = $("map-progress");
    progress.hidden = false;
    const startedAt = performance.now();
    function showProgress() {
      const remaining = 20 - Math.floor((performance.now() - startedAt) / 1000);
      status("map-loading-status", remaining > 0 ? "전국 자료 준비 중 · 약 " + remaining + "초" : "전국 자료 준비 중");
    }
    showProgress();
    const progressTimer = setInterval(showProgress, 1000);
    request("/api/map/summary").then(data => {
      summary = data;
      fillOptions(province, [...new Set(summary.districts.map(row => row.province))].map(name => [name, name]));
      refreshDistricts();
      refreshProperties();
      refreshLayers();
    }).catch(error => reportError("map-status", error)).finally(() => {
      clearInterval(progressTimer);
      status("map-loading-status", "");
      progress.hidden = true;
    });
    if ($("send-case")) request("/api/admin/map/cases").then(data => {
      cases = data.cases.map(item => ({...item, type:"의뢰 물건"}));
      refreshProperties();
    }).catch(error => reportError("register-status", error));
    const script = node("script");
    script.src = "https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js";
    script.onload = () => {
      libraryReady = true;
      if (!$("map-panel").hidden) initMap();
    };
    script.onerror = () => status("map-basemap-status", "지도 배경을 불러오지 못했습니다. 아래 목록을 이용해 주세요.", true);
    document.head.append(script);
  }

  province.onchange = () => {
    refreshDistricts();
    district.value = "";
    refreshLayers();
    moveTo(province.value ? selectedDistricts() : []);
  };
  district.onchange = () => {
    refreshLayers();
    moveTo(province.value || district.value ? selectedDistricts() : []);
  };
  $("map-sort").onchange = () => renderRanks(selectedDistricts());
  ["properties", "trades", "lodging"].forEach(name => {
    $("map-show-" + name).onchange = refreshLayers;
  });
  $("map-search-form").onsubmit = event => {
    event.preventDefault();
    const query = $("map-search").value.trim();
    if (!query) return;
    const normalized = query.toLocaleLowerCase("ko");
    const codes = new Set(selectedDistricts().map(row => row.code));
    const scoped = properties.filter(item => (!province.value && !district.value) || codes.has(item.code));
    const name = item => String(item.name || "").toLocaleLowerCase("ko");
    const exact = scoped.find(item => name(item) === normalized);
    const matches = scoped.filter(item => name(item).includes(normalized));
    if (exact || matches.length === 1) return openProperty(exact || matches[0]);
    if (matches.length > 1) {
      status("map-status", "일치하는 물건이 여러 건입니다. 목록에서 물건 이름을 선택해 주세요.");
      return;
    }
    status("map-status", "");
    $("address").value = query;
    $("address").dispatchEvent(new Event("input"));
    activateTab($("business-tab"));
    $("autofill").click();
  };
  return {show, refreshProperties};
}
