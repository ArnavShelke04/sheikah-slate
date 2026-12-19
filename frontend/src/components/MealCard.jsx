import { useEffect, useState } from 'react'
import { fetchEateries } from '../lib/api'
import { fmtTime } from '../lib/time'

function dietTag(meal) {
  const eatery = meal.eatery
  if (!eatery) return ''
  const tag = String(eatery.diet_veg || 'unknown').toLowerCase()
  if (meal.diet === 'veg') {
    if (meal.diet_match === 'unverified' || tag === 'unknown') return 'veg options unverified'
    if (tag === 'only') return 'Pure veg'
    if (tag === 'yes') return 'Veg friendly'
  }
  if (meal.diet === 'non_veg') {
    if (meal.diet_match === 'unverified' || tag === 'unknown') return 'non-veg options unverified'
    if (tag === 'no') return 'Non-veg'
  }
  if (tag === 'only') return 'Veg only'
  if (tag === 'no') return 'Non-veg'
  if (tag === 'yes') return 'Veg available'
  return ''
}

function priceDistance(eatery) {
  if (!eatery || eatery.distance_km === null || eatery.distance_km === undefined) return ''
  const km = Number(eatery.distance_km)
  if (Number.isNaN(km)) return ''
  return km < 1 ? `${Math.round(km * 1000)} m from lunch anchor` : `${km.toFixed(1)} km from lunch anchor`
}

export function MealChangePanel({
  meal,
  plan,
  dayIndex,
  onClose,
  onChangeMeal,
  canEdit,
  mealPickCoords,
  onStartMealPick,
}) {
  const [query, setQuery] = useState('')
  const [results, setResults] = useState([])
  const [searchError, setSearchError] = useState('')
  const [searching, setSearching] = useState(false)
  const [customName, setCustomName] = useState('')
  const [customLat, setCustomLat] = useState('')
  const [customLon, setCustomLon] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const center = meal?.eatery
    ? { lat: meal.eatery.lat, lon: meal.eatery.lon }
    : plan?.stops?.[0]
      ? { lat: plan.stops[0].lat, lon: plan.stops[0].lon }
      : plan?.base_lat !== undefined
        ? { lat: plan.base_lat, lon: plan.base_lon }
        : null

  useEffect(() => {
    if (!canEdit) return
    let cancelled = false
    const trimmed = query.trim()
    const timer = setTimeout(async () => {
      if (!center) return
      setSearching(true)
      setSearchError('')
      try {
        const params = { lat: center.lat, lon: center.lon }
        if (trimmed) params.q = trimmed
        if (meal?.diet && meal.diet !== 'any') params.diet = meal.diet
        const rows = await fetchEateries(params)
        if (!cancelled) setResults(Array.isArray(rows) ? rows.slice(0, 8) : [])
      } catch (err) {
        if (!cancelled) setSearchError(err.message)
      } finally {
        if (!cancelled) setSearching(false)
      }
    }, 250)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [query, canEdit, center?.lat, center?.lon, meal?.diet])

  useEffect(() => {
    if (mealPickCoords && Number(mealPickCoords.day_index) === Number(dayIndex)) {
      if (mealPickCoords.lat !== null && mealPickCoords.lat !== undefined) {
        setCustomLat(Number(mealPickCoords.lat).toFixed(5))
        setCustomLon(Number(mealPickCoords.lon).toFixed(5))
      }
    }
  }, [mealPickCoords, dayIndex])

  if (!canEdit) return null

  async function submit(payload) {
    setBusy(true)
    setError('')
    try {
      await onChangeMeal(dayIndex, payload)
      onClose?.()
    } catch (err) {
      setError(err.message || 'Could not change lunch')
    } finally {
      setBusy(false)
    }
  }

  function submitCustom(e) {
    e.preventDefault()
    const lat = Number(customLat)
    const lon = Number(customLon)
    if (!customName.trim()) {
      setError('Enter the restaurant name.')
      return
    }
    if (!Number.isFinite(lat) || !Number.isFinite(lon) || !customLat.trim() || !customLon.trim()) {
      setError('Enter valid latitude and longitude, or pick a point on the map.')
      return
    }
    submit({ custom_eatery: { name: customName.trim(), lat, lon } })
  }

  const alternatives = meal?.alternatives || []

  return (
    <div className="meal-change-panel" aria-label={`Change lunch on day ${Number(dayIndex) + 1}`}>
      <div className="meal-panel-head">
        <strong>{`Change lunch · Day ${Number(dayIndex) + 1}`}</strong>
        <button type="button" className="text-btn" onClick={onClose}>
          Close
        </button>
      </div>

      {alternatives.length > 0 ? (
        <div className="meal-option-group">
          <p className="meal-panel-label">Runners-up</p>
          <div className="meal-option-list">
            {alternatives.map((alt) => (
              <button
                type="button"
                className="meal-option"
                key={alt.id}
                disabled={busy}
                onClick={() => submit({ eatery_id: alt.id })}
              >
                <span className="meal-option-name">{alt.name}</span>
                <span className="meal-option-meta">
                  {[
                    dietTag({ diet: meal?.diet, diet_match: alt.diet_match, eatery: alt }) ||
                      (alt.diet_veg && alt.diet_veg !== 'unknown'
                        ? alt.diet_veg === 'only'
                          ? 'Veg only'
                          : alt.diet_veg === 'no'
                            ? 'Non-veg'
                            : 'Veg available'
                        : ''),
                    priceDistance(alt),
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </span>
              </button>
            ))}
          </div>
        </div>
      ) : null}

      <div className="meal-option-group">
        <label className="meal-panel-label" htmlFor={`meal-search-${dayIndex}`}>
          Search nearby restaurants
        </label>
        {center ? (
          <input
            id={`meal-search-${dayIndex}`}
            type="search"
            placeholder="Search by name…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            autoComplete="off"
          />
        ) : (
          <p className="hint">Restaurant search needs a map point for this day.</p>
        )}
        {searching ? <p className="hint">Searching…</p> : null}
        {searchError ? <p className="meal-error">{searchError}</p> : null}
        {results.length > 0 ? (
          <ul className="meal-results">
            {results.map((row) => (
              <li key={row.id}>
                <button
                  type="button"
                  disabled={busy || Number(row.id) === Number(meal?.eatery?.id)}
                  onClick={() => submit({ eatery_id: row.id })}
                >
                  <span>{row.name}</span>
                  <span className="meal-option-meta">
                    {[
                      row.distance_km !== null && row.distance_km !== undefined
                        ? `${Number(row.distance_km).toFixed(1)} km`
                        : '',
                      row.diet_veg === 'only'
                        ? 'Veg only'
                        : row.diet_veg === 'no'
                          ? 'Non-veg'
                          : row.diet_veg === 'yes'
                            ? 'Veg available'
                            : 'diet unverified',
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        ) : !searching && query.trim().length >= 2 ? (
          <p className="hint">No nearby restaurants match that name.</p>
        ) : null}
      </div>

      <form className="custom-eatery-form" onSubmit={submitCustom}>
        <p className="meal-panel-label">Add my own</p>
        <input
          type="text"
          placeholder="Restaurant name"
          value={customName}
          onChange={(e) => setCustomName(e.target.value)}
          aria-label="Custom restaurant name"
        />
        <div className="grid-2">
          <input
            type="number"
            step="any"
            placeholder="Latitude"
            value={customLat}
            onChange={(e) => setCustomLat(e.target.value)}
            aria-label="Custom restaurant latitude"
          />
          <input
            type="number"
            step="any"
            placeholder="Longitude"
            value={customLon}
            onChange={(e) => setCustomLon(e.target.value)}
            aria-label="Custom restaurant longitude"
          />
        </div>
        <div className="custom-form-actions">
          <button
            type="button"
            className="ghost-btn"
            onClick={() => onStartMealPick?.(dayIndex)}
          >
            Pick on map
          </button>
          <button type="submit" className="mini-btn active" disabled={busy}>
            {busy ? 'Saving…' : 'Use this restaurant'}
          </button>
        </div>
      </form>

      <div className="meal-panel-actions">
        <button
          type="button"
          className="text-btn"
          disabled={busy}
          onClick={() => submit({ eatery_id: null })}
        >
          Reset to automatic pick
        </button>
      </div>
      {error ? (
        <p className="meal-error" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  )
}

export default function MealCard({
  meal,
  plan,
  dayIndex,
  readOnly,
  canEdit,
  onChangeMeal,
  mealPickCoords,
  onStartMealPick,
}) {
  const [open, setOpen] = useState(false)
  const eatery = meal?.eatery || null
  const tag = dietTag(meal || {})
  const caption = meal?.snack_needed ? 'Snack advice' : 'Lunch stop'
  const sourceLabel = meal?.source === 'manual' ? 'Your choice' : 'Suggested'

  return (
    <article
      className={`meal-card ${meal?.snack_needed ? 'snack' : 'lunch'}`}
      data-day-index={dayIndex}
      aria-label={`${caption} on day ${Number(dayIndex) + 1}`}
    >
      <div className="meal-time">
        <span className="meal-icon" aria-hidden="true">
          {meal?.snack_needed ? '🥤' : '🍽'}
        </span>
        <span className="meal-time-text">
          {meal?.lunch_start
            ? `${fmtTime(meal.lunch_start).slice(-5)} – ${fmtTime(meal.lunch_end).slice(-5)}`
            : 'Time flexible'}
        </span>
      </div>

      <div className="meal-body">
        <div className="meal-head">
          <div>
            <p className="meal-kicker">{caption}</p>
            <p className="meal-title">
              {eatery ? eatery.name : 'No lunch restaurant picked'}
            </p>
          </div>
          {eatery ? (
            <span className={`chip meal-source ${meal?.source === 'manual' ? 'manual' : 'auto'}`}>
              {sourceLabel}
            </span>
          ) : null}
        </div>

        {eatery ? (
          <>
            <div className="meal-meta">
              {[
                eatery.cuisine,
                eatery.amenity,
                priceDistance(eatery),
                eatery.opening_hours,
              ]
                .filter(Boolean)
                .join(' · ')}
            </div>
            <div className="meal-badges">
              {tag ? (
                <span className={`diet-badge ${tag.includes('unverified') ? 'unverified' : 'verified'}`}>
                  {tag}
                </span>
              ) : null}
            </div>
          </>
        ) : null}

        {meal?.snack_reason ? (
          <p className="meal-tip">
            {meal.snack_needed ? '' : 'Reminder: '}
            {meal.snack_reason}
          </p>
        ) : null}

        {!readOnly && canEdit ? (
          <div className="meal-actions">
            <button
              type="button"
              className="mini-btn"
              onClick={() => setOpen((value) => !value)}
              aria-expanded={open}
            >
              {open ? 'Hide options' : 'Change restaurant'}
            </button>
          </div>
        ) : null}

        {open && !readOnly && canEdit ? (
          <MealChangePanel
            meal={meal}
            plan={plan}
            dayIndex={dayIndex}
            onClose={() => setOpen(false)}
            onChangeMeal={onChangeMeal}
            canEdit={canEdit}
            mealPickCoords={mealPickCoords}
            onStartMealPick={onStartMealPick}
          />
        ) : null}
      </div>
    </article>
  )
}
