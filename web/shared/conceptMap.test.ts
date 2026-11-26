import assert from 'node:assert/strict';
import { test } from 'node:test';
import { countCrossings, layoutConceptMap, wrapText } from './conceptMap.ts';
import type { ConceptMapData } from './types.ts';

const map = (nodes: string[], edges: [string, string][]): ConceptMapData => ({
  nodes: nodes.map((id) => ({ id, label: `Concept ${id}` })),
  edges: edges.map(([from, to]) => ({ from, to, label: `${from} to ${to}`, cite: 0 })),
});

const rankOf = (data: ConceptMapData, id: string) => {
  const node = layoutConceptMap(data).nodes.find((n) => n.id === id);
  assert.ok(node, `node ${id} is placed`);
  return node.rank;
};

test('every node gets a position inside the layout', () => {
  const layout = layoutConceptMap(map(['a', 'b', 'c'], [['a', 'b'], ['b', 'c']]));
  assert.deepEqual(
    layout.nodes.map((n) => n.id).sort(),
    ['a', 'b', 'c'],
  );
  for (const n of layout.nodes) {
    assert.ok(Number.isFinite(n.x) && Number.isFinite(n.y), `${n.id} has a finite position`);
    assert.ok(n.x - n.width / 2 >= -1 && n.x + n.width / 2 <= layout.width + 1, `${n.id} fits horizontally`);
    assert.ok(n.y - n.height / 2 >= -1 && n.y + n.height / 2 <= layout.height + 1, `${n.id} fits vertically`);
  }
  assert.ok(layout.width > 0 && layout.height > 0);
  assert.equal(layout.edges.length, 2);
  for (const e of layout.edges) assert.ok(e.points.length >= 2);
});

test('wrapText breaks on spaces and stops at the line limit', () => {
  assert.deepEqual(wrapText('one two three', 5, 3), ['one', 'two', 'three']);
  assert.deepEqual(wrapText('a b c d e f g h i j k l', 3, 3), ['a b', 'c d', 'e f']);
  assert.deepEqual(wrapText('', 20, 3), ['']);
});

test('self loops and edges to unknown nodes are dropped', () => {
  const layout = layoutConceptMap({
    nodes: [
      { id: 'a', label: 'A' },
      { id: 'b', label: 'B' },
    ],
    edges: [
      { from: 'a', to: 'a', label: 'loop', cite: 0 },
      { from: 'a', to: 'zzz', label: 'ghost', cite: 0 },
      { from: 'nope', to: 'b', label: 'ghost', cite: 0 },
      { from: 'a', to: 'b', label: 'real', cite: 3 },
    ],
  });
  assert.equal(layout.nodes.length, 2);
  assert.deepEqual(
    layout.edges.map((e) => `${e.from}->${e.to}`),
    ['a->b'],
  );
  assert.equal(layout.edges[0].cite, 3);
});

test('an otherwise isolated node sits directly above the deep node it points at', () => {
  const data = map(['A', 'B', 'C', 'D', 'X'], [
    ['A', 'B'],
    ['B', 'C'],
    ['C', 'D'],
    ['X', 'D'],
  ]);
  const layout = layoutConceptMap(data);
  const rank = (id: string) => layout.nodes.find((n) => n.id === id)?.rank;
  assert.equal(rank('A'), 0);
  assert.equal(rank('X'), rank('C'));
  assert.equal(rank('D'), 3);
});

test('a "tall" node is placed by its predecessor, not pushed to the top', () => {
  const data = map(['A', 'B', 'C', 'X'], [['A', 'B'], ['B', 'C'], ['X', 'C']]);
  assert.equal(rankOf(data, 'X'), 1);
  assert.equal(rankOf(data, 'A'), 0);
});

test('the layered layout avoids crossings that a naive order would make', () => {
  // Top row a1..a3, bottom row b1..b3. The straight-line order a1,b2 a2,b3 a3,b1 crosses twice
  // when drawn at naive positions; dagre reorders each layer to remove them.
  const data = map(['a1', 'a2', 'a3', 'b1', 'b2', 'b3'], [
    ['a1', 'b2'],
    ['a2', 'b3'],
    ['a3', 'b1'],
  ]);
  const layout = layoutConceptMap(data);
  assert.equal(layout.edges.length, 3);
  assert.equal(countCrossings(layout.edges), 0);

  // The same endpoints in naive left-to-right positions do cross, so the check has teeth.
  const x = (id: string) => (Number(id.slice(1)) - 1) * 220 + 100;
  const naive = data.edges.map((e) => ({
    from: e.from,
    to: e.to,
    points: [
      { x: x(e.from), y: 40 },
      { x: x(e.to), y: 160 },
    ],
  }));
  assert.ok(countCrossings(naive) > 0);
});

test('empty and malformed maps render nothing but do not throw', () => {
  assert.deepEqual(layoutConceptMap({ nodes: [], edges: [] }).nodes, []);
  const broken = layoutConceptMap({ nodes: [{ id: 'a', label: 'A' }], edges: [] });
  assert.equal(broken.nodes.length, 1);
  assert.equal(broken.edges.length, 0);
});
