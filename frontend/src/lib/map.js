import L from 'leaflet'

if (typeof window !== 'undefined' && !window.L) {
  window.L = L
}

export function dayColor(i) {
  return ['#2a7a66', '#d97745', '#4f7ea8', '#8a6a9a', '#6b8f4a'][i % 5]
}

export function stopIcon(status, number) {
  const colors = { open: '#1f8f5f', caution: '#d89a1d', blocked: '#d45454' }
  const color = colors[status] || '#2a7a66'
  const html = `<span style="display:grid;place-items:center;width:28px;height:28px;border-radius:50%;background:${color};color:#fff;font:700 12px 'DM Sans',system-ui;border:2px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,.35)">${Number(number)}</span>`
  return L.divIcon({ html, className: '', iconSize: [28, 28], iconAnchor: [14, 14] })
}

export function dotIcon(color, size = 18) {
  return L.divIcon({
    className: '',
    iconSize: [size, size],
    iconAnchor: [size / 2, size / 2],
    html: `<span style="display:block;width:${size}px;height:${size}px;border-radius:50%;background:${color};border:${size > 16 ? 3 : 2}px solid #fff;box-shadow:0 2px 8px rgba(0,0,0,.35)"></span>`,
  })
}

export function restaurantIcon(highlighted = false) {
  const bg = highlighted ? '#7c2d12' : '#b45309'
  const size = highlighted ? 34 : 28
  const border = highlighted ? 3 : 2
  const svgSize = highlighted ? 18 : 15
  const html = `<span class="restaurant-pin-badge${highlighted ? ' is-focused' : ''}" style="display:grid;place-items:center;width:${size}px;height:${size}px;border-radius:8px;background:${bg};color:#fff;border:${border}px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,.35)"><svg width="${svgSize}" height="${svgSize}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 3v7a2 2 0 0 0 2 2h1a2 2 0 0 0 2-2V3"/><path d="M6.5 3v18"/><path d="M16 3c-1.8 0-3 1.7-3 4.2 0 1.9 1 3.3 2.3 3.7V21h1.4V3Z"/></svg></span>`
  return L.divIcon({
    html,
    className: 'restaurant-marker-icon',
    iconSize: [size, size],
    iconAnchor: [size / 2, size / 2],
    popupAnchor: [0, -Math.round(size / 2)],
  })
}

export function formatDistance(meters) {
  const m = Number(meters)
  if (!Number.isFinite(m) || m < 0) return ''
  if (m < 1000) return `${Math.round(m)} m`
  return `${(m / 1000).toFixed(1)} km`
}

export function formatCategory(category) {
  return String(category || 'restaurant').replace(/_/g, ' ')
}

export function restaurantKey(rest, lunchBreak) {
  const lunchId = rest?.lunch_id || lunchBreak?.lunch_id || `lunch-day-${Number(rest?.day_index ?? lunchBreak?.day_index ?? 0) + 1}`
  const idPart = rest?.osm_id || `${Number(rest?.lat || 0).toFixed(5)},${Number(rest?.lon || 0).toFixed(5)}`
  return `${lunchId}::${idPart}`
}
