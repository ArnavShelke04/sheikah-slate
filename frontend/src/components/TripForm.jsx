import { todayOffset } from '../lib/time'

const INTERESTS = [
  ['viewpoint', 'Viewpoints'],
  ['museum', 'Museums'],
  ['temple', 'Temples'],
  ['fort', 'Forts'],
  ['nature_reserve', 'Nature'],
  ['waterfall', 'Waterfalls'],
]
const MODES = [
  ['car', '🚗 Car'],
  ['van', '🚐 Van'],
  ['bus', '🚌 Bus'],
  ['bike', '🏍️ Bike'],
  ['scooter', '🛵 Scooter'],
]

export default function TripForm(props) {
  const {
    base, hotelQuery, setHotelQuery, hotelResults, onPickHotel, pickMode, setPickMode,
    startDate, setStartDate, endDate, setEndDate, transportMode, setTransportMode,
    placeQuery, setPlaceQuery, placeResults, onPickStop, selectedPlaces, onRemovePlace,
    interests, onToggleInterest, dailyStart, setDailyStart, dailyEnd, setDailyEnd,
    pace, setPace, maxDrive, setMaxDrive, onSubmit, status,
  } = props

  return (
    <form id="trip-form" className="trip-form" onSubmit={onSubmit}>
      <div className="panel-head">
        <p className="section-kicker">Trip planner</p>
        <h2>Build your day-by-day route</h2>
        <p className="panel-lead">Pick a hotel, choose dates, add places you care about. We handle the safe order.</p>
      </div>

      <section className="card">
        <div className="card-title-row">
          <div>
            <p className="step">1 · Stay</p>
            <label htmlFor="base-search" className="card-label">Hotel / base location</label>
          </div>
          <button id="pick-hotel-map" type="button" className={`mini-btn ${pickMode === 'hotel' ? 'active' : ''}`} onClick={() => setPickMode(pickMode === 'hotel' ? 'none' : 'hotel')}>Pick on map</button>
        </div>
        <input id="base-search" type="search" placeholder="Search hotel or area…" autoComplete="off" value={hotelQuery} onChange={(e) => setHotelQuery(e.target.value)} />
        <ul id="geocode-results" className="results" role="listbox" aria-label="Location search results">
          {hotelResults.map((r, i) => <li key={`${r.name}-${i}`}><button type="button" role="option" onClick={() => onPickHotel(r)}>{r.name}{r.admin1 ? ` · ${r.admin1}` : ''}</button></li>)}
        </ul>
        <p className="picked-line">{base.label} ({Number(base.lat).toFixed(4)}, {Number(base.lon).toFixed(4)})</p>
        <input id="base-lat" type="hidden" value={base.lat} readOnly />
        <input id="base-lon" type="hidden" value={base.lon} readOnly />
      </section>

      <section className="card">
        <p className="step">2 · Dates & travel</p>
        <div className="grid-2">
          <div><label htmlFor="start-date">Start date</label><input id="start-date" type="date" required value={startDate} min={todayOffset(0)} onChange={(e) => { setStartDate(e.target.value); if (endDate < e.target.value) setEndDate(e.target.value) }} /></div>
          <div><label htmlFor="end-date">End date</label><input id="end-date" type="date" required value={endDate} min={startDate} onChange={(e) => setEndDate(e.target.value)} /></div>
        </div>
        <input id="start-ts" type="hidden" value={`${startDate}T${dailyStart}`} readOnly />
        <input id="end-ts" type="hidden" value={`${endDate}T${dailyEnd}`} readOnly />
        <label htmlFor="transport-mode">Travel mode</label>
        <div className="mode-grid" id="mode-grid">
          {MODES.map(([value, label]) => (
            <label className="mode-chip" key={value}><input type="radio" name="transport-mode" value={value} checked={transportMode === value} onChange={() => setTransportMode(value)} /><span>{label}</span></label>
          ))}
        </div>
        <p className="hint">Travel times adjust for the selected mode.</p>
      </section>

      <section className="card">
        <div className="card-title-row">
          <div>
            <p className="step">3 · Places to visit</p>
            <label htmlFor="place-search" className="card-label">Add stops</label>
          </div>
          <button id="pick-stop-map" type="button" className={`mini-btn ${pickMode === 'stop' ? 'active' : ''}`} onClick={() => setPickMode(pickMode === 'stop' ? 'none' : 'stop')}>Add from map</button>
        </div>
        <input id="place-search" type="search" placeholder="Search a place to add…" autoComplete="off" value={placeQuery} onChange={(e) => setPlaceQuery(e.target.value)} />
        <ul id="place-results" className="results" role="listbox" aria-label="Place search results">
          {placeResults.map((r, i) => <li key={`${r.name}-${i}`}><button type="button" role="option" onClick={() => onPickStop(r)}>{r.name}{r.admin1 ? ` · ${r.admin1}` : ''}</button></li>)}
        </ul>
        <div id="selected-places" className="selected-places" aria-live="polite">
          {selectedPlaces.map((p) => (
            <div className="place-pill" key={p.id}>
              <div>
                <div className="place-pill-name">{p.name}</div>
                <div className="place-pill-meta">{p.sourceLabel || 'Custom stop'} · {Number(p.lat).toFixed(4)}, {Number(p.lon).toFixed(4)}</div>
              </div>
              <button type="button" onClick={() => onRemovePlace(p.id)}>Remove</button>
            </div>
          ))}
        </div>
        <p className="hint">Search and add, or click the map after “Add from map”.</p>
      </section>

      <section className="card">
        <p className="step">4 · Interests</p>
        <div className="checks">
          {INTERESTS.map(([value, label]) => (
            <label className="check-pill" key={value}><input type="checkbox" name="interest" value={value} checked={interests.has(value)} onChange={() => onToggleInterest(value)} /><span>{label}</span></label>
          ))}
        </div>
      </section>

      <details className="advanced">
        <summary>Advanced options</summary>
        <div className="advanced-body">
          <div className="grid-2">
            <div><label htmlFor="daily-start">Day starts</label><input id="daily-start" type="time" value={dailyStart} onChange={(e) => setDailyStart(e.target.value)} /></div>
            <div><label htmlFor="daily-end">Day ends</label><input id="daily-end" type="time" value={dailyEnd} onChange={(e) => setDailyEnd(e.target.value)} /></div>
          </div>
          <div className="grid-2">
            <div><label htmlFor="pace">Pace</label><select id="pace" value={pace} onChange={(e) => setPace(e.target.value)}><option value="relaxed">Relaxed</option><option value="normal">Normal</option><option value="packed">Packed</option></select></div>
            <div><label htmlFor="max-drive">Max travel per day (min)</label><input id="max-drive" type="number" min="15" step="15" value={maxDrive} onChange={(e) => setMaxDrive(e.target.value)} /></div>
          </div>
        </div>
      </details>

      <button id="plan-button" className="primary" type="submit">
        <span>Plan trip</span>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5 12h14m-6-5 5 5-5 5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"/></svg>
      </button>
      <p id="form-status" className="status-text" role="status" aria-live="polite">{status}</p>
    </form>
  )
}
