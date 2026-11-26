import { Box, Stack, Typography } from '@mui/material';
import type { ReactNode } from 'react';
import type { CalloutData, Cites as CiteList, Sources, VisualBlock, VisualFormat } from '../../../shared/types.ts';
import { CitationChip } from '../Sources.tsx';
import ConceptMap from './ConceptMap.tsx';

export const FORMAT_LABEL: Record<VisualFormat, string> = {
  lead: 'Summary',
  flowchart: 'Flowchart',
  tree: 'Tree',
  concept_map: 'Concept map',
  comparison: 'Comparison table',
  evidence: 'Evidence chart',
  bullets: 'Bullets',
  hub: 'Hub',
  callout: 'Callout',
  text: 'Text',
};

/** Citation chips for a list of source numbers; unknown sources are skipped. */
export function Cites({
  list,
  sources,
  onShowSource,
}: {
  list?: CiteList;
  sources?: Sources;
  onShowSource?: (id: number) => void;
}) {
  const numbers = (list ?? []).filter((n) => Number.isFinite(n) && n > 0);
  if (numbers.length === 0) return null;
  return (
    <>
      {numbers.map((n) => (
        <CitationChip key={n} n={n} source={sources?.[String(n)]} onShow={onShowSource} />
      ))}
    </>
  );
}

/** An uppercase format label; `tone` tints the chip. */
export function FormatTag({ format, tone = 'plain' }: { format: VisualFormat; tone?: 'plain' | 'primary' }) {
  return (
    <Box
      component="span"
      sx={{
        display: 'inline-block',
        flex: 'none',
        fontSize: '10.5px',
        fontWeight: 700,
        lineHeight: 1.5,
        textTransform: 'uppercase',
        letterSpacing: '0.05em',
        px: 0.8,
        py: '1px',
        borderRadius: 99,
        whiteSpace: 'nowrap',
        bgcolor: tone === 'primary' ? 'rgba(63, 95, 168, 0.14)' : 'rgba(63, 95, 168, 0.08)',
        color: 'primary.main',
        alignSelf: 'center',
      }}
    >
      {FORMAT_LABEL[format] ?? format}
    </Box>
  );
}

/** A small muted line shown when a block has no content to draw. */
function Empty({ children }: { children: ReactNode }) {
  return (
    <Typography variant="body2" color="text.secondary">
      {children}
    </Typography>
  );
}

function Lead({ data, sources, onShowSource }: BlockProps<'lead'>) {
  if (!data.answer && data.takeaways.length === 0) return <Empty>No summary for this part.</Empty>;
  return (
    <Box>
      {data.answer && (
        <Typography sx={{ fontSize: 18, fontWeight: 600, lineHeight: 1.45, mb: 1.5 }}>{data.answer}</Typography>
      )}
      <Stack spacing={0.75}>
        {data.takeaways.map((t, i) => (
          <Stack key={i} direction="row" spacing={1.25} sx={{ alignItems: 'baseline' }}>
            <Box
              sx={{
                flex: 'none',
                width: 22,
                height: 22,
                borderRadius: '50%',
                bgcolor: 'primary.main',
                color: '#fff',
                fontSize: 12,
                display: 'grid',
                placeItems: 'center',
                transform: 'translateY(4px)',
              }}
            >
              {i + 1}
            </Box>
            <Typography variant="body2" sx={{ fontSize: 14.5 }}>
              {t.text}
              <Cites list={t.cites} sources={sources} onShowSource={onShowSource} />
            </Typography>
          </Stack>
        ))}
      </Stack>
    </Box>
  );
}

function Flowchart({ data, sources, onShowSource }: BlockProps<'flowchart'>) {
  if (data.steps.length === 0) return <Empty>No steps for this part.</Empty>;
  return (
    <Box
      sx={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fill, minmax(190px, 1fr))',
        columnGap: '30px',
        rowGap: '26px',
      }}
    >
      {data.steps.map((s, i) => (
        <Box
          key={i}
          sx={{
            position: 'relative',
            border: '2px solid',
            borderStyle: s.decision ? 'dashed' : 'solid',
            borderColor: s.decision ? 'warning.main' : 'primary.main',
            borderRadius: '10px',
            px: 1.5,
            py: 1.25,
            bgcolor: 'background.paper',
            '&::before': {
              content: `"${s.decision ? '?' : i + 1}"`,
              position: 'absolute',
              top: '-11px',
              left: 10,
              bgcolor: s.decision ? 'warning.main' : 'primary.main',
              color: '#fff',
              fontSize: 11,
              fontWeight: 700,
              borderRadius: 99,
              px: 1,
              py: '1px',
            },
            // Arrows read left to right and wrap with the grid; the last step has none.
            '&::after':
              i < data.steps.length - 1
                ? {
                    content: '"\\2192"',
                    position: 'absolute',
                    right: '-24px',
                    top: '50%',
                    transform: 'translateY(-50%)',
                    color: '#9aa3b5',
                    fontSize: 18,
                    '@media (max-width: 599px)': { display: 'none' },
                  }
                : undefined,
          }}
        >
          <Box component="span" sx={{ display: 'block', fontWeight: 700, fontSize: 14, mb: '2px' }}>
            {s.title}
          </Box>
          <Typography component="span" sx={{ fontSize: 13.5, lineHeight: 1.5 }}>
            {s.text}{' '}
            <Cites list={s.cites} sources={sources} onShowSource={onShowSource} />
          </Typography>
        </Box>
      ))}
    </Box>
  );
}

function Tree({ data, sources, onShowSource }: BlockProps<'tree'>) {
  if (!data.root && data.branches.length === 0) return <Empty>No outline for this part.</Empty>;
  return (
    <Box sx={{ display: 'flex', alignItems: 'flex-start', overflowX: 'auto', py: 0.5 }}>
      <Box
        sx={{
          flex: 'none',
          alignSelf: 'center',
          width: 180,
          bgcolor: 'primary.main',
          color: '#fff',
          fontWeight: 600,
          textAlign: 'center',
          px: 2,
          py: 1.5,
          borderRadius: '10px',
        }}
      >
        {data.root}
      </Box>
      <Box
        sx={{
          position: 'relative',
          flex: 1,
          minWidth: 0,
          pl: '30px',
          display: 'grid',
          gap: 1.25,
          '&::before': {
            content: '""',
            position: 'absolute',
            left: '14px',
            top: '14px',
            bottom: '14px',
            borderLeft: '2px solid #c9cfe0',
          },
        }}
      >
        {data.branches.map((b, i) => (
          <Box
            key={i}
            sx={{
              position: 'relative',
              '&::before': {
                content: '""',
                position: 'absolute',
                left: '-16px',
                top: '14px',
                width: '16px',
                borderTop: '2px solid #c9cfe0',
              },
            }}
          >
            <Box
              component="span"
              sx={{
                display: 'inline-block',
                border: '2px solid',
                borderColor: 'primary.main',
                borderRadius: '8px',
                px: 1.25,
                py: '3px',
                fontSize: 14,
                fontWeight: 600,
                bgcolor: 'background.paper',
              }}
            >
              {b.label}
            </Box>
            {b.children.length > 0 && (
              <Box sx={{ display: 'grid', gap: '4px', mt: 0.75, ml: 2 }}>
                {b.children.map((k, j) => (
                  <Box
                    key={j}
                    sx={{
                      fontSize: 13,
                      borderLeft: '3px solid #9fb3dc',
                      px: 1.25,
                      py: '3px',
                      bgcolor: 'background.default',
                      borderRadius: '0 6px 6px 0',
                    }}
                  >
                    <Box component="b">{k.label}</Box>
                    {k.note && <Box component="span" sx={{ color: 'text.secondary' }}> · {k.note}</Box>}{' '}
                    <Cites list={k.cites} sources={sources} onShowSource={onShowSource} />
                  </Box>
                ))}
              </Box>
            )}
          </Box>
        ))}
      </Box>
    </Box>
  );
}

function Comparison({ data, sources, onShowSource }: BlockProps<'comparison'>) {
  if (data.columns.length === 0 && data.rows.length === 0) return <Empty>No comparison for this part.</Empty>;
  const head = {
    bgcolor: 'background.default',
    fontSize: '11.5px',
    textTransform: 'uppercase',
    letterSpacing: '0.05em',
    color: 'text.secondary',
    fontWeight: 600,
  };
  return (
    <Box sx={{ overflowX: 'auto' }}>
      <Box
        component="table"
        sx={{
          width: '100%',
          borderCollapse: 'collapse',
          fontSize: 13.5,
          '& th, & td': { textAlign: 'left', verticalAlign: 'top', px: 1.25, py: 1, borderBottom: 1, borderColor: 'divider' },
        }}
      >
        <Box component="thead" sx={{ '& th': head }}>
          <tr>
            <th />
            {data.columns.map((c, i) => (
              <th key={i}>{c}</th>
            ))}
          </tr>
        </Box>
        <Box component="tbody">
          {data.rows.map((r, i) => (
            <tr key={i}>
              <Box component="td" sx={{ fontWeight: 600 }}>
                {r.label} <Cites list={r.cites} sources={sources} onShowSource={onShowSource} />
              </Box>
              {data.columns.map((_, j) => (
                <Box component="td" key={j}>
                  {r.cells[j] ?? ''}
                </Box>
              ))}
            </tr>
          ))}
        </Box>
      </Box>
    </Box>
  );
}

function Evidence({ data, sources, onShowSource }: BlockProps<'evidence'>) {
  if (data.findings.length === 0) return <Empty>No figures for this part.</Empty>;
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(290px, 1fr))', gap: 1.5 }}>
      {data.findings.map((f, i) => {
        const max = Math.max(...f.series.map((s) => Math.abs(Number(s.value)) || 0)) || 1;
        return (
          <Box key={i} sx={{ border: 1, borderColor: 'divider', borderRadius: '10px', px: 1.75, py: 1.5, bgcolor: 'background.paper' }}>
            <Typography sx={{ fontSize: 14, fontWeight: 700, mb: 0.75 }}>{f.title}</Typography>
            {f.series.map((s, j) => (
              <Box
                key={j}
                sx={{ display: 'grid', gridTemplateColumns: '120px minmax(0, 1fr) auto', alignItems: 'center', gap: 1, fontSize: 12.5, my: 0.6 }}
              >
                <Box sx={{ color: 'text.secondary', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis' }}>{s.label}</Box>
                <Box sx={{ height: 12, bgcolor: 'background.default', borderRadius: '6px', overflow: 'hidden' }}>
                  <Box
                    sx={{
                      height: '100%',
                      width: `${(Math.abs(Number(s.value)) / max) * 100}%`,
                      borderRadius: '6px',
                      bgcolor: j % 2 ? '#9fb3dc' : 'primary.main',
                    }}
                  />
                </Box>
                <Box sx={{ fontWeight: 600, textAlign: 'right', fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' }}>
                  {s.value}
                  {s.unit && !String(s.unit).startsWith('%') ? ' ' : ''}
                  {s.unit}
                </Box>
              </Box>
            ))}
            <Box sx={{ mt: 0.75, display: 'flex', alignItems: 'baseline', gap: 0.5, flexWrap: 'wrap' }}>
              <Typography component="span" sx={{ fontSize: 12, color: 'text.secondary' }}>
                {f.note}
              </Typography>
              <Cites list={f.cite ? [f.cite] : []} sources={sources} onShowSource={onShowSource} />
              <Box
                component="span"
                sx={{
                  fontSize: '10.5px',
                  fontWeight: 700,
                  px: 0.75,
                  borderRadius: 99,
                  ml: 0.5,
                  whiteSpace: 'nowrap',
                  color: f.verified ? '#2e7d32' : '#b5631c',
                  bgcolor: f.verified ? '#e7f3e8' : '#fbefe2',
                }}
              >
                {f.verified ? 'in source' : 'not in stored passages'}
              </Box>
            </Box>
          </Box>
        );
      })}
    </Box>
  );
}

function Bullets({ data, sources, onShowSource }: BlockProps<'bullets'>) {
  if (data.items.length === 0) return <Empty>No points for this part.</Empty>;
  return (
    <Box component="ul" sx={{ m: 0, pl: 3, maxWidth: 860, '& > li::marker': { color: 'primary.main' } }}>
      {data.items.map((item, i) => (
        <Box component="li" key={i} sx={{ mb: 1.25, pl: 0.5 }}>
          <Box component="span" sx={{ fontSize: 15, fontWeight: 700 }}>
            {item.title}
          </Box>
          <Typography sx={{ mt: 0.5, fontSize: 14, color: '#3b4150' }}>
            {item.text} <Cites list={item.cites} sources={sources} onShowSource={onShowSource} />
          </Typography>
        </Box>
      ))}
    </Box>
  );
}

function Hub({ data, sources, onShowSource }: BlockProps<'hub'>) {
  const spokes = data.spokes ?? [];
  if (!data.center && spokes.length === 0) return <Empty>No hub for this part.</Empty>;
  const half = Math.ceil(spokes.length / 2);
  const side = (s: (typeof spokes)[number], i: number) => {
    const left = i < half;
    const row = (left ? i : i - half) + 2;
    return (
      <Box
        key={i}
        sx={{
          gridColumn: { xs: '1', sm: left ? '1' : '3' },
          gridRow: { xs: 'auto', sm: row },
          textAlign: { xs: 'left', sm: left ? 'right' : 'left' },
          border: 1,
          borderColor: 'divider',
          borderRadius: '8px',
          px: 1.5,
          py: 1,
          fontSize: 13,
          bgcolor: 'background.paper',
          [left ? 'borderRight' : 'borderLeft']: { xs: 1, sm: 3 },
          [left ? 'borderRightColor' : 'borderLeftColor']: { xs: 'divider', sm: 'primary.main' },
        }}
      >
        <Box component="b" sx={{ display: 'block', fontSize: 13.5 }}>
          {s.label}
        </Box>
        <Box component="span">
          {s.text} <Cites list={s.cites} sources={sources} onShowSource={onShowSource} />
        </Box>
      </Box>
    );
  };
  return (
    <Box
      sx={{
        display: 'grid',
        gridTemplateColumns: { xs: '1fr', sm: `1fr 200px 1fr` },
        columnGap: 2.25,
        rowGap: 1.25,
        // Spokes are centred on the row line they share with their height, as in the prototype.
        alignItems: 'start',
      }}
    >
      {data.center && (
        <Box
          sx={{
            gridColumn: { xs: '1', sm: '2' },
            gridRow: { xs: '1', sm: '2' },
            alignSelf: 'center',
            justifySelf: { xs: 'center', sm: 'stretch' },
            width: { xs: 180, sm: 'auto' },
            height: 'auto',
            bgcolor: 'primary.main',
            color: '#fff',
            fontWeight: 600,
            textAlign: 'center',
            borderRadius: '50%',
            aspectRatio: '1',
            display: 'grid',
            placeItems: 'center',
            p: 2.25,
            fontSize: 14.5,
            wordBreak: 'break-word',
          }}
        >
          {data.center}
        </Box>
      )}
      {spokes.map(side)}
    </Box>
  );
}

const CALLOUT_TONE: Record<CalloutData['kind'], { bg: string; border: string }> = {
  caution: { bg: '#fbefe2', border: '#b5631c' },
  open_question: { bg: '#f1ecf8', border: '#6a4c93' },
  key_point: { bg: '#e8edf7', border: '#3f5fa8' },
};

function Callout({ data, sources, onShowSource }: BlockProps<'callout'>) {
  const kind: CalloutData['kind'] = Object.hasOwn(CALLOUT_TONE, data.kind) ? data.kind : 'key_point';
  const tone = CALLOUT_TONE[kind];
  if (!data.title && !data.text) return <Empty>Nothing to call out.</Empty>;
  return (
    <Box sx={{ borderRadius: '10px', px: 2, py: 1.5, fontSize: 14, borderLeft: '5px solid', bgcolor: tone.bg, borderColor: tone.border }}>
      <Box sx={{ fontSize: '10.5px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', opacity: 0.75 }}>
        {kind.replace('_', ' ')}
      </Box>
      {data.title && (
        <Box component="b" sx={{ display: 'block', mb: '2px' }}>
          {data.title}
        </Box>
      )}
      <Box component="span">
        {data.text} <Cites list={data.cites} sources={sources} onShowSource={onShowSource} />
      </Box>
    </Box>
  );
}

const RENDERERS = { lead: Lead, flowchart: Flowchart, tree: Tree, comparison: Comparison, evidence: Evidence, bullets: Bullets, hub: Hub, callout: Callout } as const;

type Props<F extends keyof typeof RENDERERS> = {
  data: Extract<VisualBlock, { format: F }>['data'];
  sources?: Sources;
  onShowSource?: (id: number) => void;
};
type BlockProps<F extends keyof typeof RENDERERS> = Props<F>;

/**
 * The visual for one block. Dispatches on `format`; `text` blocks have no visual of their own
 * (their original text is shown instead).
 */
export default function VisualBody({
  block,
  sources,
  onShowSource,
}: {
  block: VisualBlock;
  sources?: Sources;
  onShowSource?: (id: number) => void;
}) {
  if (block.format === 'concept_map') {
    return <ConceptMap data={block.data} sources={sources} />;
  }
  const Renderer = RENDERERS[block.format as keyof typeof RENDERERS] as
    | ((p: Props<'lead'>) => ReactNode)
    | undefined;
  if (!Renderer) return null;
  return <Renderer data={block.data as never} sources={sources} onShowSource={onShowSource} />;
}
