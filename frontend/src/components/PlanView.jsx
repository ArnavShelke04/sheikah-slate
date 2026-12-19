import { useState } from 'react'
import { fmtTime } from '../lib/time'

const modeLabel = (mode) =>
  ({ car: 'Car', van: 'Van', bus: 'Bus', bike: 'Bike', scooter: 'Scooter' }[mode] || mode)

const hmTime = (ts) => (ts ? String(ts).slice(11, 16) : '')

export default function PlanView({
  plan,
  banner,
  highlights,
  prevStops,
  onBackHome,
  readOnly = false,
}) {
  const [showAllExcluded, setShowAllExcluded] = useState(false)

  const grouped = new Map()
  ;(plan?.stops || []).forEach((s) => {
    const d = Number(s.day_index) || 0
    if (!grouped.has(d)) grouped.set(d, [])
    grouped.get(d).push(s)
  })
  const lunchByDay = new Map()
  ;(plan?.lunch_breaks || []).forEach((lb) => {
    lunchByDay.set(Number(lb.day_index) || 0, lb)
    if (!grouped.has(Number(lb.day_index) || 0) && (lb.allocated || lb.warning)) {
      grouped.set(Number(lb.day_index) || 0, [])
    }
  })
  const days = Array.from(grouped.entries()).sort((a, b) => a[0] - b[0])
  const excluded = plan?.not_included || []
  const notices = plan?.notices || []
  const visibleExcluded = showAllExcluded ? excluded : excluded.slice(0, 15)

  const driveLimited = excluded.filter(
    (entry) =>
      String(entry.reason || '').includes('daily driving limit') ||
      String(entry.reason || '').includes('outside candidate limit'),
  ).length
  const hazardBlocked = excluded.filter((entry) =>
    String(entry.reason || '').includes('blocked'),
  ).length

  let emptyMessage = 'No safe stops are scheduled for this trip.'
  if (plan && (plan?.stops || []).length === 0) {
    if (driveLimited > 0 && hazardBlocked === 0) {
      emptyMessage = `No stops fit within your daily driving limit from (${Number(plan.base_lat).toFixed(2)}, ${Number(plan.base_lon).toFixed(2)}). Seeded attractions cover Uttarakhand & Himachal Pradesh — try a hill-state base or raise Max daily drive.`
    } else if (hazardBlocked > 0) {
      emptyMessage =
        'No safe stops are available in this window due to active hazard alerts; check the district risk map or try another date or base.'
    }
  }

  return (
    <>
      <section id="plan-summary" className="plan-summary" aria-live="polite">
        {plan ? (
          <div className="summary-card">
            <div className="summary-meta">
              {`Trip #${plan.id} · v${plan.version} · ${modeLabel(plan.transport_mode || 'car')} · ${plan.pace} pace · ${plan.routing_estimated ? 'estimated route' : 'live routing'}`}
            </div>
            <div className="summary-count">
              {`${(plan.stops || []).length} stop${(plan.stops || []).length === 1 ? '' : 's'} across ${days.length || 0} day${days.length === 1 ? '' : 's'}`}
            </div>
          </div>
        ) : null}
      </section>

      <div
        id="live-banner"
        className={`banner ${banner.danger ? 'danger' : ''}`}
        role="status"
        aria-live="assertive"
        hidden={!banner.show}
      >
        {banner.text}
      </div>

      {notices.length > 0 ? (
        <section id="plan-notices" className="banner notice-banner" aria-label="Schedule notices">
          <strong>Trip notices</strong>
          <ul className="notice-list">
            {notices.map((notice, i) => (
              <li key={`notice-${i}`}>{notice}</li>
            ))}
          </ul>
        </section>
      ) : null}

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
        {plan && (plan?.stops || []).length === 0 ? (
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
          const lb = lunchByDay.get(day)
          const timeline = [
            ...stops.map((s) => ({ kind: 'stop', sortTs: String(s.arrive_ts), seq: Number(s.seq), data: s })),
            ...(lb && lb.allocated && lb.start_ts
              ? [{ kind: 'lunch', sortTs: String(lb.start_ts), seq: 99999, data: lb }]
              : []),
          ].sort((a, b) => a.sortTs.localeCompare(b.sortTs) || a.seq - b.seq)

          return (
            <section className="day-card" key={day}>
              <div className="day-card-head">
                <h3>{`Day ${day + 1}`}</h3>
                {lb?.day_date ? <span className="day-date">{lb.day_date}</span> : null}
              </div>

              {lb && !lb.allocated && lb.warning ? (
                <div className="lunch-warning-inline" role="note">
                  {lb.warning}
                </div>
              ) : null}

              {timeline.map((item) => {
                if (item.kind === 'lunch') {
                  return (
                    <div className="lunch-card" key={`lunch-${day}`}>
                      <span className="lunch-badge">Lunch break</span>
                      <span className="lunch-time">
                        {`${hmTime(item.data.start_ts)} – ${hmTime(item.data.end_ts)} · 60 min`}
                      </span>
                    </div>
                  )
                }
                const stop = item.data
                return (
                  <article
                    className={`stop-card ${highlights.added.includes(Number(stop.place_id)) ? 'added-highlight' : ''} ${stop.frozen ? 'frozen' : ''}`}
                    data-place-id={stop.place_id}
                    key={`${stop.place_id}-${stop.seq}`}
                  >
                    <span className="stop-num">{String(Number(stop.seq) + 1)}</span>
                    <div className="stop-body">
                      <div>
                        <span className="stop-name">{stop.name}</span>{' '}
                        <span className={`chip ${stop.status || 'open'}`}>{stop.status || 'open'}</span>
                      </div>
                      <div className="stop-meta">
                        {`${fmtTime(stop.arrive_ts)} – ${fmtTime(stop.depart_ts)} · ${stop.category}${stop.frozen ? ' · frozen' : ''}`}
                      </div>
                      {(stop.reasons || []).length > 0 ? (
                        <ul className="reasons">
                          {stop.reasons.map((r, i) => (
                            <li key={i}>{r}</li>
                          ))}
                        </ul>
                      ) : null}
                    </div>
                  </article>
                )
              })}
            </section>
          )
        })}
      </section>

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
