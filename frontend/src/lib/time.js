export function todayOffset(days) {
  const d = new Date()
  d.setDate(d.getDate() + days)
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

export const isoLocal = (v) => (v && v.length === 16 ? `${v}:00` : v)
export const fmtTime = (v) => (v ? String(v).replace('T', ' ').slice(0, 16) : '')
