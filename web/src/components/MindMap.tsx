import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { Box, Divider, IconButton, Typography } from '@mui/material';
import { useEffect, useMemo, useState } from 'react';
import { sourcesUnder } from '../../shared/reducer.ts';
import type { MindMapNode, Sources } from '../../shared/types.ts';
import { SourceCard } from './Sources.tsx';

function index(root: MindMapNode | null): Map<string, MindMapNode> {
  const out = new Map<string, MindMapNode>();
  const walk = (node: MindMapNode, path: string) => {
    out.set(path, node);
    for (const child of node.children) walk(child, `${path}/${child.name}`);
  };
  if (root) walk(root, '');
  return out;
}

function ancestors(path: string): string[] {
  const parts = path.split('/').slice(1);
  return parts.map((_, i) => '/' + parts.slice(0, i).join('/')).map((p) => (p === '/' ? '' : p));
}

export default function MindMap({
  root,
  sources,
  highlight,
  reveal,
  onFocusSources,
  citingTurns,
}: {
  root: MindMapNode | null;
  sources: Sources;
  highlight: Set<string>;
  reveal: { source: number; nonce: number } | null;
  onFocusSources: (ids: number[]) => void;
  citingTurns: number;
}) {
  const nodes = useMemo(() => index(root), [root]);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set(['']));
  const [selected, setSelected] = useState<string | null>(null);

  const expand = (paths: string[]) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      for (const p of paths) for (const a of ancestors(p)) next.add(a);
      return next;
    });

  useEffect(() => {
    if (highlight.size) expand([...highlight]);
  }, [highlight]);

  useEffect(() => {
    if (!reveal) return;
    const hit = [...nodes.entries()].find(([, node]) => node.sources.includes(reveal.source));
    if (!hit) return;
    expand([hit[0]]);
    setSelected(hit[0]);
    onFocusSources([reveal.source]);
    // Only a new reveal request should move the selection.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reveal]);

  if (!root || root.children.length === 0) {
    return <Typography color="text.secondary">The mind map fills in as the discussion collects information.</Typography>;
  }

  const select = (path: string) => {
    if (selected === path) {
      setSelected(null);
      onFocusSources([]);
      return;
    }
    setSelected(path);
    const node = nodes.get(path);
    onFocusSources(node ? sourcesUnder(node) : []);
  };

  const row = (node: MindMapNode, path: string, depth: number): React.ReactNode => {
    const open = expanded.has(path);
    const count = sourcesUnder(node).length;
    const lit = highlight.has(path);
    return (
      <Box key={path}>
        <Box
          onClick={() => select(path)}
          sx={{
            display: 'flex',
            alignItems: 'center',
            pl: depth * 2,
            pr: 1,
            py: 0.25,
            borderRadius: 1,
            cursor: 'pointer',
            bgcolor: selected === path ? 'rgba(63, 95, 168, 0.12)' : lit ? 'rgba(237, 108, 2, 0.12)' : undefined,
            '&:hover': { bgcolor: selected === path ? 'rgba(63, 95, 168, 0.16)' : 'action.hover' },
          }}
        >
          {node.children.length > 0 ? (
            <IconButton
              size="small"
              sx={{ p: 0.25 }}
              onClick={(e) => {
                e.stopPropagation();
                setExpanded((prev) => {
                  const next = new Set(prev);
                  if (open) next.delete(path);
                  else next.add(path);
                  return next;
                });
              }}
            >
              {open ? <ExpandMoreIcon fontSize="small" /> : <ChevronRightIcon fontSize="small" />}
            </IconButton>
          ) : (
            <Box sx={{ width: 26 }} />
          )}
          <Typography sx={{ flex: 1, fontSize: 13.5, fontWeight: depth === 0 ? 600 : 400 }}>{node.name}</Typography>
          <Typography variant="caption" color="text.secondary">
            {count}
          </Typography>
        </Box>
        {open && node.children.map((child) => row(child, `${path}/${child.name}`, depth + 1))}
      </Box>
    );
  };

  const selectedNode = selected !== null ? nodes.get(selected) : undefined;
  const selectedSources = selectedNode ? sourcesUnder(selectedNode) : [];

  return (
    <Box>
      {highlight.size > 0 && (
        <Typography variant="caption" color="warning.main" sx={{ display: 'block', mb: 1 }}>
          Highlighted: where the selected turn&apos;s sources went
        </Typography>
      )}
      {root.children.map((child) => row(child, `/${child.name}`, 0))}
      {selectedNode && (
        <Box sx={{ mt: 2 }}>
          <Divider sx={{ mb: 1.5 }} />
          <Typography sx={{ fontWeight: 600 }}>{selectedNode.name}</Typography>
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
            {selectedSources.length} sources
            {citingTurns > 0 ? ` · cited in ${citingTurns} highlighted turns` : ' · not cited in the conversation itself'}
          </Typography>
          {selectedSources.map((id) =>
            sources[String(id)] ? (
              <Box key={id} sx={{ borderBottom: 1, borderColor: 'divider' }}>
                <SourceCard source={sources[String(id)]} dense />
              </Box>
            ) : null,
          )}
        </Box>
      )}
    </Box>
  );
}
