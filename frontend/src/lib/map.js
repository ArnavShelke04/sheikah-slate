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
