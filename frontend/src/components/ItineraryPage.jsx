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
  const baseMarkerRef = useRef(null)
  const pickMarkersRef = useRef([])
  const pickModeRef = useRef(pickMode)
  const [mapFallback, setMapFallback] = useState(false)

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
      if (mapObj.current) {
        mapObj.current.remove()
        mapObj.current = null
      }
      layerRef.current = null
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
  }, [plan])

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
