import { Hexagon, Layers, Link, Tag, Upload } from '@lucide/vue'

export function roleVisual(actor: { name: string; source?: string }) {
  if (/codex/i.test(actor.name))
    return { glyph: Layers, tone: 'amber' } as const
  if (actor.name.includes('货源')) return { glyph: Link, tone: 'cyan' } as const
  if (actor.name.includes('上架') || actor.source === 'listing-tool')
    return { glyph: Upload, tone: 'emerald' } as const
  if (actor.name.includes('商品') || actor.source === 'product-library')
    return { glyph: Hexagon, tone: 'cyan' } as const
  return { glyph: Tag, tone: 'blue' } as const
}
