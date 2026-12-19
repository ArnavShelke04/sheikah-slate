import { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import PlanView from './PlanView'
import HistoryDrawer from './HistoryDrawer'
import {
  dayColor,
  dotIcon,
  formatCategory,
  formatDistance,
  restaurantIcon,
  restaurantKey,
  stopIcon,
} from '../lib/map'

const hmTime = (ts) => (ts ? String(ts).slice(11, 16) : '')

function buildRestaurantPopup(rest, lb) {
  const popup = document.createElement('div')
  popup.className = 'restaurant-popup'

  const title = document.createElement('strong')
  title.textContent = rest.name || 'Nearby eatery'
  popup.appendChild(title)

  const catDist = document.createElement('div')
  catDist.className = 'restaurant-popup-meta'
  const distText = formatDistance(rest.distance_m)
  catDist.textContent = distText
    ? `${formatCategory(rest.category)} · ${distText} from lunch anchor`
    : formatCategory(rest.category)
  popup.appendChild(catDist)

  const dayNum = Number(rest.day_index ?? lb?.day_index ?? 0) + 1
  const timeRange =
    lb?.start_ts && lb?.end_ts ? ` (${hmTime(lb.start_ts)} – ${hmTime(lb.end_ts)})` : ''
  const dayLine = document.createElement('div')
  dayLine.className = 'restaurant-popup-day'
  dayLine.textContent = `Day ${dayNum} lunch break${timeRange}`
  popup.appendChild(dayLine)

  if (Number.isFinite(Number(rest.lat)) && Number.isFinite(Number(rest.lon))) {
    const coords = document.createElement('div')
    coords.className = 'restaurant-popup-coords'
    coords.textContent = `${Number(rest.lat).toFixed(5)}, ${Number(rest.lon).toFixed(5)}`
    popup.appendChild(coords)
  }

  return popup
}

function buildLegendElement() {
  const box = document.createElement('div')
  box.className = 'map-legend'
  box.setAttribute('aria-label', 'Map legend')

  const heading = document.createElement('div')
  heading.className = 'map-legend-title'
  heading.textContent = 'Map legend'
  box.appendChild(heading)

  const items = [
    { kind: 'dot', color: '#1f5c4e', label: 'Base hotel' },
    { kind: 'dot', color: '#1f8f5f', label: 'Sightseeing stop' },
    { kind: 'restaurant', color: '#b45309', label: 'Lunch restaurant' },
    { kind: 'dot', color: '#d89a1d', label: 'Caution stop' },
    { kind: 'dot', color: '#d45454', label: 'Blocked stop' },
  ]

  items.forEach((item) => {
    const row = document.createElement('div')
    row.className = 'map-legend-row'

    const swatch = document.createElement('span')
    if (item.kind === 'restaurant') {
      swatch.className = 'map-legend-swatch map-legend-restaurant'
      swatch.style.background = item.color
      swatch.innerHTML =
        '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 3v7a2 2 0 0 0 2 2h1a2 2 0 0 0 2-2V3"/><path d="M6.5 3v18"/><path d="M16 3c-1.8 0-3 1.7-3 4.2 0 1.9 1 3.3 2.3 3.7V21h1.4V3Z"/></svg>'
    } else {
      swatch.className = 'map-legend-swatch'
      swatch.style.background = item.color
    }
    row.appendChild(swatch)

    const label = document.createElement('span')
    label.textContent = item.label
    row.appendChild(label)

    box.appendChild(row)
  })

  return box
}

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
  onReplanFromMap,
  replanning,
  mapDirty,
  historyOpen,
  history,
  onCloseHistory,
  onBackHome,
  readOnly = false,
  shareUrl = '',
  sharing = false,
  shareCopied = false,
  onGenerateShare,
  onCopyShare,
  onSignInFromShare,
}) {
  const mapRef = useRef(null)
  const mapObj = useRef(null)
  const layerRef = useRef(null)
  const restaurantLayerRef = useRef(null)
  const restaurantMarkersRef = useRef(new Map())
  const baseMarkerRef = useRef(null)
  const pickMarkersRef = useRef([])
  const pickModeRef = useRef(pickMode)
  const pendingFocusRef = useRef(null)
  const legendControlRef = useRef(null)
  const [mapFallback, setMapFallback] = useState(false)
  const [selectedDay, setSelectedDay] = useState(null)
  const [focusedRestaurantKey, setFocusedRestaurantKey] = useState('')

  useEffect(() => {
    setSelectedDay(null)
    setFocusedRestaurantKey('')
    pendingFocusRef.current = null
  }, [plan?.id])

  useEffect(() => {
    setFocusedRestaurantKey('')
    pendingFocusRef.current = null
  }, [plan?.version])

  useEffect(() => {
    pickModeRef.current = pickMode
    if (mapObj.current) {
      mapObj.current.getContainer().style.cursor =
        readOnly || pickMode === 'none' ? '' : 'crosshair'
    }
  }, [pickMode, readOnly])

  useEffect(() => {
    if (plan?.start_ts && plan?.end_ts) {
      window.__sheikahTripWindow = { start_ts: plan.start_ts, end_ts: plan.end_ts }
    }
    return () => {
      if (window.__sheikahTripWindow) delete window.__sheikahTripWindow
    }
  }, [plan?.start_ts, plan?.end_ts])

  useEffect(() => {
    if (!mapRef.current || mapObj.current) return
    let map
    try {
      map = L.map(mapRef.current, { zoomControl: true }).setView([base.lat, base.lon], 9)
      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 18,
        attribution: '© OpenStreetMap contributors',
      })
        .on('tileerror', () => setMapFallback(true))
        .addTo(map)
      layerRef.current = L.layerGroup().addTo(map)
      restaurantLayerRef.current = L.layerGroup().addTo(map)

      const legend = L.control({ position: 'bottomright' })
      legend.onAdd = () => {
        const el = buildLegendElement()
        L.DomEvent.disableClickPropagation(el)
        return el
      }
      legend.addTo(map)
      legendControlRef.current = legend

      if (window.SheikahRisk?.mount) {
        try {
          window.SheikahRisk.mount(map, {})
        } catch (err) {
          console.warn('Risk layer could not mount', err)
        }
      }
      if (!readOnly) {
        map.on('click', (e) => {
          const lat = Number(e.latlng.lat)
          const lon = Number(e.latlng.lng)
          if (pickModeRef.current === 'hotel') {
            onMapPickHotel(lat, lon)
            setPickMode('none')
          } else if (pickModeRef.current === 'stop') {
            onMapPickStop(lat, lon)
          }
        })
      }
      mapObj.current = map
    } catch {
      setMapFallback(true)
    }

    return () => {
      if (legendControlRef.current) {
        try {
          legendControlRef.current.remove()
        } catch {
          /* ignore */
        }
        legendControlRef.current = null
      }
      if (mapObj.current) {
        mapObj.current.remove()
        mapObj.current = null
      }
      layerRef.current = null
      restaurantLayerRef.current = null
      restaurantMarkersRef.current.clear()
      baseMarkerRef.current = null
      pickMarkersRef.current = []
    }
  }, [readOnly])

  useEffect(() => {
    const map = mapObj.current
    if (!map) return
    if (baseMarkerRef.current) baseMarkerRef.current.remove()
    baseMarkerRef.current = L.marker([base.lat, base.lon], {
      title: base.label,
      icon: dotIcon('#1f5c4e', 18),
    })
      .addTo(map)
      .bindPopup(base.label)
  }, [base])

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
    const restaurantGroup = restaurantLayerRef.current
    if (!map || !group || !restaurantGroup || !plan) return

    group.clearLayers()
    restaurantGroup.clearLayers()
    restaurantMarkersRef.current.clear()
    const bounds = []
    const filterDay = selectedDay === null ? null : Number(selectedDay)

    ;(plan.legs || []).forEach((leg) => {
      if (filterDay !== null && Number(leg.day_index) !== filterDay) return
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
      if (filterDay !== null && Number(stop.day_index) !== filterDay) return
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

    ;(plan.lunch_breaks || []).forEach((lb) => {
      if (!lb || !lb.allocated) return
      const dayIdx = Number(lb.day_index) || 0
      if (filterDay !== null && dayIdx !== filterDay) return
      ;(lb.restaurants || []).forEach((rest) => {
        const lat = Number(rest.lat)
        const lon = Number(rest.lon)
        if (!Number.isFinite(lat) || !Number.isFinite(lon)) return
        const key = restaurantKey(rest, lb)
        const point = [lat, lon]
        bounds.push(point)
        const marker = L.marker(point, {
          icon: restaurantIcon(false),
          title: `${rest.name} (Day ${dayIdx + 1} lunch)`,
          zIndexOffset: 250,
        })
          .addTo(restaurantGroup)
          .bindPopup(buildRestaurantPopup(rest, lb))
        marker.on('click', () => setFocusedRestaurantKey(key))
        marker._sheikahFocused = false
        restaurantMarkersRef.current.set(key, marker)
      })
    })

    if (pendingFocusRef.current) {
      const pending = pendingFocusRef.current
      pendingFocusRef.current = null
      const marker = restaurantMarkersRef.current.get(pending.key)
      if (marker) {
        marker._sheikahFocused = true
        marker.setIcon(restaurantIcon(true))
        try {
          map.setView([pending.lat, pending.lon], Math.max(map.getZoom(), 15))
          marker.openPopup()
        } catch {
          /* ignore */
        }
        return
      }
    }

    bounds.push([plan.base_lat, plan.base_lon])
    try {
      if (bounds.length === 1) {
        map.setView(bounds[0], 10)
      } else {
        map.fitBounds(bounds, { padding: [36, 36], maxZoom: 13 })
      }
    } catch {
      /* ignore */
    }
  }, [plan, selectedDay])

  useEffect(() => {
    restaurantMarkersRef.current.forEach((marker, key) => {
      const shouldFocus = key === focusedRestaurantKey
      if (marker._sheikahFocused === shouldFocus) return
      marker._sheikahFocused = shouldFocus
      const wasOpen = marker.isPopupOpen?.()
      marker.setIcon(restaurantIcon(shouldFocus))
      if (wasOpen) marker.openPopup()
    })
  }, [focusedRestaurantKey])

  function handleSelectDay(day) {
    setSelectedDay(day)
    setFocusedRestaurantKey('')
    pendingFocusRef.current = null
  }

  function handleFocusRestaurant(rest, lb) {
    const lat = Number(rest?.lat)
    const lon = Number(rest?.lon)
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return
    const key = restaurantKey(rest, lb)
    const targetDay = Number(rest?.day_index ?? lb?.day_index ?? 0)
    setFocusedRestaurantKey(key)

    if (selectedDay !== null && Number(selectedDay) !== targetDay) {
      pendingFocusRef.current = { key, lat, lon }
      setSelectedDay(targetDay)
      return
    }

    const map = mapObj.current
    const marker = restaurantMarkersRef.current.get(key)
    if (map && marker) {
      try {
        if (marker._sheikahFocused !== true) {
          marker._sheikahFocused = true
          marker.setIcon(restaurantIcon(true))
        }
        map.setView([lat, lon], Math.max(map.getZoom(), 15))
        marker.openPopup()
      } catch {
        /* ignore */
      }
    } else if (map) {
      try {
        map.setView([lat, lon], Math.max(map.getZoom(), 15))
      } catch {
        /* ignore */
      }
    }
  }

  return (
    <main className="layout" aria-label="Map and itinerary workspace">
      <aside className="panel trip-panel" aria-label="Generated itinerary">
        <div className="itinerary-topbar">
          <div>
            <p className="section-kicker">
              {readOnly ? 'Shared itinerary · View-only' : 'Step 2 · Route & schedule'}
            </p>
            <h2 className="itinerary-title">{base.label}</h2>
          </div>
          {readOnly ? (
            <button
              id="shared-signin-btn"
              type="button"
              className="ghost-btn"
              onClick={onSignInFromShare}
            >
              Sign in to plan
            </button>
          ) : (
            <button
              id="panel-back-home"
              type="button"
              className="ghost-btn"
              onClick={onBackHome}
            >
              ← New search
            </button>
          )}
        </div>

        {!readOnly && plan ? (
          <div className="share-box" aria-label="Share itinerary">
            {!shareUrl ? (
              <button
                id="share-link-btn"
                type="button"
                className="mini-btn"
                disabled={sharing}
                onClick={onGenerateShare}
              >
                {sharing ? 'Generating link…' : 'Share view-only link'}
              </button>
            ) : (
              <div className="share-link-row">
                <input
                  id="share-url-input"
                  type="text"
                  readOnly
                  value={shareUrl}
                  aria-label="Shareable view-only URL"
                  onFocus={(e) => e.target.select()}
                />
                <button
                  id="share-copy-btn"
                  type="button"
                  className="mini-btn active"
                  onClick={onCopyShare}
                >
                  {shareCopied ? 'Copied' : 'Copy'}
                </button>
              </div>
            )}
          </div>
        ) : null}

        {!readOnly && mapDirty ? (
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
          selectedDay={selectedDay}
          onSelectDay={handleSelectDay}
          onFocusRestaurant={handleFocusRestaurant}
          focusedRestaurantKey={focusedRestaurantKey}
        />
      </aside>

      <section className="map-wrap" aria-label="Risk and route map">
        <div className="map-toolbar">
          <div>
            <p className="map-title">Route &amp; District Risk Map</p>
            <p id="map-mode-hint" className="map-hint">
              {readOnly
                ? 'Read-only shared view · District shading reflects live hazard levels.'
                : pickMode === 'hotel'
                  ? 'Click anywhere on the map to move your base hotel.'
                  : pickMode === 'stop'
                    ? 'Click the map to add a custom must-visit stop.'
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

      {!readOnly ? (
        <HistoryDrawer open={historyOpen} events={history} onClose={onCloseHistory} />
      ) : null}
    </main>
  )
}
