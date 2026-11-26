import { Box } from '@mui/material';
import { useId, useMemo, useState } from 'react';
import { neighboursOf, layoutConceptMap } from '../../../shared/conceptMap.ts';
import type { ConceptMapData, Sources } from '../../../shared/types.ts';

const NODE_FILL = '#e8edf7';
const NODE_STROKE = '#3f5fa8';
const EDGE_STROKE = '#9aa3b5';
const LABEL_FILL = '#4a5161';
const CANVAS = '#fcfbf8';
const NODE_FONT = 12.5;
const NODE_LINE_H = 14;
const EDGE_FONT = 11;
const EDGE_LINE_H = 13;

/** A concept map drawn with dagre; click a node to focus it and its edges. */
export default function ConceptMap({ data, sources }: { data: ConceptMapData; sources?: Sources }) {
  const [focus, setFocus] = useState<string | null>(null);
  const arrowId = `cmap-arrow-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const layout = useMemo(() => layoutConceptMap(data), [data]);
  if (layout.nodes.length === 0) {
    return (
      <Box sx={{ color: 'text.secondary', fontSize: 13 }}>No concepts to map for this part.</Box>
    );
  }
  const linked = focus ? neighboursOf(layout, focus) : null;
  const ids = new Set(layout.nodes.map((n) => n.id));
  const focused = focus && ids.has(focus) ? focus : null;

  return (
    <Box
      component="svg"
      role="img"
      aria-label={`Concept map: ${layout.nodes.map((n) => n.label).join(', ')}`}
      viewBox={`0 0 ${layout.width} ${layout.height}`}
      sx={{
        display: 'block',
        width: '100%',
        height: 'auto',
        maxWidth: `${Math.max(layout.width, 480)}px`,
        bgcolor: CANVAS,
        border: 1,
        borderColor: 'divider',
        borderRadius: '10px',
      }}
    >
      <defs>
        <marker id={arrowId} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
          <path d="M0,0 L10,5 L0,10 z" fill={EDGE_STROKE} />
        </marker>
      </defs>
      {layout.edges.map((e) => {
        // A focused node highlights its own edges and dims the rest; its neighbours stay legible.
        const on = !focused || e.from === focused || e.to === focused;
        const source = e.cite ? sources?.[String(e.cite)] : undefined;
        const tooltip = e.cite ? `${e.label} [${e.cite}] ${source?.title ?? ''}`.trim() : e.label;
        return (
          <g key={e.key} opacity={on ? 1 : 0.15}>
            <title>{tooltip}</title>
            <path
              d={e.path}
              fill="none"
              stroke={focused && on ? NODE_STROKE : EDGE_STROKE}
              strokeWidth={focused && on ? 2.4 : 1.6}
              markerEnd={`url(#${arrowId})`}
            />
            {e.lines.map((line, i) => (
              <text
                key={i}
                x={e.x}
                y={e.y + 4 + (i - (e.lines.length - 1) / 2) * EDGE_LINE_H}
                textAnchor="middle"
                fontSize={EDGE_FONT}
                fill={LABEL_FILL}
                style={{ paintOrder: 'stroke', stroke: CANVAS, strokeWidth: 4 }}
              >
                {line}
              </text>
            ))}
          </g>
        );
      })}
      {layout.nodes.map((n) => (
        <g
          key={n.id}
          role="button"
          tabIndex={0}
          aria-pressed={focused === n.id}
          aria-label={`${n.label}, ${focused === n.id ? 'focused' : 'focus its connections'}`}
          onClick={() => setFocus(focused === n.id ? null : n.id)}
          onKeyDown={(ev: React.KeyboardEvent) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              setFocus(focused === n.id ? null : n.id);
            }
          }}
          opacity={linked && !linked.has(n.id) ? 0.15 : 1}
          style={{ cursor: 'pointer' }}
        >
          <rect
            x={n.x - n.width / 2}
            y={n.y - n.height / 2}
            width={n.width}
            height={n.height}
            rx={9}
            fill={NODE_FILL}
            stroke={NODE_STROKE}
            strokeWidth={2}
          />
          {n.lines.map((line, i) => (
            <text
              key={i}
              x={n.x}
              y={n.y + 4.5 + (i - (n.lines.length - 1) / 2) * NODE_LINE_H}
              textAnchor="middle"
              fontSize={NODE_FONT}
              fontWeight={600}
              fill="#1f2430"
            >
              {line}
            </text>
          ))}
        </g>
      ))}
    </Box>
  );
}

