(function () {
  "use strict";

  const POLL_INTERVAL_MS = 10000;
  const STREAM_RETRY_MS = 30000;

  const state = {
    plan: null,
    previousStops: new Map(),
    eventSource: null,
    pollTimer: null,
    streamRetryTimer: null,
    polling: false,
    addedIds: new Set(),
    removedIds: new Set(),
    map: null,
    layerGroup: null,
    pickMode: "none",
    baseLabel: "",
    selectedPlaces: [],
    baseMarker: null,
    pickMarkers: [],
  };

  const $ = (id) => document.getElementById(id);

  function setText(element, text) {
    if (element) element.textContent = text == null ? "" : String(text);
  }

  function escapeText(value) {
    return String(value == null ? "" : value);
  }

  function parseJsonResponse(response) {
    if (!response.ok) {
      return response.json().catch(() => ({ detail: response.statusText })).then((body) => {
        const detail = body && body.detail ? JSON.stringify(body.detail) : response.statusText;
        throw new Error(detail);
      });
    }
    return response.json();
  }

  function todayOffset(days) {
    const d = new Date();
    d.setDate(d.getDate() + days);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function initDates() {
    const start = $("start-date");
    const end = $("end-date");
    if (!start.value) start.value = todayOffset(1);
    if (!end.value) end.value = todayOffset(3);
    start.min = todayOffset(0);
    end.min = start.value;
    start.addEventListener("change", () => {
      if (end.value < start.value) end.value = start.value;
      end.min = start.value;
    });
  }

  function setLivePill(text, tone) {
    setText($("live-pill-text"), text);
    const dot = document.querySelector(".dot");
    dot.classList.toggle("live", tone === "live");
    dot.classList.toggle("warn", tone === "warn");
  }

  function setMapHint(text) {
    setText($("map-mode-hint"), text);
  }

  function setPickMode(mode) {
    state.pickMode = mode;
    $("pick-hotel-map").classList.toggle("active", mode === "hotel");
    $("pick-stop-map").classList.toggle("active", mode === "stop");
    if (mode === "hotel") setMapHint("Click the map to set your hotel/base location.");
    else if (mode === "stop") setMapHint("Click the map to add a stop. Click “Add from map” again to stop.");
    else setMapHint("Click “Pick on map” or “Add from map” to use the map.");
    if (state.map) state.map.getContainer().style.cursor = mode === "none" ? "" : "crosshair";
  }

  function initMap() {
    if (!window.L) {
      $("map-fallback").hidden = false;
      return;
    }
    try {
      state.map = window.L.map("map", { zoomControl: true }).setView([30.3165, 78.0322], 8);
      window.L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 18,
        attribution: "© OpenStreetMap contributors",
      }).on("tileerror", () => { $("map-fallback").hidden = false; }).addTo(state.map);
      state.layerGroup = window.L.layerGroup().addTo(state.map);
      if (window.SheikahRisk && typeof window.SheikahRisk.mount === "function") {
        try {
          window.SheikahRisk.mount(state.map, {});
        } catch (err) {
          console.warn("Risk layer could not mount", err);
        }
      }
      state.map.on("click", onMapClick);
      syncBaseMarker();
      renderSelectedPlaces();
    } catch (err) {
      state.map = null;
      $("map-fallback").hidden = false;
    }
  }

  function syncBaseMarker() {
    if (!state.map || !window.L) return;
    const lat = Number($("base-lat").value);
    const lon = Number($("base-lon").value);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
    const label = state.baseLabel || "Hotel / base";
    if (state.baseMarker) state.baseMarker.remove();
    state.baseMarker = window.L.marker([lat, lon], {
      title: label,
      icon: window.L.divIcon({
        className: "",
        iconSize: [18, 18],
        iconAnchor: [9, 9],
        html: '<span style="display:block;width:18px;height:18px;border-radius:50%;background:#245f52;border:3px solid #fff;box-shadow:0 2px 8px rgba(0,0,0,.35)"></span>',
      }),
    }).addTo(state.map).bindPopup(label);
    setText($("base-picked"), label + ` (${lat.toFixed(4)}, ${lon.toFixed(4)})`);
  }

  function clearPickMarkers() {
    state.pickMarkers.forEach((m) => m.remove());
    state.pickMarkers = [];
  }

  function renderSelectedPlaces() {
    const box = $("selected-places");
    box.replaceChildren();
    clearPickMarkers();
    state.selectedPlaces.forEach((place) => {
      const row = document.createElement("div");
      row.className = "place-pill";
      const left = document.createElement("div");
      const name = document.createElement("div");
      name.className = "place-pill-name";
      name.textContent = place.name;
      const meta = document.createElement("div");
      meta.className = "place-pill-meta";
      meta.textContent = `${place.sourceLabel || "Custom stop"} · ${Number(place.lat).toFixed(4)}, ${Number(place.lon).toFixed(4)}`;
      left.appendChild(name);
      left.appendChild(meta);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Remove";
      remove.addEventListener("click", () => {
        state.selectedPlaces = state.selectedPlaces.filter((p) => p.id !== place.id);
        renderSelectedPlaces();
      });
      row.appendChild(left);
      row.appendChild(remove);
      box.appendChild(row);

      if (state.map && window.L) {
        const marker = window.L.marker([place.lat, place.lon], {
          title: place.name,
          icon: window.L.divIcon({
            className: "",
            iconSize: [14, 14],
            iconAnchor: [7, 7],
            html: '<span style="display:block;width:14px;height:14px;border-radius:50%;background:#d97745;border:2px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,.3)"></span>',
          }),
        }).addTo(state.map).bindPopup(place.name);
        state.pickMarkers.push(marker);
      }
    });
  }

  async function createCustomPlace(name, lat, lon) {
    const response = await fetch("/places/custom", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, lat, lon, category: "attraction", visit_minutes: 60 }),
    });
    return parseJsonResponse(response);
  }

  async function onMapClick(event) {
    if (state.pickMode === "none") return;
    const lat = Number(event.latlng.lat);
    const lon = Number(event.latlng.lng);
    if (state.pickMode === "hotel") {
      state.baseLabel = `Pinned hotel (${lat.toFixed(4)}, ${lon.toFixed(4)})`;
      $("base-lat").value = lat.toFixed(4);
      $("base-lon").value = lon.toFixed(4);
      $("base-search").value = state.baseLabel;
      syncBaseMarker();
      setPickMode("none");
      return;
    }
    if (state.pickMode === "stop") {
      const name = `Map stop (${lat.toFixed(4)}, ${lon.toFixed(4)})`;
      try {
        const place = await createCustomPlace(name, lat, lon);
        addSelectedPlace({ ...place, sourceLabel: "Map pin" });
        setText($("form-status"), `Added stop: ${place.name}`);
      } catch (err) {
        setText($("form-status"), `Could not add map stop: ${err.message}`);
      }
    }
  }

  function addSelectedPlace(place) {
    const id = Number(place.id);
    if (state.selectedPlaces.some((p) => Number(p.id) === id)) return;
    state.selectedPlaces.push({
      id,
      name: place.name,
      lat: Number(place.lat),
      lon: Number(place.lon),
      sourceLabel: place.sourceLabel || (place.source === "user" ? "Custom" : "Place"),
    });
    renderSelectedPlaces();
  }

  function dayColor(index) {
    return ["#2a7a66", "#d97745", "#4f7ea8", "#8a6a9a", "#6b8f4a"][index % 5];
  }

  function markerIcon(status, number) {
    const colors = { open: "#1f8f5f", caution: "#d89a1d", blocked: "#d45454" };
    const color = colors[status] || "#2a7a66";
    const html = `<span style="display:grid;place-items:center;width:28px;height:28px;border-radius:50%;background:${color};color:#fff;font:700 12px 'DM Sans',system-ui;border:2px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,.35)">${Number(number)}</span>`;
    return window.L.divIcon({ html, className: "", iconSize: [28, 28], iconAnchor: [14, 14] });
  }

  function renderMap(plan) {
    if (!state.map || !state.layerGroup) return;
    const group = state.layerGroup;
    group.clearLayers();
    const bounds = [];
    (plan.legs || []).forEach((leg) => {
      const geometry = leg.geometry;
      if (!geometry || geometry.type !== "LineString") return;
      const latlngs = (geometry.coordinates || []).map(([lon, lat]) => [lat, lon]);
      if (latlngs.length >= 2) {
        window.L.polyline(latlngs, {
          color: dayColor(Number(leg.day_index) || 0),
          weight: 4,
          opacity: 0.85,
        }).addTo(group);
        latlngs.forEach((point) => bounds.push(point));
      }
    });
    (plan.stops || []).forEach((stop) => {
      const point = [stop.lat, stop.lon];
      bounds.push(point);
      const marker = window.L.marker(point, {
        icon: markerIcon(stop.status, Number(stop.seq) + 1),
        title: stop.name,
      }).addTo(group);
      const popup = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = stop.name;
      popup.appendChild(title);
      const meta = document.createElement("div");
      meta.textContent = `${stop.status} · arrives ${String(stop.arrive_ts).replace("T", " ")}`;
      popup.appendChild(meta);
      (stop.reasons || []).forEach((reason) => {
        const line = document.createElement("div");
        line.textContent = reason;
        popup.appendChild(line);
      });
      marker.bindPopup(popup);
    });
    bounds.push([plan.base_lat, plan.base_lon]);
    try {
      state.map.fitBounds(bounds, { padding: [30, 30], maxZoom: 13 });
    } catch (err) {
      console.warn("fitBounds failed", err);
    }
  }

  function makeChip(status) {
    const chip = document.createElement("span");
    const normalized = status || "open";
    chip.className = `chip ${normalized}`;
    chip.textContent = normalized;
    return chip;
  }

  function formatTime(value) {
    if (!value) return "";
    return String(value).replace("T", " ").slice(0, 16);
  }
  function renderItinerary(plan) {
    const list = $("itinerary-list");
    const summary = $("plan-summary");
    const notIncluded = $("not-included");
    list.replaceChildren();
    summary.replaceChildren();
    notIncluded.replaceChildren();

    const mode = (plan.transport_mode || "car").toLowerCase();
    const modeLabel = { car: "Car", van: "Van", bus: "Bus", bike: "Bike", scooter: "Scooter" }[mode] || mode;
    const summaryLine = document.createElement("div");
    summaryLine.textContent = `Trip #${plan.id} · v${plan.version} · ${modeLabel} · ${plan.pace} pace · ${plan.routing_estimated ? "estimated travel times" : "live routing"}`;
    summary.appendChild(summaryLine);

    const grouped = new Map();
    (plan.stops || []).forEach((stop) => {
      const day = Number(stop.day_index) || 0;
      if (!grouped.has(day)) grouped.set(day, []);
      grouped.get(day).push(stop);
    });
    if (!grouped.size) {
      const empty = document.createElement("p");
      empty.textContent = "No safe stops are scheduled for this trip.";
      list.appendChild(empty);
    }
    Array.from(grouped.keys()).sort((a, b) => a - b).forEach((day) => {
      const card = document.createElement("section");
      card.className = "day-card";
      const heading = document.createElement("h3");
      heading.textContent = `Day ${day + 1}`;
      card.appendChild(heading);
      grouped.get(day).sort((a, b) => Number(a.seq) - Number(b.seq)).forEach((stop) => {
        const row = document.createElement("article");
        row.className = "stop-card";
        row.dataset.placeId = String(stop.place_id);
        if (state.addedIds.has(Number(stop.place_id))) row.classList.add("added-highlight");
        if (stop.frozen) row.classList.add("frozen");
        const num = document.createElement("span");
        num.className = "stop-num";
        num.textContent = String(Number(stop.seq) + 1);
        row.appendChild(num);
        const body = document.createElement("div");
        body.className = "stop-body";
        const head = document.createElement("div");
        const name = document.createElement("span");
        name.className = "stop-name";
        name.textContent = stop.name;
        head.appendChild(name);
        head.appendChild(document.createTextNode(" "));
        head.appendChild(makeChip(stop.status));
        body.appendChild(head);
        const meta = document.createElement("div");
        meta.className = "stop-meta";
        meta.textContent = `${formatTime(stop.arrive_ts)} – ${formatTime(stop.depart_ts)} · ${stop.category}${stop.frozen ? " · frozen" : ""}`;
        body.appendChild(meta);
        if (stop.reasons && stop.reasons.length) {
          const reasons = document.createElement("ul");
          reasons.className = "reasons";
          stop.reasons.forEach((reason) => {
            const item = document.createElement("li");
            item.textContent = reason;
            reasons.appendChild(item);
          });
          body.appendChild(reasons);
        }
        row.appendChild(body);
        card.appendChild(row);
      });
      list.appendChild(card);
    });

    const excluded = plan.not_included || [];
    const notices = plan.notices || [];
    if (excluded.length || notices.length) {
      const heading = document.createElement("h3");
      heading.textContent = "Not included";
      notIncluded.appendChild(heading);
      const ul = document.createElement("ul");
      excluded.forEach((entry) => {
        const li = document.createElement("li");
        li.textContent = `${entry.name || "Place"}: ${entry.reason}`;
        ul.appendChild(li);
      });
      notices.forEach((notice) => {
        const li = document.createElement("li");
        li.textContent = notice;
        ul.appendChild(li);
      });
      notIncluded.appendChild(ul);
    }
    renderHighlights(plan);
    renderMap(plan);
  }

  function renderHighlights(plan) {
    const box = $("change-highlights");
    box.replaceChildren();
    if (!state.addedIds.size && !state.removedIds.size) return;
    const names = new Map((plan.stops || []).map((s) => [Number(s.place_id), s.name]));
    if (state.addedIds.size) {
      const line = document.createElement("div");
      line.className = "added";
      const namesText = Array.from(state.addedIds).map((id) => names.get(id) || `#${id}`).join(", ");
      line.textContent = `Added: ${namesText}`;
      box.appendChild(line);
    }
    if (state.removedIds.size) {
      const line = document.createElement("div");
      line.className = "removed";
      const namesText = Array.from(state.removedIds).map((id) => {
        const previous = state.previousStops.get(id);
        return previous ? previous.name : `#${id}`;
      }).join(", ");
      line.textContent = `Removed: ${namesText}`;
      box.appendChild(line);
    }
  }

  function showBanner(message, danger) {
    const banner = $("live-banner");
    banner.hidden = false;
    banner.classList.toggle("danger", Boolean(danger));
    banner.textContent = message || "Plan updated";
    setLivePill(danger ? "Attention" : "Updated", danger ? "warn" : "live");
  }

  function clearBanner() {
    const banner = $("live-banner");
    banner.hidden = true;
    banner.textContent = "";
    banner.classList.remove("danger");
  }

  function storeStopNames(plan) {
    const map = new Map();
    (plan.stops || []).forEach((stop) => map.set(Number(stop.place_id), stop));
    state.previousStops = map;
  }

  async function fetchPlan(id) {
    const response = await fetch(`/itineraries/${id}`);
    return parseJsonResponse(response);
  }

  function applyFetchedPlan(plan, options) {
    const opts = options || {};
    if (opts.addedIds) state.addedIds = new Set(opts.addedIds.map(Number));
    if (opts.removedIds) state.removedIds = new Set(opts.removedIds.map(Number));
    if (opts.clearHighlights) {
      state.addedIds = new Set();
      state.removedIds = new Set();
    }
    renderItinerary(plan);
    storeStopNames(plan);
    state.plan = plan;
  }

  async function refreshFromEvent(addedIds, removedIds, reason, danger) {
    if (!state.plan) return;
    let plan;
    try {
      plan = await fetchPlan(state.plan.id);
    } catch (err) {
      showBanner(`Could not refresh plan: ${err.message}`, true);
      return;
    }
    applyFetchedPlan(plan, { addedIds, removedIds });
    if (danger) showBanner(reason, true);
    else showBanner(reason, false);
    await loadHistory(plan.id);
  }

  function closeStream() {
    if (state.eventSource) {
      try { state.eventSource.close(); } catch (err) { /* ignore */ }
      state.eventSource = null;
    }
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    if (state.streamRetryTimer) {
      clearTimeout(state.streamRetryTimer);
      state.streamRetryTimer = null;
    }
    state.polling = false;
  }

  async function pollOnce(id) {
    if (!state.plan || state.plan.id !== id) return;
    const previousVersion = state.plan.version;
    let plan;
    try {
      plan = await fetchPlan(id);
    } catch (err) {
      return;
    }
    if (plan.version === previousVersion) return;
    const before = state.previousStops;
    const after = new Map((plan.stops || []).map((s) => [Number(s.place_id), s]));
    const added = [];
    const removed = [];
    after.forEach((_, pid) => { if (!before.has(pid)) added.push(pid); });
    before.forEach((_, pid) => { if (!after.has(pid)) removed.push(pid); });
    applyFetchedPlan(plan, { addedIds: added, removedIds: removed });
    showBanner(`Plan updated to version ${plan.version}`, false);
    await loadHistory(id);
  }

  function startPolling(id) {
    if (state.polling) return;
    state.polling = true;
    pollOnce(id);
    state.pollTimer = setInterval(() => { pollOnce(id); }, POLL_INTERVAL_MS);
    state.streamRetryTimer = setTimeout(() => {
      if (state.plan && state.plan.id === id) openStream(id);
    }, STREAM_RETRY_MS);
  }

  function handleEventFrame(event, onData) {
    try {
      onData(JSON.parse(event.data));
    } catch (err) {
      console.warn("Bad SSE payload", err);
    }
  }

  function openStream(id) {
    closeStream();
    if (!window.EventSource) {
      startPolling(id);
      return;
    }
    const source = new EventSource(`/itineraries/${id}/stream`);
    state.eventSource = source;
    source.onopen = () => {
      if (state.eventSource !== source) return;
      stopPolling();
      setLivePill("Live updates on", "live");
    };
    source.addEventListener("plan_updated", (event) => {
      if (state.eventSource !== source) return;
      handleEventFrame(event, (payload) => {
        refreshFromEvent(
          payload.added_place_ids || [],
          payload.removed_place_ids || [],
          payload.reason || "Plan updated",
          false
        );
      });
    });
    source.addEventListener("risk_changed", (event) => {
      if (state.eventSource !== source) return;
      handleEventFrame(event, async (payload) => {
        const tokens = [];
        Object.values(payload.reasons || {}).forEach((list) => {
          (list || []).forEach((reason) => tokens.push(reason));
        });
        const message = tokens.length
          ? `Risk changed: ${tokens.join("; ")}`
          : "Risk conditions changed; checking your plan.";
        showBanner(message, false);
        refreshFromEvent([], [], message, false);
      });
    });
    source.addEventListener("no_safe_plan", (event) => {
      if (state.eventSource !== source) return;
      handleEventFrame(event, (payload) => {
        refreshFromEvent(
          [],
          [],
          `No safe plan: hold position or shelter. ${payload.reason || ""}`.trim(),
          true
        );
      });
    });
    source.onerror = () => {
      if (state.eventSource !== source) return;
      closeStream();
      startPolling(id);
    };
  }

  async function loadHistory(id) {
    if (!id) return;
    const list = $("history-list");
    let events;
    try {
      const response = await fetch(`/itineraries/${id}/events`);
      events = await parseJsonResponse(response);
    } catch (err) {
      return;
    }
    list.replaceChildren();
    (events || []).slice().reverse().forEach((event) => {
      const item = document.createElement("li");
      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = `${formatTime(event.ts)} · ${event.trigger}`;
      item.appendChild(meta);
      const reason = document.createElement("div");
      reason.className = "reason";
      reason.textContent = event.reason || "Plan changed";
      item.appendChild(reason);
      list.appendChild(item);
    });
  }

  function setHistoryOpen(open) {
    const drawer = $("history-drawer");
    drawer.hidden = !open;
    $("history-toggle").setAttribute("aria-expanded", String(open));
    if (open && state.plan) loadHistory(state.plan.id);
  }
  function isoLocal(value) {
    if (!value) return "";
    return value.length === 16 ? `${value}:00` : value;
  }

  async function runHotelSearch(query) {
    const list = $("geocode-results");
    list.replaceChildren();
    if (!query || query.trim().length < 2) return;
    let results = [];
    try {
      const response = await fetch(`/geocode?q=${encodeURIComponent(query.trim())}`);
      const doc = await parseJsonResponse(response);
      results = Array.isArray(doc) ? doc : (doc.results || []);
    } catch (err) {
      return;
    }
    results.slice(0, 6).forEach((result) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("role", "option");
      button.textContent = `${result.name}${result.admin1 ? " · " + result.admin1 : ""}`;
      button.addEventListener("click", () => {
        $("base-lat").value = Number(result.lat).toFixed(4);
        $("base-lon").value = Number(result.lon).toFixed(4);
        state.baseLabel = result.name;
        $("base-search").value = result.name;
        syncBaseMarker();
        list.replaceChildren();
        if (state.map) state.map.setView([Number(result.lat), Number(result.lon)], 12);
      });
      li.appendChild(button);
      list.appendChild(li);
    });
  }

  async function runPlaceSearch(query) {
    const list = $("place-results");
    list.replaceChildren();
    if (!query || query.trim().length < 2) return;
    let results = [];
    try {
      const response = await fetch(`/geocode?q=${encodeURIComponent(query.trim())}`);
      const doc = await parseJsonResponse(response);
      results = Array.isArray(doc) ? doc : (doc.results || []);
    } catch (err) {
      return;
    }
    results.slice(0, 6).forEach((result) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("role", "option");
      button.textContent = `${result.name}${result.admin1 ? " · " + result.admin1 : ""}`;
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          const place = await createCustomPlace(result.name, Number(result.lat), Number(result.lon));
          addSelectedPlace({ ...place, sourceLabel: "Search" });
          $("place-search").value = "";
          list.replaceChildren();
          setText($("form-status"), `Added stop: ${place.name}`);
          if (state.map) state.map.panTo([Number(result.lat), Number(result.lon)]);
        } catch (err) {
          setText($("form-status"), `Could not add stop: ${err.message}`);
        } finally {
          button.disabled = false;
        }
      });
      li.appendChild(button);
      list.appendChild(li);
    });
  }

  function selectedTransportMode() {
    const checked = document.querySelector('input[name="transport-mode"]:checked');
    return checked ? checked.value : "car";
  }

  async function submitTrip(event) {
    event.preventDefault();
    const button = $("plan-button");
    const status = $("form-status");
    button.disabled = true;
    setText(status, "Planning your trip…");
    setLivePill("Planning…", "live");
    const interests = Array.from(document.querySelectorAll('input[name="interest"]:checked')).map((el) => el.value);
    const dailyStart = $("daily-start").value || "09:00";
    const dailyEnd = $("daily-end").value || "19:00";
    const startDate = $("start-date").value;
    const endDate = $("end-date").value;
    if (!startDate || !endDate) {
      setText(status, "Pick a start and end date.");
      button.disabled = false;
      return;
    }
    if (endDate < startDate) {
      setText(status, "End date must be on or after start date.");
      button.disabled = false;
      return;
    }
    const payload = {
      base_lat: Number($("base-lat").value),
      base_lon: Number($("base-lon").value),
      start_ts: isoLocal(`${startDate}T${dailyStart}`),
      end_ts: isoLocal(`${endDate}T${dailyEnd}`),
      interests,
      pace: $("pace").value,
      must_visit_ids: state.selectedPlaces.map((p) => Number(p.id)),
      max_daily_drive_seconds: Math.round(Number($("max-drive").value) * 60),
      daily_start: dailyStart,
      daily_end: dailyEnd,
      transport_mode: selectedTransportMode(),
    };
    try {
      const response = await fetch("/itineraries", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const plan = await parseJsonResponse(response);
      closeStream();
      stopPolling();
      clearBanner();
      state.addedIds = new Set();
      state.removedIds = new Set();
      applyFetchedPlan(plan, { clearHighlights: true });
      setText(status, `Plan ready · ${plan.stops.length} stops`);
      setLivePill("Plan ready", "live");
      openStream(plan.id);
      await loadHistory(plan.id);
    } catch (err) {
      setText(status, `Could not plan trip: ${err.message}`);
      setLivePill("Needs attention", "warn");
    } finally {
      button.disabled = false;
    }
  }

  function init() {
    initDates();
    initMap();
    const hotelSearch = $("base-search");
    let hotelTimer = null;
    hotelSearch.addEventListener("input", () => {
      clearTimeout(hotelTimer);
      hotelTimer = setTimeout(() => runHotelSearch(hotelSearch.value), 250);
    });
    const placeSearch = $("place-search");
    let placeTimer = null;
    placeSearch.addEventListener("input", () => {
      clearTimeout(placeTimer);
      placeTimer = setTimeout(() => runPlaceSearch(placeSearch.value), 250);
    });
    $("pick-hotel-map").addEventListener("click", () => setPickMode(state.pickMode === "hotel" ? "none" : "hotel"));
    $("pick-stop-map").addEventListener("click", () => setPickMode(state.pickMode === "stop" ? "none" : "stop"));
    $("trip-form").addEventListener("submit", submitTrip);
    $("history-toggle").addEventListener("click", () => setHistoryOpen($("history-drawer").hidden));
    $("history-close").addEventListener("click", () => setHistoryOpen(false));
    state.baseLabel = "Default base: Dehradun";
    syncBaseMarker();
    setPickMode("none");
    window.SheikahUI = {
      state,
      pollOnce,
      startPolling,
      openStream,
      applyFetchedPlan,
      POLL_INTERVAL_MS,
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
