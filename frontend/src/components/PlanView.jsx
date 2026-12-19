import { useState } from 'react'
import { fmtTime } from '../lib/time'
import MealCard, { MealChangePanel } from './MealCard'
import SharePanel from './SharePanel'

const modeLabel = (mode) =>
  ({ car: 'Car', van: 'Van', bus: 'Bus', bike: 'Bike', scooter: 'Scooter' }[mode] || mode)

function mealByDay(plan) {
  const map = new Map()
  ;(plan?.meals || []).forEach((meal) => {
    map.set(Number(meal.day_index) || 0, meal)
  })
  return map
}

function mealTitle(meal, dayIndex) {
  if (!meal) return `Day ${dayIndex + 1} lunch`
  if (meal.eatery) return meal.eatery.name
  return 'Snack advice'
}

export default function PlanView({
  plan,
  banner,
  highlights,
  prevStops,
  onBackHome,
  readOnly = false,
  user = null,
  onChangeMeal,
  mealPickCoords,
  onStartMealPick,
}) {
  const [showAllExcluded, setShowAllExcluded] = useState(false)
  const [advancedDay, setAdvancedDay] = useState(null)

  const grouped = new Map()
  ;(plan?.stops || []).forEach((s) => {
    const d = Number(s.day_index) || 0
    if (!grouped.has(d)) grouped.set(d, [])
    grouped.get(d).push(s)
  })
  const meals = mealByDay(plan)
  meals.forEach((_meal, day) => {
    if (!grouped.has(day)) grouped.set(day, [])
  })
  const days = Array.from(grouped.entries()).sort((a, b) => a[0] - b[0])
  const excluded = plan?.not_included || []
  const notices = plan?.notices || []
  const visibleExcluded = showAllExcluded ? excluded : excluded.slice(0, 15)
  const canEditMeals = !readOnly && Boolean(user) && typeof onChangeMeal === 'function'
  const hasBase =
    plan && Number.isFinite(Number(plan.base_lat)) && Number.isFinite(Number(plan.base_lon))

  const driveLimited = excluded.filter(
    (entry) =>
      String(entry.reason || '').includes('daily driving limit') ||
      String(entry.reason || '').includes('outside candidate limit'),
  ).length
  const hazardBlocked = excluded.filter((entry) =>
    String(entry.reason || '').includes('blocked'),
  ).length

  let emptyMessage = 'No safe stops are scheduled for this trip.'
  if (plan && days.length === 0) {
    if (driveLimited > 0 && hazardBlocked === 0) {
      emptyMessage = hasBase
        ? `No stops fit within your daily driving limit from (${Number(plan.base_lat).toFixed(2)}, ${Number(plan.base_lon).toFixed(2)}). Seeded attractions cover Uttarakhand & Himachal Pradesh — try a hill-state base or raise Max daily drive.`
        : 'No stops fit within your daily driving limit. Try a hill-state base or raise Max daily drive.'
    } else if (hazardBlocked > 0) {
      emptyMessage =
        'No safe stops are available in this window due to active hazard alerts; check the district risk map or try another date or base.'
    }
  }

  function dayItems(day, stops) {
    const meal = meals.get(day)
    const items = stops
      .slice()
      .sort((a, b) => Number(a.seq) - Number(b.seq))
      .map((stop) => ({ type: 'stop', time: stop.arrive_ts, seq: Number(stop.seq), stop }))
    if (meal) {
      items.push({
        type: 'meal',
        time: meal.lunch_start || '9999-12-31T23:59:59',
        seq: Number.MAX_SAFE_INTEGER,
        meal,
      })
    }
    return items.sort((a, b) => {
      const timeCmp = String(a.time || '').localeCompare(String(b.time || ''))
      if (timeCmp !== 0) return timeCmp
      return a.seq - b.seq
    })
  }

  const summaryParts = plan
    ? [
        `Trip #${plan.id}`,
        `v${plan.version}`,
        modeLabel(plan.transport_mode || 'car'),
        plan.pace ? `${plan.pace} pace` : null,
        readOnly
          ? 'shared view'
          : plan.routing_estimated === undefined
            ? null
            : plan.routing_estimated
              ? 'estimated route'
              : 'live routing',
      ].filter(Boolean)
    : []

  return (
    <>
      {readOnly ? (
        <div id="shared-banner" className="shared-banner" role="status">
          <span className="shared-banner-dot" aria-hidden="true" />
          <span>Shared itinerary, view only</span>
        </div>
      ) : null}

      <section id="plan-summary" className="plan-summary" aria-live="polite">
        {plan ? (
          <div className="summary-card">
            <div className="summary-meta">{summaryParts.join(' · ')}</div>
            <div className="summary-count">
              {`${(plan.stops || []).length} stop${(plan.stops || []).length === 1 ? '' : 's'} across ${days.length || 0} day${days.length === 1 ? '' : 's'}`}
            </div>
          </div>
        ) : null}
      </section>

      <SharePanel user={user} plan={plan} readOnly={readOnly} />

      <div
        id="live-banner"
        className={`banner ${banner.danger ? 'danger' : ''}`}
        role="status"
        aria-live="assertive"
        hidden={!banner.show}
      >
        {banner.text}
      </div>

      <section id="change-highlights" className="change-highlights" aria-live="polite">
        {highlights.added.length > 0 ? (
          <div className="added">
            {`Added: ${highlights.added
              .map((id) => (plan?.stops || []).find((s) => Number(s.place_id) === id)?.name || `#${id}`)
              .join(', ')}`}
          </div>
        ) : null}
        {highlights.removed.length > 0 ? (
          <div className="removed">
            {`Removed: ${highlights.removed.map((id) => prevStops.get(id)?.name || `#${id}`).join(', ')}`}
          </div>
        ) : null}
      </section>

      <section id="itinerary-list" className="itinerary-list" aria-label="Day-by-day plan">
        {plan && days.length === 0 ? (
          <div className="empty-plan-box">
            <p>{emptyMessage}</p>
            {onBackHome && !readOnly ? (
              <button type="button" className="ghost-btn" onClick={onBackHome}>
                Adjust location or limits
              </button>
            ) : null}
          </div>
        ) : null}

        {days.map(([day, stops]) => {
          const meal = meals.get(day)
          return (
            <section className="day-card" key={day}>
              <h3>{`Day ${day + 1}`}</h3>
              {dayItems(day, stops).map((item) =>
                item.type === 'meal' ? (
                  <MealCard
                    key={`meal-${day}`}
                    meal={item.meal}
                    plan={plan}
                    dayIndex={day}
                    readOnly={readOnly}
                    canEdit={canEditMeals}
                    onChangeMeal={onChangeMeal}
                    mealPickCoords={mealPickCoords}
                    onStartMealPick={onStartMealPick}
                  />
                ) : (
                  <article
                    className={`stop-card ${highlights.added.includes(Number(item.stop.place_id)) ? 'added-highlight' : ''} ${item.stop.frozen ? 'frozen' : ''}`}
                    data-place-id={item.stop.place_id}
                    key={`${item.stop.place_id}-${item.stop.seq}`}
                  >
                    <span className="stop-num">{String(Number(item.stop.seq) + 1)}</span>
                    <div className="stop-body">
                      <div>
                        <span className="stop-name">{item.stop.name}</span>{' '}
                        <span className={`chip ${item.stop.status || 'open'}`}>{item.stop.status || 'open'}</span>
                      </div>
                      <div className="stop-meta">
                        {`${fmtTime(item.stop.arrive_ts)} – ${fmtTime(item.stop.depart_ts)} · ${item.stop.category}${item.stop.frozen ? ' · frozen' : ''}`}
                      </div>
                      {(item.stop.reasons || []).length > 0 ? (
                        <ul className="reasons">
                          {item.stop.reasons.map((r, i) => (
                            <li key={i}>{r}</li>
                          ))}
                        </ul>
                      ) : null}
                    </div>
                  </article>
                ),
              )}
              {!meal && stops.length === 0 ? <p className="hint">No stops planned for this day.</p> : null}
            </section>
          )
        })}
      </section>

      {plan && meals.size > 0 ? (
        <details className="advanced meals-advanced">
          <summary>Meals (advanced)</summary>
          <div className="advanced-body">
            {Array.from(meals.entries())
              .sort((a, b) => a[0] - b[0])
              .map(([day, meal]) => (
                <div className="meal-advanced-row" key={`adv-meal-${day}`}>
                  <div className="meal-advanced-main">
                    <span className="meal-kicker">{`Day ${day + 1}`}</span>
                    <span className="meal-advanced-title">{mealTitle(meal, day)}</span>
                    <span className="meal-option-meta">
                      {meal.lunch_start
                        ? `${fmtTime(meal.lunch_start).slice(-5)} – ${fmtTime(meal.lunch_end).slice(-5)}`
                        : 'Lunch time flexible'}
                      {meal.eatery ? ` · ${meal.source === 'manual' ? 'Your choice' : 'Suggested'}` : ''}
                    </span>
                  </div>
                  {canEditMeals ? (
                    <button
                      type="button"
                      className="mini-btn"
                      onClick={() => setAdvancedDay(advancedDay === day ? null : day)}
                      aria-expanded={advancedDay === day}
                    >
                      {advancedDay === day ? 'Hide' : 'Change restaurant'}
                    </button>
                  ) : null}
                  {advancedDay === day && canEditMeals ? (
                    <MealChangePanel
                      meal={meal}
                      plan={plan}
                      dayIndex={day}
                      onClose={() => setAdvancedDay(null)}
                      onChangeMeal={onChangeMeal}
                      canEdit={canEditMeals}
                      mealPickCoords={mealPickCoords}
                      onStartMealPick={onStartMealPick}
                    />
                  ) : null}
                </div>
              ))}
          </div>
        </details>
      ) : null}

      <section id="not-included" className="not-included" aria-label="Places not included">
        {excluded.length + notices.length > 0 ? (
          <>
            <h3>{excluded.length ? `Not included (${excluded.length})` : 'Notices'}</h3>
            <ul>
              {visibleExcluded.map((entry, i) => (
                <li key={`ni-${i}`}>{`${entry.name || 'Place'}: ${entry.reason}`}</li>
              ))}
              {notices.map((notice, i) => (
                <li key={`n-${i}`}>{notice}</li>
              ))}
            </ul>
            {excluded.length > 15 && !showAllExcluded ? (
              <button
                type="button"
                className="ghost-btn show-more-btn"
                onClick={() => setShowAllExcluded(true)}
              >
                {`Show all ${excluded.length} excluded places`}
              </button>
            ) : null}
          </>
        ) : null}
      </section>
    </>
  )
}
