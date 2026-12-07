import assert from 'node:assert/strict';
import { test } from 'node:test';
import { compareCells, parseMetricNumber, sortProducts } from './sort.ts';
import type { PhProduct } from './types.ts';

const mk = (id: number, overrides: Partial<PhProduct>): PhProduct => ({
  id,
  brand: 'Brand',
  modelName: `Model ${id}`,
  modelNumber: null,
  mpn: null,
  upcEan: null,
  category: 'SSD',
  msrp: null,
  currency: 'USD',
  specs: {},
  specUrl: null,
  summary: null,
  status: 'candidate',
  userNotes: null,
  pros: [],
  cons: [],
  sourcedAt: null,
  listingCount: 0,
  bestPrice: null,
  ...overrides,
});

test('parseMetricNumber understands commas, decimals, K/M suffixes, and units', () => {
  assert.equal(parseMetricNumber('14,700 / 13,400 MB/s'), 14700);
  assert.equal(parseMetricNumber('2,200K / 2,600K IOPS'), 2_200_000);
  assert.equal(parseMetricNumber('15.0K / 54.0K IOPS'), 15_000);
  assert.equal(parseMetricNumber('1.5M IOPS'), 1_500_000);
  assert.equal(parseMetricNumber('PCIe 5.0 x4'), 5);
  assert.equal(parseMetricNumber('TBD'), null);
  assert.equal(parseMetricNumber('—'), null);
});

test('compareCells keeps empty and TBD values at the bottom in both asc and desc', () => {
  assert.ok(compareCells('14,700 MB/s', 'TBD', 'desc') < 0);
  assert.ok(compareCells('14,700 MB/s', 'TBD', 'asc') < 0);
  assert.ok(compareCells('TBD', '7,000 MB/s', 'desc') > 0);
  assert.ok(compareCells('14,700 MB/s', '7,000 MB/s', 'desc') < 0);
  assert.ok(compareCells('15.0K IOPS', '1,267K IOPS', 'desc') > 0);
});

test('sortProducts sorts spec columns numerically with blanks last', () => {
  const items = [
    mk(1, { brand: 'Crucial', modelName: 'P3 Plus', specs: { 'Seq Read': '5,000 MB/s', 'QD1 IOPS': 'TBD' } }),
    mk(2, { brand: 'Samsung', modelName: '9100 Pro', specs: { 'Seq Read': '14,700 MB/s', 'QD1 IOPS': '22.5K IOPS' } }),
    mk(3, { brand: 'Lexar', modelName: 'ARES PRO', specs: { 'Seq Read': '14,000 MB/s', 'QD1 IOPS': '15.0K IOPS' } }),
    mk(4, { brand: 'WD', modelName: 'SN8100', specs: {} }),
  ];

  const byReadDesc = sortProducts(items, 'spec:Seq Read', 'desc');
  assert.deepEqual(byReadDesc.map((p) => p.modelName), ['9100 Pro', 'ARES PRO', 'P3 Plus', 'SN8100']);

  const byReadAsc = sortProducts(items, 'spec:Seq Read', 'asc');
  assert.deepEqual(byReadAsc.map((p) => p.modelName), ['P3 Plus', 'ARES PRO', '9100 Pro', 'SN8100']);

  const byQd1Desc = sortProducts(items, 'spec:QD1 IOPS', 'desc');
  assert.deepEqual(byQd1Desc.map((p) => p.modelName), ['9100 Pro', 'ARES PRO', 'P3 Plus', 'SN8100']);
});
