/** Smart comparison helpers for Product Hunt tables (prices, MB/s, K/M IOPS, TBW, PCIe gens, text). */

import type { PhProduct } from './types.ts';

export type SortDir = 'asc' | 'desc';

const EMPTY_RE = /^(?:|—|-|–|n\/a|na|none|tbd|unknown|\?)$/i;

/**
 * Extract a comparable leading number from a spec cell, understanding K/M/G/T multipliers
 * (e.g. "14,700 / 13,400 MB/s" -> 14700, "2,200K / 2,600K IOPS" -> 2200000, "15.0K" -> 15000,
 * "PCIe 5.0 x4" -> 5, "$7,895" -> 7895). Returns null when no meaningful number is present.
 */
export function parseMetricNumber(raw: unknown): number | null {
  if (raw == null) return null;
  if (typeof raw === 'number') return Number.isFinite(raw) ? raw : null;
  const text = String(raw).trim();
  if (!text || EMPTY_RE.test(text)) return null;

  // Match the first numeric token with an optional K/M/B/G/T suffix (e.g. "15.0K", "2,200K", "1.5M", "14,700").
  const match = text.match(/-?\d[\d,]*(?:\.\d+)?\s*(k|m|b)?\b/i);
  if (!match) return null;
  const numStr = match[0].replace(/[kmb\s,]/gi, '');
  const base = Number(numStr);
  if (!Number.isFinite(base)) return null;
  const suffix = (match[1] || '').toLowerCase();
  if (suffix === 'k') return base * 1_000;
  if (suffix === 'm') return base * 1_000_000;
  if (suffix === 'b') return base * 1_000_000_000;
  return base;
}

export function isEmptyCell(raw: unknown): boolean {
  if (raw == null) return true;
  const s = String(raw).trim();
  return EMPTY_RE.test(s);
}

/** Compare two cell values; empty/TBD values always sink to the bottom regardless of sort direction. */
export function compareCells(a: unknown, b: unknown, dir: SortDir): number {
  const aEmpty = isEmptyCell(a);
  const bEmpty = isEmptyCell(b);
  if (aEmpty && bEmpty) return 0;
  if (aEmpty) return 1;
  if (bEmpty) return -1;

  const aNum = parseMetricNumber(a);
  const bNum = parseMetricNumber(b);
  let cmp: number;
  if (aNum !== null && bNum !== null && aNum !== bNum) {
    cmp = aNum - bNum;
  } else {
    cmp = String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: 'base' });
  }
  return dir === 'asc' ? cmp : -cmp;
}

const STATUS_RANK: Record<string, number> = { shortlisted: 0, candidate: 1, eliminated: 2 };

export function productLabel(p: PhProduct): string {
  return p.brand ? `${p.brand} ${p.modelName}` : p.modelName;
}

export function productEffectivePrice(p: PhProduct): number | null {
  return p.bestPrice ?? p.msrp ?? null;
}

/** Sort products by a built-in key (`status`, `model`, `price`, `offers`, `notes`) or `spec:<col>`. */
export function sortProducts(products: PhProduct[], sortKey: string, dir: SortDir): PhProduct[] {
  const list = [...products];
  list.sort((a, b) => {
    let cmp = 0;
    if (sortKey === 'status') {
      cmp = (STATUS_RANK[a.status] ?? 1) - (STATUS_RANK[b.status] ?? 1);
      if (dir === 'desc') cmp = -cmp;
    } else if (sortKey === 'model') {
      cmp = productLabel(a).localeCompare(productLabel(b), undefined, { numeric: true, sensitivity: 'base' });
      if (dir === 'desc') cmp = -cmp;
    } else if (sortKey === 'price') {
      cmp = compareCells(productEffectivePrice(a), productEffectivePrice(b), dir);
    } else if (sortKey === 'offers') {
      cmp = compareCells(a.listingCount || null, b.listingCount || null, dir);
    } else if (sortKey === 'notes') {
      cmp = compareCells(a.userNotes, b.userNotes, dir);
    } else if (sortKey.startsWith('spec:')) {
      const col = sortKey.slice(5);
      cmp = compareCells(a.specs?.[col], b.specs?.[col], dir);
    }
    if (cmp !== 0) return cmp;
    // Stable tie-breaker: shortlisted first, then model A -> Z
    const st = (STATUS_RANK[a.status] ?? 1) - (STATUS_RANK[b.status] ?? 1);
    if (st !== 0) return st;
    return productLabel(a).localeCompare(productLabel(b), undefined, { numeric: true, sensitivity: 'base' });
  });
  return list;
}
