import ExpandLessIcon from '@mui/icons-material/ExpandLess';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import { Box, Button, Chip, Collapse, IconButton, Link, Popover, Stack, TextField, Typography } from '@mui/material';
import { useMemo, useState } from 'react';
import type { Source, Sources } from '../../shared/types.ts';

export function domainOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return url;
  }
}

export function SourceCard({
  source,
  dense = false,
  action,
}: {
  source: Source;
  dense?: boolean;
  action?: { label: string; onClick: () => void };
}) {
  const [open, setOpen] = useState(!dense);
  return (
    <Box sx={{ py: 1 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'flex-start' }}>
        <Chip size="small" label={source.id} sx={{ height: 20, fontSize: 11, mt: '1px' }} />
        <Box sx={{ minWidth: 0, flex: 1 }}>
          <Link href={source.url} target="_blank" rel="noreferrer" underline="hover" sx={{ fontWeight: 500 }}>
            {source.title}
            <OpenInNewIcon sx={{ fontSize: 12, ml: 0.5, verticalAlign: 'middle' }} />
          </Link>
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
            {domainOf(source.url)}
          </Typography>
        </Box>
        {dense && source.snippets.length > 0 && (
          <IconButton size="small" onClick={() => setOpen(!open)} title={open ? 'Hide passages' : 'Show passages'}>
            {open ? <ExpandLessIcon fontSize="small" /> : <ExpandMoreIcon fontSize="small" />}
          </IconButton>
        )}
      </Stack>
      <Collapse in={open}>
        {source.snippets.map((snippet, i) => (
          <Typography
            key={i}
            variant="body2"
            color="text.secondary"
            sx={{ mt: 0.75, pl: 1.5, borderLeft: 2, borderColor: 'divider', whiteSpace: 'pre-wrap' }}
          >
            {snippet.length > 700 ? `${snippet.slice(0, 700)}…` : snippet}
          </Typography>
        ))}
      </Collapse>
      {action && (
        <Button size="small" onClick={action.onClick} sx={{ mt: 0.5, ml: -0.5 }}>
          {action.label}
        </Button>
      )}
    </Box>
  );
}

export function CitationChip({
  n,
  source,
  onShow,
}: {
  n: number;
  source?: Source;
  onShow?: (id: number) => void;
}) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  return (
    <>
      <Box
        component="button"
        onClick={(e: React.MouseEvent<HTMLElement>) => {
          e.stopPropagation();
          setAnchor(e.currentTarget);
        }}
        title={source?.title}
        sx={{
          border: 0,
          cursor: source ? 'pointer' : 'default',
          font: 'inherit',
          fontSize: '0.72em',
          lineHeight: 1,
          verticalAlign: 'super',
          px: 0.5,
          py: '2px',
          mx: '1px',
          borderRadius: 1,
          color: 'primary.main',
          bgcolor: 'rgba(63, 95, 168, 0.1)',
          '&:hover': { bgcolor: 'rgba(63, 95, 168, 0.2)' },
        }}
      >
        {n}
      </Box>
      {source && (
        <Popover
          open={Boolean(anchor)}
          anchorEl={anchor}
          onClose={() => setAnchor(null)}
          anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}
          slotProps={{ paper: { sx: { p: 1.5, maxWidth: 480 } } }}
        >
          <SourceCard
            source={source}
            action={onShow ? { label: 'Show in mind map', onClick: () => (onShow(n), setAnchor(null)) } : undefined}
          />
        </Popover>
      )}
    </>
  );
}

export function SourceList({ sources, counts }: { sources: Sources; counts?: Map<number, number> }) {
  const [query, setQuery] = useState('');
  const list = useMemo(() => {
    const q = query.trim().toLowerCase();
    return Object.values(sources)
      .filter((s) => !q || `${s.title} ${s.url} ${s.snippets.join(' ')}`.toLowerCase().includes(q))
      .sort((a, b) => (counts?.get(b.id) ?? 0) - (counts?.get(a.id) ?? 0) || a.id - b.id);
  }, [sources, counts, query]);
  return (
    <Box>
      <TextField
        size="small"
        fullWidth
        placeholder={`Search ${Object.keys(sources).length} sources`}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        sx={{ mb: 1 }}
      />
      {list.map((source) => (
        <Box key={source.id} sx={{ borderBottom: 1, borderColor: 'divider' }}>
          <SourceCard source={source} dense />
          {counts && (counts.get(source.id) ?? 0) > 0 && (
            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: -0.5, mb: 0.5 }}>
              cited {counts.get(source.id)}× in the conversation
            </Typography>
          )}
        </Box>
      ))}
      {list.length === 0 && (
        <Typography color="text.secondary" sx={{ py: 2 }}>
          No sources {query ? 'match' : 'yet'}.
        </Typography>
      )}
    </Box>
  );
}
