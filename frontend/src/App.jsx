import { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import Header from './components/Header'
import TripForm from './components/TripForm'
import PlanView from './components/PlanView'
import HistoryDrawer from './components/HistoryDrawer'
import { createCustomPlace, createItinerary, fetchEvents, fetchItinerary, searchGeocode } from './lib/api'
import { isoLocal, todayOffset } from './lib/time'
import { dayColor, dotIcon, stopIcon } from './lib/map'

const POLL_INTERVAL_MS = 10000
const STREAM_RETRY_MS = 30000

export default function App() {
  const [base, setBase] = useState({ lat: 30.3165, lon: 78.0322, label: 'Default base: Dehradun' })
  const [hotelQuery, setHotelQuery] = useState('')
  const [hotelResults, setHotelResults] = useState([])
  const [placeQuery, setPlaceQuery] = useState('')
  const [placeResults, setPlaceResults] = useState([])
  const [selectedPlaces, setSelectedPlaces] = useState([])
  const [startDate, setStartDate] = useState(todayOffset(1))
  const [endDate, setEndDate] = useState(todayOffset(3))
  const [transportMode, setTransportMode] = useState('car')
  const [interests, setInterests] = useState(new Set(['viewpoint']))
  const [pace, setPace] = useState('normal')
  const [dailyStart, setDailyStart] = useState('09:00')
  const [dailyEnd, setDailyEnd] = useState('19:00')
  const [maxDrive, setMaxDrive] = useState(480)
  const [pickMode, setPickMode] = useState('none')
  const [status, setStatus] = useState('')
  const [pill, setPill] = useState({ text: 'Ready', tone: '' })
  const [banner, setBanner] = useState({ text: '', danger: false, show: false })
  const [plan, setPlan] = useState(null)
  const [history, setHistory] = useState([])
  const [historyOpen, setHistoryOpen] = useState(false)
  const [highlights, setHighlights] = useState({ added: [], removed: [] })

  const mapRef = useRef(null)
  const mapObj = useRef(null)
  const layerRef = useRef(null)
  const baseMarkerRef = useRef(null)
  const pickMarkersRef = useRef([])
  const eventSourceRef = useRef(null)
  const pollTimerRef = useRef(null)
  const retryTimerRef = useRef(null)
  const prevStopsRef = useRef(new Map())
  const planRef = useRef(null)
  const pickModeRef = useRef('none')

  useEffect(() => { planRef.current = plan }, [plan])
  useEffect(() => { pickModeRef.current = pickMode }, [pickMode])

  useEffect(() => {
    if (mapObj.current || !mapRef.current) return
    const map = L.map(mapRef.current, { zoomControl: true }).setView([30.3165, 78.0322], 8)
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 18, attribution: '© OpenStreetMap contributors' }).addTo(map)
    layerRef.current = L.layerGroup().addTo(map)
    if (window.SheikahRisk?.mount) { try { window.SheikahRisk.mount(map, {}) } catch (e) { console.warn(e) } }
    map.on('click', async (e) => {
      const lat = Number(e.latlng.lat), lon = Number(e.latlng.lng)
      if (pickModeRef.current === 'hotel') {
        setBase({ lat, lon, label: `Pinned hotel (${lat.toFixed(4)}, ${lon.toFixed(4)})` })
        setHotelQuery(`Pinned hotel (${lat.toFixed(4)}, ${lon.toFixed(4)})`)
        setPickMode('none')
      } else if (pickModeRef.current === 'stop') {
        try {
          const place = await createCustomPlace(`Map stop (${lat.toFixed(4)}, ${lon.toFixed(4)})`, lat, lon)
          addPlace({ ...place, sourceLabel: 'Map pin' })
          setStatus(`Added stop: ${place.name}`)
        } catch (err) { setStatus(`Could not add map stop: ${err.message}`) }
      }
    })
    mapObj.current = map
  }, [])

  useEffect(() => { if (mapObj.current) mapObj.current.getContainer().style.cursor = pickMode === 'none' ? '' : 'crosshair' }, [pickMode])
  useEffect(() => {
    const map = mapObj.current
    if (!map) return
    if (baseMarkerRef.current) baseMarkerRef.current.remove()
    baseMarkerRef.current = L.marker([base.lat, base.lon], { title: base.label, icon: dotIcon('#245f52', 18) }).addTo(map).bindPopup(base.label)
  }, [base])
  useEffect(() => {
    const map = mapObj.current
    if (!map) return
    pickMarkersRef.current.forEach((m) => m.remove())
    pickMarkersRef.current = selectedPlaces.map((p) => L.marker([p.lat, p.lon], { title: p.name, icon: dotIcon('#d97745', 14) }).addTo(map).bindPopup(p.name))
  }, [selectedPlaces])

  useEffect(() => {
    const t = setTimeout(async () => {
      if (!hotelQuery || hotelQuery.trim().length < 2 || hotelQuery === base.label) { setHotelResults([]); return }
      try { setHotelResults((await searchGeocode(hotelQuery)).slice(0, 6)) } catch { /* ignore */ }
    }, 250)
    return () => clearTimeout(t)
  }, [hotelQuery, base.label])

  useEffect(() => {
    const t = setTimeout(async () => {
      if (!placeQuery || placeQuery.trim().length < 2) { setPlaceResults([]); return }
      try { setPlaceResults((await searchGeocode(placeQuery)).slice(0, 6)) } catch { /* ignore */ }
    }, 250)
    return () => clearTimeout(t)
  }, [placeQuery])

  function addPlace(place) {
    const id = Number(place.id)
    setSelectedPlaces((prev) => prev.some((p) => Number(p.id) === id) ? prev : [...prev, { id, name: place.name, lat: Number(place.lat), lon: Number(place.lon), sourceLabel: place.sourceLabel || (place.source === 'user' ? 'Custom' : 'Place') }])
  }
  function pickHotel(result) {
    const lat = Number(result.lat), lon = Number(result.lon)
    setBase({ lat, lon, label: result.name }); setHotelQuery(result.name); setHotelResults([])
    if (mapObj.current) mapObj.current.setView([lat, lon], 12)
  }
  async function pickStop(result) {
    try {
      const place = await createCustomPlace(result.name, Number(result.lat), Number(result.lon))
      addPlace({ ...place, sourceLabel: 'Search' }); setPlaceQuery(''); setPlaceResults([])
      setStatus(`Added stop: ${place.name}`)
      if (mapObj.current) mapObj.current.panTo([Number(result.lat), Number(result.lon)])
    } catch (err) { setStatus(`Could not add stop: ${err.message}`) }
  }
  function toggleInterest(value) {
    setInterests((prev) => { const next = new Set(prev); next.has(value) ? next.delete(value) : next.add(value); return next })
  }

  function renderPlanOnMap(p) {
    const map = mapObj.current, group = layerRef.current
    if (!map || !group) return
    group.clearLayers()
    const bounds = []
    ;(p.legs || []).forEach((leg) => {
      const g = leg.geometry
      if (!g || g.type !== 'LineString') return
      const latlngs = (g.coordinates || []).map(([lon, lat]) => [lat, lon])
      if (latlngs.length >= 2) { L.polyline(latlngs, { color: dayColor(Number(leg.day_index) || 0), weight: 4, opacity: 0.85 }).addTo(group); latlngs.forEach((pt) => bounds.push(pt)) }
    })
    ;(p.stops || []).forEach((stop) => {
      const point = [stop.lat, stop.lon]; bounds.push(point)
      const popup = document.createElement('div')
      const title = document.createElement('strong'); title.textContent = stop.name; popup.appendChild(title)
      const meta = document.createElement('div'); meta.textContent = `${stop.status} · arrives ${String(stop.arrive_ts).replace('T', ' ')}`; popup.appendChild(meta)
      ;(stop.reasons || []).forEach((r) => { const line = document.createElement('div'); line.textContent = r; popup.appendChild(line) })
      L.marker(point, { icon: stopIcon(stop.status, Number(stop.seq) + 1), title: stop.name }).addTo(group).bindPopup(popup)
    })
    bounds.push([p.base_lat, p.base_lon])
    try { map.fitBounds(bounds, { padding: [30, 30], maxZoom: 13 }) } catch { /* ignore */ }
  }

  function storeStops(p) { prevStopsRef.current = new Map((p.stops || []).map((s) => [Number(s.place_id), s])) }
  function applyPlan(p, opts = {}) {
    if (opts.addedIds) setHighlights((h) => ({ ...h, added: opts.addedIds.map(Number) }))
    if (opts.removedIds) setHighlights((h) => ({ ...h, removed: opts.removedIds.map(Number) }))
    if (opts.clearHighlights) setHighlights({ added: [], removed: [] })
    setPlan(p); planRef.current = p; storeStops(p); renderPlanOnMap(p)
  }
  async function loadHistory(id) { if (!id) return; try { setHistory((await fetchEvents(id) || []).slice().reverse()) } catch { /* ignore */ } }

  function closeStream() { if (eventSourceRef.current) { try { eventSourceRef.current.close() } catch {} eventSourceRef.current = null } }
  function stopPolling() { if (pollTimerRef.current) { clearInterval(pollTimerRef.current); pollTimerRef.current = null } if (retryTimerRef.current) { clearTimeout(retryTimerRef.current); retryTimerRef.current = null } }
  async function pollOnce(id) {
    const current = planRef.current
    if (!current || current.id !== id) return
    try {
      const next = await fetchItinerary(id)
      if (next.version === current.version) return
      const before = prevStopsRef.current; const after = new Map((next.stops || []).map((s) => [Number(s.place_id), s]))
      const added = [], removed = []
      after.forEach((_, pid) => { if (!before.has(pid)) added.push(pid) }); before.forEach((_, pid) => { if (!after.has(pid)) removed.push(pid) })
      applyPlan(next, { addedIds: added, removedIds: removed }); setBanner({ show: true, danger: false, text: `Plan updated to version ${next.version}` }); setPill({ text: 'Updated', tone: 'live' }); await loadHistory(id)
    } catch { /* ignore */ }
  }
  function startPolling(id) {
    if (pollTimerRef.current) return
    pollOnce(id); pollTimerRef.current = setInterval(() => pollOnce(id), POLL_INTERVAL_MS)
    retryTimerRef.current = setTimeout(() => { if (planRef.current?.id === id) openStream(id) }, STREAM_RETRY_MS)
  }
  async function refreshFromEvent(id, addedIds, removedIds, reason, danger) {
    try { const next = await fetchItinerary(id); applyPlan(next, { addedIds, removedIds }); setBanner({ show: true, danger, text: reason || 'Plan updated' }); setPill({ text: danger ? 'Attention' : 'Updated', tone: danger ? 'warn' : 'live' }); await loadHistory(id) }
    catch (err) { setBanner({ show: true, danger: true, text: `Could not refresh plan: ${err.message}` }) }
  }
  function openStream(id) {
    closeStream()
    if (!window.EventSource) { startPolling(id); return }
    const source = new EventSource(`/itineraries/${id}/stream`)
    eventSourceRef.current = source
    source.onopen = () => { if (eventSourceRef.current !== source) return; stopPolling(); setPill({ text: 'Live updates on', tone: 'live' }) }
    source.addEventListener('plan_updated', (e) => { if (eventSourceRef.current !== source) return; try { const p = JSON.parse(e.data); refreshFromEvent(id, p.added_place_ids || [], p.removed_place_ids || [], p.reason || 'Plan updated', false) } catch {} })
    source.addEventListener('risk_changed', (e) => { if (eventSourceRef.current !== source) return; try { const p = JSON.parse(e.data); const tokens = []; Object.values(p.reasons || {}).forEach((list) => (list || []).forEach((r) => tokens.push(r))); refreshFromEvent(id, [], [], tokens.length ? `Risk changed: ${tokens.join('; ')}` : 'Risk conditions changed; checking your plan.', false) } catch {} })
    source.addEventListener('no_safe_plan', (e) => { if (eventSourceRef.current !== source) return; try { const p = JSON.parse(e.data); refreshFromEvent(id, [], [], `No safe plan: hold position or shelter. ${p.reason || ''}`.trim(), true) } catch {} })
    source.onerror = () => { if (eventSourceRef.current !== source) return; closeStream(); startPolling(id) }
  }

  async function submitTrip(e) {
    e.preventDefault()
    if (!startDate || !endDate) { setStatus('Pick a start and end date.'); return }
    if (endDate < startDate) { setStatus('End date must be on or after start date.'); return }
    setStatus('Planning your trip…'); setPill({ text: 'Planning…', tone: 'live' })
    try {
      const p = await createItinerary({
        base_lat: Number(base.lat), base_lon: Number(base.lon),
        start_ts: isoLocal(`${startDate}T${dailyStart}`), end_ts: isoLocal(`${endDate}T${dailyEnd}`),
        interests: Array.from(interests), pace, must_visit_ids: selectedPlaces.map((x) => Number(x.id)),
        max_daily_drive_seconds: Math.round(Number(maxDrive) * 60), daily_start: dailyStart, daily_end: dailyEnd, transport_mode: transportMode,
      })
      closeStream(); stopPolling(); setBanner({ show: false, danger: false, text: '' })
      applyPlan(p, { clearHighlights: true }); setStatus(`Plan ready · ${p.stops.length} stops`); setPill({ text: 'Plan ready', tone: 'live' })
      openStream(p.id); await loadHistory(p.id)
    } catch (err) { setStatus(`Could not plan trip: ${err.message}`); setPill({ text: 'Needs attention', tone: 'warn' }) }
  }

  return (
    <>
      <div className="page-bg"></div>
      <Header pill={pill} historyOpen={historyOpen} onToggleHistory={() => { const next = !historyOpen; setHistoryOpen(next); if (next && plan) loadHistory(plan.id) }} />
      <main className="layout">
        <aside className="panel trip-panel" aria-label="Trip planner">
          <TripForm
            base={base} hotelQuery={hotelQuery} setHotelQuery={setHotelQuery} hotelResults={hotelResults} onPickHotel={pickHotel}
            pickMode={pickMode} setPickMode={setPickMode}
            startDate={startDate} setStartDate={setStartDate} endDate={endDate} setEndDate={setEndDate}
            transportMode={transportMode} setTransportMode={setTransportMode}
            placeQuery={placeQuery} setPlaceQuery={setPlaceQuery} placeResults={placeResults} onPickStop={pickStop}
            selectedPlaces={selectedPlaces} onRemovePlace={(id) => setSelectedPlaces((prev) => prev.filter((p) => p.id !== id))}
            interests={interests} onToggleInterest={toggleInterest}
            dailyStart={dailyStart} setDailyStart={setDailyStart} dailyEnd={dailyEnd} setDailyEnd={setDailyEnd}
            pace={pace} setPace={setPace} maxDrive={maxDrive} setMaxDrive={setMaxDrive}
            onSubmit={submitTrip} status={status}
          />
          <PlanView plan={plan} banner={banner} highlights={highlights} prevStops={prevStopsRef.current} />
        </aside>
        <section className="map-wrap" aria-label="Risk and route map">
          <div className="map-toolbar">
            <div>
              <p className="map-title">Map</p>
              <p className="map-hint">{pickMode === 'hotel' ? 'Click the map to set your hotel/base location.' : pickMode === 'stop' ? 'Click the map to add a stop. Click “Add from map” again to stop.' : 'Click “Pick on map” or “Add from map” to use the map.'}</p>
            </div>
          </div>
          <div id="map" ref={mapRef} role="application" aria-label="Interactive map of districts, routes and stops"></div>
          <div id="map-fallback" className="map-fallback" hidden>Map tiles are unavailable offline; the itinerary list still works.</div>
        </section>
        <HistoryDrawer open={historyOpen} events={history} onClose={() => setHistoryOpen(false)} />
      </main>
      <footer>
        Map data © OpenStreetMap contributors (ODbL) · <a href="https://open-meteo.com/" target="_blank" rel="noopener">Weather data by Open-Meteo.com</a> · Alerts mirrored from NDMA SACHET; not an official warning channel.<br />
        Risk estimates are advisory and not a road-closure status.
      </footer>
    </>
  )
}
