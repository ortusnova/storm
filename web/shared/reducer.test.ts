import assert from 'node:assert/strict';
import { test } from 'node:test';
import { initialState, nodesCiting, reduce, sourcesUnder } from './reducer.ts';
import type { CoStormSnapshot, ProductHuntSnapshot, Publication, StormSnapshot, Turn, Visual } from './types.ts';

const base = {
  id: 's',
  topic: 'Cornish',
  created: null,
  updated: null,
  status: 'idle' as const,
  error: null,
  warning: null,
  turnCount: 0,
  hasReport: false,
  outputStyle: 'article' as const,
  published: false,
  job: null,
  seq: 5,
  usage: {},
};

const costorm = (): CoStormSnapshot => ({
  ...base,
  mode: 'costorm',
  experts: [],
  turns: [],
  mindMap: null,
  sources: {},
  report: null,
});

const storm = (): StormSnapshot => ({
  ...base,
  mode: 'storm',
  phase: 'perspectives',
  perspectives: [],
  research: [],
  liveDialogue: [],
  outline: null,
  draftOutline: null,
  article: null,
});

const turn = (index: number): Turn => ({
  index,
  role: 'Moderator',
  roleDescription: '',
  kind: 'Original Question',
  speaker: 'moderator',
  phase: 'discussion',
  markdown: `turn ${index}`,
  citations: [],
  queries: [],
  retrieved: 0,
});

test('events at or before the snapshot are ignored', () => {
  const state = initialState(costorm());
  const next = reduce(state, { seq: 5, type: 'turn', data: turn(0) });
  assert.equal(next, state);
});

test('turns are placed by index, so a repeated turn does not duplicate', () => {
  let state = initialState(costorm());
  state = reduce(state, { seq: 6, type: 'turn', data: turn(0) });
  state = reduce(state, { seq: 7, type: 'turn', data: turn(1) });
  state = reduce(state, { seq: 8, type: 'turn', data: { ...turn(1), markdown: 'again' } });
  const snap = state.snapshot as CoStormSnapshot;
  assert.equal(snap.turns.length, 2);
  assert.equal(snap.turns[1].markdown, 'again');
  assert.equal(snap.turnCount, 2);
  assert.equal(snap.seq, 8);
});

test('status and progress follow the job', () => {
  let state = initialState(costorm());
  state = reduce(state, { seq: 6, type: 'status', data: { status: 'running', error: null, job: { id: 'j', op: 'step' } } });
  state = reduce(state, { seq: 7, type: 'progress', data: { step: 'searching', text: 'Searching' } });
  assert.equal(state.progress?.text, 'Searching');
  state = reduce(state, { seq: 8, type: 'status', data: { status: 'idle', error: null, job: null } });
  assert.equal(state.progress, null);
  assert.equal(state.snapshot.status, 'idle');
});

test('sources merge; the mind map is replaced', () => {
  let state = initialState(costorm());
  const source = (id: number) => ({ id, url: `u${id}`, title: `t${id}`, description: '', snippets: [] });
  state = reduce(state, { seq: 6, type: 'sources', data: { 1: source(1) } });
  state = reduce(state, { seq: 7, type: 'sources', data: { 2: source(2) } });
  state = reduce(state, { seq: 8, type: 'mindmap', data: { name: 'root', sources: [], children: [] } });
  const snap = state.snapshot as CoStormSnapshot;
  assert.deepEqual(Object.keys(snap.sources), ['1', '2']);
  assert.equal(snap.mindMap?.name, 'root');
});

test('STORM: live dialogue by index, then the grouped research replaces it', () => {
  let state = initialState(storm());
  state = reduce(state, { seq: 6, type: 'storm.dialogue', data: { index: 0, question: 'q', answer: 'a', queries: [] } });
  state = reduce(state, { seq: 7, type: 'storm.dialogue', data: { index: 0, question: 'q', answer: 'a', queries: [] } });
  assert.equal((state.snapshot as StormSnapshot).liveDialogue.length, 1);
  state = reduce(state, {
    seq: 8,
    type: 'storm.research',
    data: [{ perspective: 'Historian', dialogue: [{ question: 'q', answer: 'a', queries: [] }] }],
  });
  const snap = state.snapshot as StormSnapshot;
  assert.deepEqual(snap.liveDialogue, []);
  assert.deepEqual(snap.perspectives, ['Historian']);
  state = reduce(state, { seq: 9, type: 'storm.outline', data: { draft: true, text: '# d' } });
  state = reduce(state, { seq: 10, type: 'storm.phase', data: 'article' });
  assert.equal((state.snapshot as StormSnapshot).draftOutline, '# d');
  assert.equal((state.snapshot as StormSnapshot).phase, 'article');
});

const drawn: Visual = { id: 1, created: 't', title: null, model: 'p/m', sections: [] };

test('the visual version attaches to the article or to the report', () => {
  const article = { markdown: '# a', sources: {}, polished: true, visual: null, publication: null };
  let state = initialState({ ...storm(), article });
  state = reduce(state, { seq: 6, type: 'visual', data: drawn });
  const stormSnap = state.snapshot as StormSnapshot;
  assert.equal(stormSnap.article?.visual, drawn);
  assert.equal(stormSnap.article?.markdown, '# a');

  const report = { markdown: '# r', atTurn: 2, created: null, visual: null, publication: null };
  state = reduce(initialState({ ...costorm(), report }), { seq: 6, type: 'visual', data: drawn });
  assert.equal((state.snapshot as CoStormSnapshot).report?.visual, drawn);
});

test('publishing and unpublishing update the page link and the published flag', () => {
  const page: Publication = { url: 'https://x.pages.dev/r/abc/', title: 'T', showQuestion: false, published: 'a', updated: 'a', outdated: false };
  const article = { markdown: '# a', sources: {}, polished: true, visual: drawn, publication: null };
  let state = reduce(initialState({ ...storm(), article }), { seq: 6, type: 'publication', data: page });
  assert.equal((state.snapshot as StormSnapshot).article?.publication, page);
  assert.equal(state.snapshot.published, true);
  state = reduce(state, { seq: 7, type: 'publication', data: null });
  assert.equal((state.snapshot as StormSnapshot).article?.publication, null);
  assert.equal(state.snapshot.published, false);
});

test('a visual arriving before there is a document to attach it to changes nothing else', () => {
  const state = reduce(initialState(storm()), { seq: 6, type: 'visual', data: drawn });
  assert.equal((state.snapshot as StormSnapshot).article, null);
});

test('events for the other mode are ignored', () => {
  const state = initialState(storm());
  const next = reduce(state, { seq: 6, type: 'turn', data: turn(0) });
  assert.equal(next.snapshot, state.snapshot);
});

test('resync marks the state stale', () => {
  assert.equal(reduce(initialState(costorm()), { seq: 3, type: 'resync', data: null }).stale, true);
});

test('mind-map helpers', () => {
  const root = {
    name: 'root',
    sources: [],
    children: [
      { name: 'A', sources: [1, 2], children: [{ name: 'A1', sources: [3], children: [] }] },
      { name: 'B', sources: [4], children: [] },
    ],
  };
  assert.deepEqual([...nodesCiting(root, [3, 4])].sort(), ['/A/A1', '/B']);
  assert.deepEqual(sourcesUnder(root.children[0]).sort(), [1, 2, 3]);
});

test('search warnings show while the job runs and stay after it', () => {
  let state = initialState(costorm());
  state = reduce(state, { seq: 6, type: 'status', data: { status: 'running', error: null, warning: null, job: { id: 'j', op: 'step' } } });
  state = reduce(state, { seq: 7, type: 'warning', data: { text: '2 of 3 searches found nothing.' } });
  assert.equal(state.snapshot.warning, '2 of 3 searches found nothing.');
  state = reduce(state, {
    seq: 8,
    type: 'status',
    data: { status: 'idle', error: null, warning: '2 of 3 searches found nothing.', job: null },
  });
  assert.equal(state.snapshot.warning, '2 of 3 searches found nothing.');
});

test('Product Hunt: turns, structured hunt.data, and publication update state', () => {
  const ph: ProductHuntSnapshot = {
    ...base,
    id: 'ph-1',
    mode: 'product_hunt',
    topic: '6x12 aluminum trailers',
    status: 'running',
    job: { id: 'j1', op: 'hunt' },
    seq: 1,
    domainMode: 'auto',
    spec: null,
    turns: [],
    products: [],
    vendors: [],
    listings: [],
    sources: {},
    report: null,
  };
  let state = initialState(ph);
  state = reduce(state, {
    seq: 2,
    type: 'turn',
    data: {
      index: 0,
      role: 'Product Hunt',
      roleDescription: '',
      kind: 'Research Report',
      speaker: 'expert',
      phase: 'discussion',
      markdown: '# Comparison [1]',
      citations: [1],
      queries: ['aluma 6x12'],
      retrieved: 0,
    },
  });
  state = reduce(state, {
    seq: 3,
    type: 'hunt.data',
    data: {
      spec: {
        stage: 'discover',
        domainMode: 'local_physical',
        category: 'trailer',
        constraints: {},
        specColumns: ['GVWR'],
        geoAnchor: 'Colorado',
        geoLat: 39.0,
        geoLng: -105.3,
        radiusMiles: 500,
      },
      products: [
        {
          id: 1,
          brand: 'Aluma',
          modelName: 'AE612SA',
          modelNumber: null,
          mpn: null,
          upcEan: null,
          category: 'trailer',
          msrp: 8200,
          currency: 'USD',
          specs: {},
          specUrl: null,
          summary: null,
          status: 'shortlisted',
          userNotes: 'Top contender',
          pros: ['Lightweight'],
          cons: [],
          sourcedAt: null,
          listingCount: 0,
          bestPrice: null,
        },
      ],
      vendors: [],
      listings: [],
      report: { markdown: '# Comparison [1]', atTurn: 1, created: '2026-12-03T00:00:00Z', publication: null },
    },
  });
  const pub: Publication = {
    url: 'https://storm-shares.pages.dev/r/abc/',
    title: 'Trailers',
    showQuestion: false,
    published: '2026-12-03T00:00:00Z',
    updated: '2026-12-03T00:00:00Z',
    outdated: false,
  };
  state = reduce(state, { seq: 4, type: 'publication', data: pub });
  assert.equal(state.snapshot.mode, 'product_hunt');
  if (state.snapshot.mode === 'product_hunt') {
    assert.equal(state.snapshot.turns.length, 1);
    assert.equal(state.snapshot.products.length, 1);
    assert.equal(state.snapshot.hasReport, true);
    assert.equal(state.snapshot.published, true);
    assert.equal(state.snapshot.report?.publication?.url, pub.url);
  }
});
