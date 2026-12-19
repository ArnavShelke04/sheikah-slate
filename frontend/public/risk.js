(function () {
  "use strict";

  const LEVEL_COLORS = {
    0: "#22c55e", // green
    1: "#eab308", // yellow
    2: "#f97316", // orange
    3: "#ef4444", // red
  };

  const HAZARDS = [
    "landslide",
    "hail",
    "snow_blockage",
    "blizzard",
    "flood",
    "heavy_rain",
    "thunderstorm",
    "heat",
    "fog",
    "other",
  ];

  const state = {
    map: null,
    layer: null,
    districts: [],
    legendControl: null,
    demoControl: null,
  };

  function styleFeature(feature) {
    const props = (feature && feature.properties) || {};
    const level = Number(props.level || 0);
    const color = LEVEL_COLORS[level] || LEVEL_COLORS[0];
    return {
      color,
      weight: 1.5,
      opacity: 0.85,
      fillColor: color,
      fillOpacity: level === 0 ? 0.12 : 0.3,
    };
  }

  function bindDistrictPopup(feature, layer) {
    const props = (feature && feature.properties) || {};
    const wrap = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = `${props.name || "District"} (${props.state || ""})`;
    wrap.appendChild(title);

    const statusLine = document.createElement("div");
    statusLine.textContent = `Risk level ${props.level || 0} · ${props.status || "open"}`;
    wrap.appendChild(statusLine);

    (props.hazards || []).forEach((h) => {
      const item = document.createElement("div");
      item.textContent = `${h.hazard} (level ${h.level}, ${h.source})`;
      wrap.appendChild(item);
    });
    layer.bindPopup(wrap);
  }

  async function refresh() {
    if (!state.map || !window.L) return;
    const response = await fetch("/risk/districts");
    if (!response.ok) return;
    const geojson = await response.json();
    state.districts = (geojson.features || [])
      .map((f) => (f.properties ? f.properties.name : ""))
      .filter(Boolean)
      .sort();

    if (state.layer) {
      state.map.removeLayer(state.layer);
    }
    state.layer = window.L.geoJSON(geojson, {
      style: styleFeature,
      onEachFeature: bindDistrictPopup,
    }).addTo(state.map);
    if (typeof state.layer.bringToBack === "function") {
      state.layer.bringToBack();
    }
    populateDistrictSelect();
  }

  function addLegend(map) {
    if (state.legendControl || !window.L || typeof window.L.control !== "function") return;
    const control = window.L.control({ position: "bottomleft" });
    control.onAdd = function () {
      const box = window.L.DomUtil.create("div", "risk-legend");
      box.style.cssText =
        "background:#111c2e;color:#e6edf7;border:1px solid #263850;border-radius:8px;padding:8px 10px;font:12px/1.4 system-ui;";
      const heading = document.createElement("strong");
      heading.textContent = "District Risk";
      box.appendChild(heading);

      const entries = [
        [0, "0 Open"],
        [1, "1 Watch"],
        [2, "2 Caution"],
        [3, "3 Blocked"],
      ];
      entries.forEach(([lvl, label]) => {
        const row = document.createElement("div");
        row.style.cssText = "display:flex;align-items:center;gap:6px;margin-top:3px;";
        const swatch = document.createElement("span");
        swatch.style.cssText = `display:inline-block;width:11px;height:11px;border-radius:3px;background:${LEVEL_COLORS[lvl]};`;
        row.appendChild(swatch);
        row.appendChild(document.createTextNode(label));
        box.appendChild(row);
      });
      return box;
    };
    control.addTo(map);
    state.legendControl = control;
  }

  function populateDistrictSelect() {
    const select = document.getElementById("demo-district");
    if (!select) return;
    const current = select.value;
    select.replaceChildren();
    const names = state.districts.length ? state.districts : ["Dehradun"];
    names.forEach((name) => {
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      select.appendChild(opt);
    });
    if (current && names.includes(current)) {
      select.value = current;
    }
  }

  function defaultWindow() {
    if (
      window.__sheikahTripWindow &&
      window.__sheikahTripWindow.start_ts &&
      window.__sheikahTripWindow.end_ts
    ) {
      return {
        valid_from: String(window.__sheikahTripWindow.start_ts).slice(0, 19),
        valid_to: String(window.__sheikahTripWindow.end_ts).slice(0, 19),
      };
    }
    const startInput = document.getElementById("start-ts");
    const endInput = document.getElementById("end-ts");
    if (startInput && startInput.value && endInput && endInput.value) {
      const s = startInput.value.length === 16 ? `${startInput.value}:00` : startInput.value;
      const e = endInput.value.length === 16 ? `${endInput.value}:00` : endInput.value;
      return { valid_from: s, valid_to: e };
    }
    const now = new Date();
    const later = new Date(now.getTime() + 12 * 3600 * 1000);
    return {
      valid_from: now.toISOString().slice(0, 19),
      valid_to: later.toISOString().slice(0, 19),
    };
  }

  function addDemoPanel(map) {
    if (state.demoControl || !window.L || typeof window.L.control !== "function") return;
    const control = window.L.control({ position: "topright" });
    control.onAdd = function () {
      const box = window.L.DomUtil.create("div", "risk-demo-panel");
      box.style.cssText =
        "background:#111c2e;color:#e6edf7;border:1px solid #263850;border-radius:8px;padding:10px;width:220px;font:12px/1.35 system-ui;";
      window.L.DomEvent.disableClickPropagation(box);
      window.L.DomEvent.disableScrollPropagation(box);

      const title = document.createElement("strong");
      title.textContent = "Demo Alert Simulator";
      box.appendChild(title);

      const makeSelect = (id, options) => {
        const sel = document.createElement("select");
        sel.id = id;
        sel.style.cssText = "width:100%;margin-top:5px;";
        options.forEach(([val, text]) => {
          const opt = document.createElement("option");
          opt.value = val;
          opt.textContent = text;
          sel.appendChild(opt);
        });
        return sel;
      };

      const districtSel = makeSelect("demo-district", [["Dehradun", "Dehradun"]]);
      const hazardSel = makeSelect(
        "demo-hazard",
        HAZARDS.map((h) => [h, h])
      );
      const levelSel = makeSelect("demo-level", [
        ["3", "Level 3 (Blocked)"],
        ["2", "Level 2 (Caution)"],
        ["1", "Level 1 (Watch)"],
        ["0", "Level 0 (Clear)"],
      ]);

      const tokenInput = document.createElement("input");
      tokenInput.id = "demo-admin-token";
      tokenInput.type = "password";
      tokenInput.placeholder = "Admin token";
      tokenInput.style.cssText = "width:100%;margin-top:5px;";

      const btn = document.createElement("button");
      btn.id = "demo-fire-alert";
      btn.type = "button";
      btn.textContent = "Fire alert";
      btn.style.cssText =
        "width:100%;margin-top:7px;background:#ef4444;color:#fff;border-color:#ef4444;font-weight:650;";

      const status = document.createElement("div");
      status.id = "demo-status";
      status.style.cssText = "margin-top:5px;color:#9fb0c7;font-size:11px;";

      btn.addEventListener("click", async () => {
        const win = defaultWindow();
        status.textContent = "Firing simulated alert…";
        try {
          const resp = await fetch("/simulate", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-Admin-Token": tokenInput.value || "",
            },
            body: JSON.stringify({
              district: districtSel.value,
              hazard: hazardSel.value,
              level: Number(levelSel.value),
              valid_from: win.valid_from,
              valid_to: win.valid_to,
            }),
          });
          if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            throw new Error(err.detail || resp.statusText);
          }
          status.textContent = `Simulated ${hazardSel.value} level ${levelSel.value} in ${districtSel.value}`;
          await refresh();
        } catch (err) {
          status.textContent = `Error: ${err.message}`;
        }
      });

      box.appendChild(districtSel);
      box.appendChild(hazardSel);
      box.appendChild(levelSel);
      box.appendChild(tokenInput);
      box.appendChild(btn);
      box.appendChild(status);
      return box;
    };
    control.addTo(map);
    state.demoControl = control;
    populateDistrictSelect();
  }

  async function maybeMountDemoPanel(map) {
    try {
      const resp = await fetch("/health");
      if (!resp.ok) return;
      const health = await resp.json();
      if (health && health.mock_mode) {
        addDemoPanel(map);
      }
    } catch (err) {
      console.warn("Could not check /health for demo panel", err);
    }
  }

  function mount(map) {
    if (!map || !window.L) return;
    if (state.map && state.map !== map) {
      state.layer = null;
      state.legendControl = null;
      state.demoControl = null;
    }
    state.map = map;
    addLegend(map);
    refresh();
    maybeMountDemoPanel(map);
  }

  window.SheikahRisk = {
    mount,
    refresh,
    LEVEL_COLORS,
  };
})();
