import { useEffect, useState } from 'react'

/** Minimal hash router: #/queue, #/alert/CODE, #/asset/CODE, #/dashboard, #/reports, #/audit */
export function useRoute(): string[] {
  const parse = () => (window.location.hash.replace(/^#\/?/, '') || 'queue').split('/').map(decodeURIComponent)
  const [route, setRoute] = useState(parse)
  useEffect(() => {
    const on = () => setRoute(parse())
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return route
}
export const go = (...parts: string[]) => { window.location.hash = '/' + parts.map(encodeURIComponent).join('/') }
