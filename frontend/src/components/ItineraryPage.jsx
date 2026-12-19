import { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import PlanView from './PlanView'
import HistoryDrawer from './HistoryDrawer'
import { dayColor, dotIcon, stopIcon } from '../lib/map'

export default function ItineraryPage({
  base,
  selectedPlaces,
  plan,
  banner,
  highlights,
  prevStops,
  pickMode,
  setPickMode,
  onMapPickHotel,
  onMapPickStop,
  onMapPickMeal,
  onReplanFromMap,
  replanning,
  mapDirty,
  historyOpen,
  history,
  onCloseHistory,
  onBackHome,
  readOnly = false,
  user = null,
  onChangeMeal,
  mealPickCoords,
  onStartMealPick,
}) {
  const mapRef = useRef(null)
  const mapObj = useRef(null)
  const layerRef = useRef(null)
  const baseMarkerRef = useRef(null)
  const pickMarkersRef = useRef([])
  const pickModeRef = useRef(pickMode)
  const [mapFallback, setMapFallback] = useState(false)

  useEffect(() => {
    pickModeRef.current = pickMode
    if (mapObj.current) {
      mapObj.current.getContainer().style.cursor = pickMode === 'none' ? '' : 'crosshair'
    }
  }, [pickMode])

  useEffect(() => {
    if (!mapRef.current || mapObj.current) return
    let map
    try {
      const initialLat = Number.isFinite(Number(base?.lat)) ? Number(base.lat) : 30.3165
      const initialLon = Number.isFinite(Number(base?.lon)) ? Number(base.lon) : 78.0322
      map = L.map(mapRef.current, { zoomControl: true }).setView([initialLat, initialLon], 9)
      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 18,
        attribution: '© OpenStreetMap contributors',
      })
        .on('tileerror', () => setMapFallback(true))
        .addTo(map)
      layerRef.current = L.layerGroup().addTo(map)
      if (window.SheikahRisk?.mount) {
        try {
          window.SheikahRisk.mount(map, {})
        } catch (err) {
          console.warn('Risk layer could not mount', err)
        }
      }
      map.on('click', (e) => {
        const lat = Number(e.latlng.lat)
        const lon = Number(e.latlng.lng)
        if (pickModeRef.current === 'hotel') {
          if (onMapPickHotel) onMapPickHotel(lat, lon)
          setPickMode('none')
        } else if (pickModeRef.current === 'stop') {
          if (onMapPickStop) onMapPickStop(lat, lon)
        } else if (pickModeRef.current === 'meal') {
          if (onMapPickMeal) onMapPickMeal(lat, lon)
          setPickMode('none')
        }
      })
      mapObj.current = map
    } catch {
      setMapFallback(true)
    }

    return () => {
      if (mapObj.current) {
        mapObj.current.remove()
        mapObj.current = null
      }
      layerRef.current = null
      baseMarkerRef.current = null
      pickMarkersRef.current = []
    }
  }, [])

  useEffect(() => {
    const map = mapObj.current
    if (!map) return
    if (baseMarkerRef.current) {
      baseMarkerRef.current.remove()
      baseMarkerRef.current = null
    }
    if (readOnly || !Number.isFinite(Number(base?.lat)) || !Number.isFinite(Number(base?.lon))) {
      return
    }
    baseMarkerRef.current = L.marker([base.lat, base.lon], {
      title: base.label,
      icon: dotIcon('#1f5c4e', 18),
    })
      .addTo(map)
      .bindPopup(base.label)
  }, [base, readOnly])

  useEffect(() => {
    const map = mapObj.current
    if (!map) return
    pickMarkersRef.current.forEach((m) => m.remove())
    pickMarkersRef.current = selectedPlaces.map((p) =>
      L.marker([p.lat, p.lon], { title: p.name, icon: dotIcon('#d97745', 14) })
        .addTo(map)
        .bindPopup(p.name),
    )
  }, [selectedPlaces])

  useEffect(() => {
    const map = mapObj.current
    const group = layerRef.current
    if (!map || !group || !plan) return

    group.clearLayers()
    const bounds = []

    ;(plan.legs || []).forEach((leg) => {
      const g = leg.geometry
      if (!g || g.type !== 'LineString') return
      const latlngs = (g.coordinates || []).map(([lon, lat]) => [lat, lon])
      if (latlngs.length >= 2) {
        L.polyline(latlngs, {
          color: dayColor(Number(leg.day_index) || 0),
          weight: 4,
          opacity: 0.9,
        }).addTo(group)
        latlngs.forEach((pt) => bounds.push(pt))
      }
    })

    ;(plan.stops || []).forEach((stop) => {
      const point = [stop.lat, stop.lon]
      bounds.push(point)
      const popup = document.createElement('div')
      const title = document.createElement('strong')
      title.textContent = stop.name
      popup.appendChild(title)
      const meta = document.createElement('div')
      meta.textContent = `${stop.status} · arrives ${String(stop.arrive_ts).replace('T', ' ')}`
      popup.appendChild(meta)
      ;(stop.reasons || []).forEach((r) => {
        const line = document.createElement('div')
        line.textContent = r
        popup.appendChild(line)
      })
      L.marker(point, {
        icon: stopIcon(stop.status, Number(stop.seq) + 1),
        title: stop.name,
      })
        .addTo(group)
        .bindPopup(popup)
    })

    if (
      !readOnly &&
      Number.isFinite(Number(plan.base_lat)) &&
      Number.isFinite(Number(plan.base_lon))
    ) {
      bounds.push([Number(plan.base_lat), Number(plan.base_lon)])
    }
    try {
      if (bounds.length === 1) {
        map.setView(bounds[0], 10)
      } else {
        map.fitBounds(bounds, { padding: [36, 36], maxZoom: 13 })
      }
    } catch {
      /* ignore */
    }
  }, [plan])

  return (
    <main className="layout" aria-label="Map and itinerary workspace">
      <aside className="panel trip-panel" aria-label="Generated itinerary">
        <div className="itinerary-topbar">
          <div>
            <p className="section-kicker">
              {readOnly ? 'Shared trip · Read-only' : 'Step 2 · Route & schedule'}
            </p>
            <h2 className="itinerary-title">
              {readOnly ? 'Shared itinerary' : base.label}
            </h2>
          </div>
          {!readOnly ? (
            <button
              id="panel-back-home"
              type="button"
              className="ghost-btn"
              onClick={onBackHome}
            >
              ← New search
            </button>
          ) : null}
        </div>

        {mapDirty && !readOnly ? (
          <div className="replan-bar">
            <span>Map pins updated.</span>
            <button
              type="button"
              className="mini-btn active"
              disabled={replanning}
              onClick={onReplanFromMap}
            >
              {replanning ? 'Updating…' : 'Update itinerary'}
            </button>
          </div>
        ) : null}

        <PlanView
          plan={plan}
          banner={banner}
          highlights={highlights}
          prevStops={prevStops}
          onBackHome={onBackHome}
          readOnly={readOnly}
          user={user}
          onChangeMeal={onChangeMeal}
          mealPickCoords={mealPickCoords}
          onStartMealPick={onStartMealPick}
        />
      </aside>

      <section className="map-wrap" aria-label="Risk and route map">
        <div className="map-toolbar">
          <div>
            <p className="map-title">Route &amp; District Risk Map</p>
            <p id="map-mode-hint" className="map-hint">
              {pickMode === 'hotel'
                ? 'Click anywhere on the map to move your base hotel.'
                : pickMode === 'stop'
                  ? 'Click the map to add a custom must-visit stop.'
                  : pickMode === 'meal'
                    ? 'Click the map to place your chosen restaurant.'
                    : readOnly
                      ? 'Live route and district risk, view only.'
                      : 'District shading reflects live alerts and forecast risk levels.'}
            </p>
          </div>
          {!readOnly ? (
            <div className="map-tools">
              <button
                id="pick-hotel-map"
                type="button"
                className={`mini-btn ${pickMode === 'hotel' ? 'active' : ''}`}
                onClick={() => setPickMode(pickMode === 'hotel' ? 'none' : 'hotel')}
              >
                Move base on map
              </button>
              <button
                id="pick-stop-map"
                type="button"
                className={`mini-btn ${pickMode === 'stop' ? 'active' : ''}`}
                onClick={() => setPickMode(pickMode === 'stop' ? 'none' : 'stop')}
              >
                Add stop on map
              </button>
            </div>
          ) : null}
        </div>

        <div
          id="map"
          ref={mapRef}
          role="application"
          aria-label="Interactive map of districts, routes and stops"
        />
        <div id="map-fallback" className="map-fallback" hidden={!mapFallback}>
          Map tiles are unavailable offline; the itinerary list still works.
        </div>
      </section>

      <HistoryDrawer open={historyOpen} events={history} onClose={onCloseHistory} />
    </main>
  )
}
