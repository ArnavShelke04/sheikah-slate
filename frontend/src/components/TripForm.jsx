import { todayOffset } from '../lib/time'

const INTERESTS = [
  ['viewpoint', 'Viewpoints'],
  ['museum', 'Museums'],
  ['temple', 'Temples'],
  ['fort', 'Forts'],
  ['nature_reserve', 'Nature'],
  ['waterfall', 'Waterfalls'],
]

const DIETS = [
  ['any', 'Any'],
  ['veg', 'Veg'],
  ['non_veg', 'Non-veg'],
]

const MODES = [
  ['car', 'Car'],
  ['van', 'Van'],
  ['bus', 'Bus'],
  ['bike', 'Bike'],
  ['scooter', 'Scooter'],
]

const PRESETS = [
  { name: 'Dehradun', lat: 30.3165, lon: 78.0322 },
  { name: 'Mussoorie', lat: 30.4598, lon: 78.0644 },
  { name: 'Shimla', lat: 31.1048, lon: 77.1734 },
  { name: 'Nainital', lat: 29.3803, lon: 79.4636 },
  { name: 'Rishikesh', lat: 30.0869, lon: 78.2676 },
]

export default function TripForm(props) {
  const {
    base, hotelQuery, setHotelQuery, hotelResults, onPickHotel, onPickPreset,
    startDate, setStartDate, endDate, setEndDate, transportMode, setTransportMode,
    placeQuery, setPlaceQuery, placeResults, onPickStop, selectedPlaces, onRemovePlace,
    interests, onToggleInterest, diet, setDiet, dailyStart, setDailyStart, dailyEnd, setDailyEnd,
    pace, setPace, maxDrive, setMaxDrive, onSubmit, submitting, status,
  } = props

  return (
    <form id="trip-form" className="trip-form" onSubmit={onSubmit}>
      <div className="panel-head">
        <p className="section-kicker">Step 1 · Configure trip</p>
        <h2>Where are you heading?</h2>
        <p className="panel-lead">
          Choose a hill-state base location, travel dates, and interests to generate a live hazard-aware route.
        </p>
      </div>

      <section className="card">
        <p className="step">1 · Base Location</p>
        <label htmlFor="base-search" className="card-label">
          Search hotel or city (Uttarakhand &amp; Himachal Pradesh)
        </label>
        <input
          id="base-search"
          type="search"
          placeholder="Search Dehradun, Mussoorie, Shimla, Nainital…"
          autoComplete="off"
          value={hotelQuery}
          onChange={(e) => setHotelQuery(e.target.value)}
        />
        <div className="preset-row" role="group" aria-label="Quick hill-state presets">
          {PRESETS.map((preset) => (
            <button
              key={preset.name}
              type="button"
              className={`preset-btn ${Math.abs(base.lat - preset.lat) < 0.01 && Math.abs(base.lon - preset.lon) < 0.01 ? 'active' : ''}`}
              data-name={preset.name}
              data-lat={preset.lat}
              data-lon={preset.lon}
              onClick={() => onPickPreset(preset)}
            >
              {preset.name}
            </button>
          ))}
        </div>
        <ul id="geocode-results" className="results" role="listbox" aria-label="Location search results">
          {hotelResults.map((r, i) => (
            <li key={`${r.name}-${i}`}>
              <button type="button" role="option" onClick={() => onPickHotel(r)}>
                {r.name}
                {r.admin1 ? ` · ${r.admin1}` : ''}
                {r.country ? ` (${r.country})` : ''}
              </button>
            </li>
          ))}
        </ul>
        <p className="picked-line">
          Selected base: <strong>{base.label}</strong> ({Number(base.lat).toFixed(4)}, {Number(base.lon).toFixed(4)})
        </p>
        <input id="base-lat" type="hidden" value={base.lat} readOnly />
        <input id="base-lon" type="hidden" value={base.lon} readOnly />
      </section>

      <section className="card">
        <p className="step">2 · Dates &amp; Travel Mode</p>
        <div className="grid-2">
          <div>
            <label htmlFor="start-date">Start date</label>
            <input
              id="start-date"
              type="date"
              required
              value={startDate}
              min={todayOffset(0)}
              onChange={(e) => {
                setStartDate(e.target.value)
                if (endDate < e.target.value) setEndDate(e.target.value)
              }}
            />
          </div>
          <div>
            <label htmlFor="end-date">End date</label>
            <input
              id="end-date"
              type="date"
              required
              value={endDate}
              min={startDate}
              onChange={(e) => setEndDate(e.target.value)}
            />
          </div>
        </div>
        <input id="start-ts" type="hidden" value={`${startDate}T${dailyStart}`} readOnly />
        <input id="end-ts" type="hidden" value={`${endDate}T${dailyEnd}`} readOnly />

        <label htmlFor="mode-grid">Travel mode</label>
        <div className="mode-grid" id="mode-grid">
          {MODES.map(([value, label]) => (
            <label className="mode-chip" key={value}>
              <input
                type="radio"
                name="transport-mode"
                value={value}
                checked={transportMode === value}
                onChange={() => setTransportMode(value)}
              />
              <span>{label}</span>
            </label>
          ))}
        </div>
        <p className="hint">Estimated drive speeds adapt for road and vehicle type.</p>
      </section>

      <section className="card">
        <p className="step">3 · Must-Visit Stops (Optional)</p>
        <label htmlFor="place-search" className="card-label">Add specific places</label>
        <input
          id="place-search"
          type="search"
          placeholder="Search a specific temple, viewpoint, or town…"
          autoComplete="off"
          value={placeQuery}
          onChange={(e) => setPlaceQuery(e.target.value)}
        />
        <ul id="place-results" className="results" role="listbox" aria-label="Place search results">
          {placeResults.map((r, i) => (
            <li key={`${r.name}-${i}`}>
              <button type="button" role="option" onClick={() => onPickStop(r)}>
                {r.name}{r.admin1 ? ` · ${r.admin1}` : ''}
              </button>
            </li>
          ))}
        </ul>
        <div id="selected-places" className="selected-places" aria-live="polite">
          {selectedPlaces.map((p) => (
            <div className="place-pill" key={p.id}>
              <div>
                <div className="place-pill-name">{p.name}</div>
                <div className="place-pill-meta">
                  {p.sourceLabel || 'Custom stop'} · {Number(p.lat).toFixed(4)}, {Number(p.lon).toFixed(4)}
                </div>
              </div>
              <button type="button" onClick={() => onRemovePlace(p.id)}>Remove</button>
            </div>
          ))}
        </div>
      </section>

      <section className="card">
        <p className="step">4 · Interests</p>
        <div className="checks">
          {INTERESTS.map(([value, label]) => (
            <label className="check-pill" key={value}>
              <input
                type="checkbox"
                name="interest"
                value={value}
                checked={interests.has(value)}
                onChange={() => onToggleInterest(value)}
              />
              <span>{label}</span>
            </label>
          ))}
        </div>
        <div className="diet-block">
          <p className="card-label">Lunch preference</p>
          <div className="diet-grid" role="radiogroup" aria-label="Lunch diet preference">
            {DIETS.map(([value, label]) => (
              <label className="diet-chip" key={value}>
                <input
                  type="radio"
                  name="diet"
                  value={value}
                  checked={diet === value}
                  onChange={() => setDiet(value)}
                />
                <span>{label}</span>
              </label>
            ))}
          </div>
          <p className="hint">
            We suggest a lunch stop near your midday route. Untagged places are shown as
            “veg options unverified”.
          </p>
        </div>
      </section>

      <details className="advanced">
        <summary>Advanced schedule &amp; drive limits</summary>
        <div className="advanced-body">
          <div className="grid-2">
            <div>
              <label htmlFor="daily-start">Day starts</label>
              <input
                id="daily-start"
                type="time"
                value={dailyStart}
                onChange={(e) => setDailyStart(e.target.value)}
              />
            </div>
            <div>
              <label htmlFor="daily-end">Day ends</label>
              <input
                id="daily-end"
                type="time"
                value={dailyEnd}
                onChange={(e) => setDailyEnd(e.target.value)}
              />
            </div>
          </div>
          <div className="grid-2">
            <div>
              <label htmlFor="pace">Pace</label>
              <select id="pace" value={pace} onChange={(e) => setPace(e.target.value)}>
                <option value="relaxed">Relaxed</option>
                <option value="normal">Normal</option>
                <option value="packed">Packed</option>
              </select>
            </div>
            <div>
              <label htmlFor="max-drive">Max daily drive (min)</label>
              <input
                id="max-drive"
                type="number"
                min="15"
                step="15"
                value={maxDrive}
                onChange={(e) => setMaxDrive(e.target.value)}
              />
            </div>
          </div>
        </div>
      </details>

      <button id="plan-button" className="primary" type="submit" disabled={submitting}>
        <span>{submitting ? 'Building itinerary…' : 'Plan trip'}</span>
        {!submitting ? (
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="M5 12h14m-6-5 5 5-5 5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
          </svg>
        ) : null}
      </button>
      <p id="form-status" className="status-text" role="status" aria-live="polite">{status}</p>
    </form>
  )
}
