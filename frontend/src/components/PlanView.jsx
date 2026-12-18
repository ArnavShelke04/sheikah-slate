import { fmtTime } from '../lib/time'

const modeLabel = (mode) => ({ car: 'Car', van: 'Van', bus: 'Bus', bike: 'Bike', scooter: 'Scooter' }[mode] || mode)

export default function PlanView({ plan, banner, highlights, prevStops }) {
  const grouped = new Map()
  ;(plan?.stops || []).forEach((s) => {
    const d = Number(s.day_index) || 0
    if (!grouped.has(d)) grouped.set(d, [])
    grouped.get(d).push(s)
  })
  const days = Array.from(grouped.entries()).sort((a, b) => a[0] - b[0])

  return (
    <>
      <section id="plan-summary" className="plan-summary" aria-live="polite">
        {plan ? <div>{`Trip #${plan.id} · v${plan.version} · ${modeLabel(plan.transport_mode || 'car')} · ${plan.pace} pace · ${plan.routing_estimated ? 'estimated travel times' : 'live routing'}`}</div> : null}
      </section>
      <div id="live-banner" className={`banner ${banner.danger ? 'danger' : ''}`} role="status" aria-live="assertive" hidden={!banner.show}>{banner.text}</div>
      <section id="change-highlights" className="change-highlights" aria-live="polite">
        {highlights.added.length > 0 ? <div className="added">{`Added: ${highlights.added.map((id) => (plan?.stops || []).find((s) => Number(s.place_id) === id)?.name || `#${id}`).join(', ')}`}</div> : null}
        {highlights.removed.length > 0 ? <div className="removed">{`Removed: ${highlights.removed.map((id) => prevStops.get(id)?.name || `#${id}`).join(', ')}`}</div> : null}
      </section>
      <section id="itinerary-list" className="itinerary-list" aria-label="Day-by-day plan">
        {plan && days.length === 0 ? <p>No safe stops are scheduled for this trip.</p> : null}
        {days.map(([day, stops]) => (
          <section className="day-card" key={day}>
            <h3>{`Day ${day + 1}`}</h3>
            {stops.sort((a, b) => Number(a.seq) - Number(b.seq)).map((stop) => (
              <article className={`stop-card ${highlights.added.includes(Number(stop.place_id)) ? 'added-highlight' : ''} ${stop.frozen ? 'frozen' : ''}`} data-place-id={stop.place_id} key={`${stop.place_id}-${stop.seq}`}>
                <span className="stop-num">{String(Number(stop.seq) + 1)}</span>
                <div className="stop-body">
                  <div><span className="stop-name">{stop.name}</span> <span className={`chip ${stop.status || 'open'}`}>{stop.status || 'open'}</span></div>
                  <div className="stop-meta">{`${fmtTime(stop.arrive_ts)} – ${fmtTime(stop.depart_ts)} · ${stop.category}${stop.frozen ? ' · frozen' : ''}`}</div>
                  {(stop.reasons || []).length > 0 ? <ul className="reasons">{stop.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul> : null}
                </div>
              </article>
            ))}
          </section>
        ))}
      </section>
      <section id="not-included" className="not-included" aria-label="Places not included">
        {((plan?.not_included?.length || 0) + (plan?.notices?.length || 0)) > 0 ? (
          <>
            <h3>Not included</h3>
            <ul>
              {(plan?.not_included || []).map((entry, i) => <li key={`ni-${i}`}>{`${entry.name || 'Place'}: ${entry.reason}`}</li>)}
              {(plan?.notices || []).map((notice, i) => <li key={`n-${i}`}>{notice}</li>)}
            </ul>
          </>
        ) : null}
      </section>
    </>
  )
}
