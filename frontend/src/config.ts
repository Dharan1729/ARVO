// Runtime configuration (Vite env vars, baked at build time).
export const API_BASE: string = import.meta.env.VITE_API_BASE ?? '/api'
export const TILES_BASE: string = import.meta.env.VITE_TILES_BASE ?? '/tiles'
export type BasemapId = 'osm' | 'esri'
export const DEFAULT_BASEMAP: BasemapId = (import.meta.env.VITE_BASEMAP as BasemapId) ?? 'osm'

export const BASEMAPS: Record<BasemapId, { label: string; tiles: string[]; attribution: string; maxzoom: number }> = {
  osm: {
    label: 'OpenStreetMap',
    tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
    attribution: '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap</a> contributors',
    maxzoom: 19,
  },
  esri: {
    label: 'Esri World Imagery (reference only)',
    tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'],
    attribution: 'Imagery © Esri, Maxar, Earthstar Geographics — visual reference only, not evidence',
    maxzoom: 19,
  },
}

export const DISCLAIMER = 'Suspected change — not a legal determination.'
