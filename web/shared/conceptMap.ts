// Concept maps are laid out by dagre (layered graph drawing): levels chosen so arrows stay
// short, each level ordered to minimise crossings, nodes aligned under their neighbours, and
// edge labels given room of their own. Pure: no React, no DOM, so it can be unit tested.

import { Graph, layout } from '@dagrejs/dagre';
import type { ConceptMapData } from './types.ts';

export const NODE_W = 176;
export const CHAR_W = 6.4;
const LINE_H = 14;
const MAP_MARGIN = 16;
const RANKSEP = 34;

export interface Point {
  x: number;
  y: number;
}
export interface MapNode {
  id: string;
  label: string;
  /** Wrapped to at most 3 lines. */
  lines: string[];
  x: number;
  y: number;
  width: number;
  height: number;
  /** Which layer dagre placed it on; 0 is the top. */
  rank: number;
}
export interface MapEdge {
  /** Index of the edge in the filtered list handed to dagre. */
  key: string;
  from: string;
  to: string;
  label: string;
  /** 0 when none. */
  cite: number;
  lines: string[];
  /** Straight, then dagre's waypoints (after trimming at the node borders). */
  points: Point[];
  /** SVG path through `points`. */
  path: string;
  x: number;
  y: number;
}
export interface ConceptMapLayout {
  width: number;
  height: number;
  nodes: MapNode[];
  edges: MapEdge[];
  svgPath: string;
}

/** Break a label into lines of at most `max` characters; keeps at most `most` lines. */
export function wrapText(label: string, max: number, most: number): string[] {
  const words = String(label ?? '')
    .split(/\s+/)
    .filter(Boolean);
  const all: string[] = [];
  let line = '';
  for (const word of words) {
    if (!line) line = word;
    else if ((line + ' ' + word).length > max) {
      all.push(line);
      line = word;
    } else line += ' ' + word;
  }
  if (line) all.push(line);
  const lines = all.slice(0, Math.max(most, 1));
  // A single word longer than the limit still needs to fit its box.
  return lines.length ? lines : [''];
}

/** A B-spline through dagre's waypoints: straight where it can, curving at bends. */
export function smoothPath(points: Point[]): string {
  if (points.length === 0) return '';
  const first = points[0];
  const last = points[points.length - 1];
  if (points.length < 3) return `M${first.x},${first.y} L${last.x},${last.y}`;
  let d = `M${first.x},${first.y}`;
  for (let i = 1; i < points.length - 1; i++) {
    const p = points[i];
    const q = points[i + 1];
    const mx = i === points.length - 2 ? q.x : (p.x + q.x) / 2;
    const my = i === points.length - 2 ? q.y : (p.y + q.y) / 2;
    d += ` Q${p.x},${p.y} ${mx},${my}`;
  }
  return d;
}

/** Where a segment leaves or enters a node's box, so arrows stop at the border. */
function clipToBox(inside: Point, outside: Point, node: MapNode): Point {
  const dx = outside.x - inside.x;
  const dy = outside.y - inside.y;
  if (dx === 0 && dy === 0) return inside;
  const hw = node.width / 2 + 2;
  const hh = node.height / 2 + 2;
  const tx = dx === 0 ? Infinity : hw / Math.abs(dx);
  const ty = dy === 0 ? Infinity : hh / Math.abs(dy);
  const t = Math.min(tx, ty, 1);
  return { x: inside.x + dx * t, y: inside.y + dy * t };
}

/** Lay out a concept map for an SVG of the returned size. Never throws. */
export function layoutConceptMap(data: ConceptMapData): ConceptMapLayout {
  const raw = data?.nodes ?? [];
  const seen = new Set<string>();
  const nodes: ConceptMapData['nodes'] = [];
  for (const n of raw) {
    if (!n || typeof n.id !== 'string' || seen.has(n.id)) continue;
    seen.add(n.id);
    nodes.push({ id: n.id, label: String(n.label ?? '') });
  }
  const edges = (data?.edges ?? []).filter(
    (e) => e && seen.has(e.from) && seen.has(e.to) && e.from !== e.to,
  );
  const empty: ConceptMapLayout = { width: 0, height: 0, nodes: [], edges: [], svgPath: '' };
  if (nodes.length === 0) return empty;

  const g = new Graph<Record<string, unknown>>({ multigraph: true });
  g.setGraph({ rankdir: 'TB', nodesep: 36, edgesep: 24, ranksep: RANKSEP, marginx: MAP_MARGIN, marginy: MAP_MARGIN });
  for (const n of nodes) {
    const lines = wrapText(n.label, 24, 3);
    g.setNode(n.id, { lines, label: n.label, width: NODE_W, height: 24 + lines.length * LINE_H });
  }
  edges.forEach((e, i) => {
    // The citation is shown in the tooltip, not in the label, so it does not widen the layout.
    const lines = wrapText(e.label, 22, 3);
    g.setEdge(
      e.from,
      e.to,
      { width: Math.max(...lines.map((l) => l.length)) * CHAR_W + 8, height: lines.length * 13 + 4, labelpos: 'c' },
      `e${i}`,
    );
  });

  let width = 0;
  let height = 0;
  try {
    layout(g);
    const graph = g.graph() as { width?: number; height?: number };
    width = Number(graph.width) || 0;
    height = Number(graph.height) || 0;
  } catch {
    width = 0;
  }

  // dagre measures ranks from the top; read them from node positions so this holds even
  // for a layout that silently failed.
  const ys = [...new Set(nodes.map((n) => Math.round(Number(g.node(n.id)?.y) || 0)))].sort((a, b) => a - b);
  const rankOf = (id: string) => ys.indexOf(Math.round(Number(g.node(id)?.y) || 0));

  const placed: MapNode[] = nodes.map((n) => {
    const node = g.node(n.id) ?? {};
    return {
      id: n.id,
      label: n.label,
      lines: (node.lines as string[] | undefined) ?? wrapText(n.label, 24, 3),
      x: Number(node.x) || 0,
      y: Number(node.y) || 0,
      width: Number(node.width) || NODE_W,
      height: Number(node.height) || 52,
      rank: rankOf(n.id),
    };
  });
  const byId = new Map(placed.map((n) => [n.id, n]));

  const placedEdges: MapEdge[] = edges.map((e, i) => {
    const edge = g.edge({ v: e.from, w: e.to, name: `e${i}` }) ?? {};
    const waypoints = ((edge.points as Point[] | undefined) ?? []).map((p) => ({ x: p.x, y: p.y }));
    const from = byId.get(e.from);
    const to = byId.get(e.to);
    let points = waypoints;
    if (from && to) {
      const inner = [{ x: from.x, y: from.y }, ...waypoints, { x: to.x, y: to.y }];
      const last = inner.length - 1;
      // With labelpos "c" dagre's final waypoint is the label centre, so an arrow clipped from it
      // would point the wrong way; take the direction from the last point that is not the label.
      let before = last - 1;
      while (before > 0 && Math.abs(inner[before].x - (edge.x ?? 0)) < 1 && Math.abs(inner[before].y - (edge.y ?? 0)) < 1) {
        before--;
      }
      points = inner.map((p, j) => {
        if (j === 0) return clipToBox(p, inner[1], from);
        if (j === last) return clipToBox(p, inner[before], to);
        return p;
      });
    }
    return {
      key: `e${i}`,
      from: e.from,
      to: e.to,
      label: String(e.label ?? ''),
      cite: Number(e.cite) || 0,
      lines: (edge.lines as string[] | undefined) ?? wrapText(e.label, 22, 3),
      points,
      path: smoothPath(points),
      x: Number(edge.x) || 0,
      y: Number(edge.y) || 0,
    };
  });

  if (!width || !height) {
    const xs = placed.flatMap((n) => [n.x - n.width / 2, n.x + n.width / 2]);
    const ysAll = placed.flatMap((n) => [n.y - n.height / 2, n.y + n.height / 2]);
    width = Math.max(...xs) - Math.min(...xs) + MAP_MARGIN * 2;
    height = Math.max(...ysAll) - Math.min(...ysAll) + MAP_MARGIN * 2;
  }

  return {
    width,
    height,
    nodes: placed,
    edges: placedEdges,
    svgPath: placedEdges.map((e) => smoothPath(e.points)).join(' '),
  };
}

/** The nodes a focus touches: itself, the sources of its incoming edges and the targets of its outgoing ones. */
export function neighboursOf(layout: ConceptMapLayout, id: string): Set<string> {
  const linked = new Set([id]);
  for (const e of layout.edges) {
    if (e.from === id || e.to === id) {
      linked.add(e.from);
      linked.add(e.to);
    }
  }
  return linked;
}

/** Number of intersections between edge polylines, ignoring pairs that share an endpoint. */
export function countCrossings(edges: { from: string; to: string; points: Point[] }[]): number {
  const segs = edges.flatMap((e) =>
    e.points.slice(1).map((p, i) => ({ from: e.from, to: e.to, a: e.points[i], b: p })),
  );
  const side = (p: Point, a: Point, b: Point) => Math.sign((b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x));
  let n = 0;
  for (let i = 0; i < segs.length; i++) {
    for (let j = i + 1; j < segs.length; j++) {
      const s = segs[i];
      const t = segs[j];
      if (s.from === t.from || s.from === t.to || s.to === t.from || s.to === t.to) continue;
      const d1 = side(s.a, t.a, t.b);
      const d2 = side(s.b, t.a, t.b);
      const d3 = side(t.a, s.a, s.b);
      const d4 = side(t.b, s.a, s.b);
      if (d1 !== d2 && d3 !== d4) n++;
    }
  }
  return n;
}
