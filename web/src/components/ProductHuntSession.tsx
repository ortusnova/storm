import AutoAwesomeOutlinedIcon from '@mui/icons-material/AutoAwesomeOutlined';
import BlockOutlinedIcon from '@mui/icons-material/BlockOutlined';
import ChatOutlinedIcon from '@mui/icons-material/ChatOutlined';
import DownloadOutlinedIcon from '@mui/icons-material/DownloadOutlined';
import ExpandLessIcon from '@mui/icons-material/ExpandLess';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import ManageSearchOutlinedIcon from '@mui/icons-material/ManageSearchOutlined';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import PreviewOutlinedIcon from '@mui/icons-material/PreviewOutlined';
import RefreshIcon from '@mui/icons-material/Refresh';
import RestoreOutlinedIcon from '@mui/icons-material/RestoreOutlined';
import SendIcon from '@mui/icons-material/Send';
import ShoppingCartOutlinedIcon from '@mui/icons-material/ShoppingCartOutlined';
import StopIcon from '@mui/icons-material/Stop';
import TableChartOutlinedIcon from '@mui/icons-material/TableChartOutlined';
import TableViewOutlinedIcon from '@mui/icons-material/TableViewOutlined';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Chip,
  CircularProgress,
  Collapse,
  Dialog,
  DialogContent,
  DialogTitle,
  IconButton,
  Link,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TableSortLabel,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Tooltip,
  Typography,
  useMediaQuery,
} from '@mui/material';
import { useEffect, useMemo, useRef, useState } from 'react';
import { isEmptyCell, sortProducts, type SortDir } from '../../shared/sort.ts';
import {
  ACTIVE,
  type PhListing,
  type PhProduct,
  type ProductHuntSnapshot,
  type ProductStatus,
  type Progress,
  type Turn,
} from '../../shared/types.ts';
import { api, htmlExportUrl, odsExportUrl, reportUrl, useAction } from '../api.ts';
import Markdown from './Markdown.tsx';
import ShareButton from './PublishDialog.tsx';

const PICK_COL_WIDTH = 70;

function fmtMoney(v: number | null | undefined, currency = 'USD'): string {
  if (v == null || Number.isNaN(v)) return '—';
  const formatted = v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  return currency === 'USD' ? `$${formatted}` : `${formatted} ${currency}`;
}

export default function ProductHuntSession({
  snapshot,
  progress,
}: {
  snapshot: ProductHuntSnapshot;
  progress: Progress | null;
}) {
  const [view, setView] = useState<'workspace' | 'table' | 'preview'>('workspace');
  const [input, setInput] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [sourceModal, setSourceModal] = useState<number | null>(null);
  const [previewHtml, setPreviewHtml] = useState<string | null>(null);
  const [previewErr, setPreviewErr] = useState<string | null>(null);
  const [tableDirty, setTableDirty] = useState(false);
  const { pending, run } = useAction();
  const endRef = useRef<HTMLDivElement>(null);
  const narrow = useMediaQuery('(max-width: 1120px)');

  const busy = snapshot.job !== null || ACTIVE.includes(snapshot.status) || pending !== null;
  const hasResults = snapshot.report !== null || snapshot.products.length > 0 || snapshot.listings.length > 0;
  const needsResume = !busy && snapshot.turns.length === 0;
  const stage = snapshot.spec?.stage ?? 'discover';
  const shortlisted = useMemo(
    () => snapshot.products.filter((p) => p.status === 'shortlisted'),
    [snapshot.products],
  );
  const unsourcedShortlisted = useMemo(
    () => shortlisted.filter((p) => !p.sourcedAt),
    [shortlisted],
  );

  useEffect(() => {
    if (view === 'workspace') {
      endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
    }
  }, [snapshot.turns.length, view]);

  useEffect(() => {
    if (view !== 'preview' || !hasResults) return;
    let cancelled = false;
    setPreviewErr(null);
    api
      .previewPage(snapshot.id, '', true)
      .then((html) => {
        if (!cancelled) setPreviewHtml(html);
      })
      .catch((e: Error) => {
        if (!cancelled) setPreviewErr(e.message);
      });
    return () => {
      cancelled = true;
    };
  }, [view, hasResults, snapshot.id, snapshot.report?.created, snapshot.listings.length, snapshot.products.length]);

  const sendText = async (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    setError(null);
    try {
      await run('message', () => api.message(snapshot.id, trimmed));
      setTableDirty(false);
    } catch (e) {
      setError((e as Error).message);
      throw e;
    }
  };

  const send = async () => {
    const text = input.trim();
    if (!text || busy) return;
    setInput('');
    try {
      await sendText(text);
    } catch {
      setInput(text);
    }
  };

  const refineFromTable = async () => {
    if (busy || snapshot.turns.length === 0) return;
    await sendText(
      "I've updated my selections and comments in the choices table—please review my feedback, update the comparison, and help me narrow down or decide next steps.",
    );
  };

  const huntPurchaseOptions = async (refresh = false, geoAnchor?: string, radiusMiles?: number) => {
    if (busy) return;
    setError(null);
    try {
      await run('source', () =>
        api.sourceShortlist(snapshot.id, {
          refresh,
          geoAnchor: geoAnchor?.trim() ? geoAnchor.trim() : undefined,
          radiusMiles: radiusMiles && !Number.isNaN(radiusMiles) ? radiusMiles : undefined,
        }),
      );
      setTableDirty(false);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const fillMissingSpecs = async () => {
    if (busy) return;
    setError(null);
    try {
      await run('enrich', () => api.enrichSpecs(snapshot.id, { targetCoverage: 0.8 }));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const updateProduct = async (productId: number, patch: { status?: ProductStatus; userNotes?: string | null }) => {
    setError(null);
    try {
      await api.updateProduct(snapshot.id, productId, patch);
      setTableDirty(true);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const resume = async () => {
    setError(null);
    try {
      await run('resume', () => api.resume(snapshot.id));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const stop = async () => {
    try {
      await api.stop(snapshot.id);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const chosenSource = sourceModal !== null ? snapshot.sources[String(sourceModal)] : null;

  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column', minHeight: 0 }}>
      {/* Action & View Bar */}
      <Box
        sx={{
          px: 2.5,
          py: 1,
          borderBottom: 1,
          borderColor: 'divider',
          bgcolor: 'background.paper',
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          gap: 1.25,
        }}
      >
        <ToggleButtonGroup
          size="small"
          exclusive
          value={view}
          onChange={(_, v) => v && setView(v)}
          aria-label="Product Hunt view"
        >
          <ToggleButton value="workspace">
            <ChatOutlinedIcon sx={{ fontSize: 16, mr: 0.75 }} />
            Workspace
          </ToggleButton>
          <ToggleButton value="table" disabled={snapshot.products.length === 0}>
            <TableChartOutlinedIcon sx={{ fontSize: 16, mr: 0.75 }} />
            Choices Table ({snapshot.products.length})
          </ToggleButton>
          <ToggleButton value="preview" disabled={!hasResults}>
            <PreviewOutlinedIcon sx={{ fontSize: 16, mr: 0.75 }} />
            Visual Preview
          </ToggleButton>
        </ToggleButtonGroup>

        <Stack direction="row" spacing={0.75} sx={{ flexWrap: 'wrap', alignItems: 'center' }}>
          <Chip
            size="small"
            color={stage === 'source' ? 'success' : 'primary'}
            variant={stage === 'source' ? 'filled' : 'outlined'}
            label={stage === 'source' ? 'Stage 2 · Purchase Options' : 'Stage 1 · Discover & Narrow'}
          />
          {snapshot.spec?.domainMode && (
            <Chip size="small" variant="outlined" label={snapshot.spec.domainMode.replace('_', ' ')} />
          )}
          {snapshot.spec?.geoAnchor && (
            <Chip
              size="small"
              variant="outlined"
              label={`${snapshot.spec.geoAnchor}${snapshot.spec.radiusMiles ? ` · ${snapshot.spec.radiusMiles} mi` : ''}`}
            />
          )}
          <Chip
            size="small"
            color={shortlisted.length > 0 ? 'primary' : 'default'}
            label={`${shortlisted.length} shortlisted`}
          />
          {snapshot.listings.length > 0 && <Chip size="small" label={`${snapshot.listings.length} listings`} />}
        </Stack>

        <Box sx={{ flex: 1 }} />

        {hasResults && (
          <Stack direction="row" spacing={0.75} sx={{ alignItems: 'center' }}>
            <Button
              size="small"
              variant="outlined"
              startIcon={<TableViewOutlinedIcon />}
              component="a"
              href={odsExportUrl(snapshot.id)}
            >
              Spreadsheet (.ods)
            </Button>
            <Button
              size="small"
              variant="text"
              startIcon={<DownloadOutlinedIcon />}
              component="a"
              href={htmlExportUrl(snapshot.id, true)}
            >
              HTML
            </Button>
            <Button size="small" variant="text" component="a" href={reportUrl(snapshot.id)}>
              Markdown
            </Button>
            {snapshot.report && (
              <ShareButton
                snapshot={snapshot}
                publication={snapshot.report.publication}
                previewKey={`${snapshot.report.created ?? ''}-${snapshot.listings.length}-${shortlisted.length}`}
                progress={progress?.text}
              />
            )}
          </Stack>
        )}
      </Box>

      {/* Main Content */}
      {view === 'preview' ? (
        <Box sx={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', bgcolor: '#f6f4ef' }}>
          {previewErr && (
            <Alert severity="error" sx={{ m: 2 }}>
              {previewErr}
            </Alert>
          )}
          {previewHtml === null && !previewErr && (
            <Box sx={{ p: 4, display: 'flex', alignItems: 'center', gap: 1.5, color: 'text.secondary' }}>
              <CircularProgress size={20} />
              <Typography variant="body2">Rendering interactive comparison preview…</Typography>
            </Box>
          )}
          {previewHtml !== null && (
            <Box
              component="iframe"
              title="Product Hunt Visual Preview"
              sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox"
              srcDoc={previewHtml}
              sx={{ flex: 1, width: '100%', border: 0 }}
            />
          )}
        </Box>
      ) : view === 'table' ? (
        <Box sx={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
          <ChoicesTablePanel
            snapshot={snapshot}
            progress={progress}
            busy={busy}
            fullWidth
            tableDirty={tableDirty}
            shortlistedCount={shortlisted.length}
            unsourcedCount={unsourcedShortlisted.length}
            onUpdateProduct={updateProduct}
            onRefineWithFeedback={() => void refineFromTable()}
            onEnrich={() => void fillMissingSpecs()}
            onSource={(refresh, geo, rad) => void huntPurchaseOptions(refresh, geo, rad)}
            onStop={() => void stop()}
          />
        </Box>
      ) : (
        <Box
          sx={{
            flex: 1,
            minHeight: 0,
            display: 'grid',
            gridTemplateColumns:
              snapshot.products.length > 0 && !narrow ? 'minmax(340px, 38%) minmax(0, 1fr)' : '1fr',
            gridTemplateRows:
              snapshot.products.length > 0 && narrow ? 'minmax(0, 1fr) minmax(260px, 48%)' : '1fr',
          }}
        >
          {/* Left: Conversation + Composer */}
          <Box sx={{ display: 'flex', flexDirection: 'column', minHeight: 0, minWidth: 0 }}>
            <Box sx={{ flex: 1, minHeight: 0, overflow: 'auto', px: { xs: 2, md: 3 }, py: 2.5 }}>
              <Box sx={{ maxWidth: 820, mx: 'auto', display: 'flex', flexDirection: 'column', gap: 2 }}>
                <UserMessage text={snapshot.topic} />

                {snapshot.turns.map((turn) =>
                  turn.speaker === 'guest' ? (
                    <UserMessage key={turn.index} text={turn.markdown} />
                  ) : (
                    <AssistantTurn
                      key={turn.index}
                      turn={turn}
                      sources={snapshot.sources}
                      onShowSource={(n) => setSourceModal(n)}
                    />
                  ),
                )}

                {busy && (
                  <Paper variant="outlined" sx={{ p: 2, display: 'flex', alignItems: 'center', gap: 1.5, bgcolor: '#faf9f5' }}>
                    <CircularProgress size={18} />
                    <Typography variant="body2" color="text.secondary" sx={{ flex: 1 }}>
                      {progress?.text ||
                        (stage === 'source'
                          ? 'Hunting purchase options, dealers, and pricing…'
                          : 'Researching reviews, specs, and candidate options…')}
                    </Typography>
                    {snapshot.job?.stoppable && (
                      <Button size="small" color="warning" startIcon={<StopIcon />} onClick={() => void stop()}>
                        Stop
                      </Button>
                    )}
                  </Paper>
                )}

                {needsResume && (
                  <Alert
                    severity="info"
                    action={
                      <Button size="small" startIcon={<PlayArrowIcon />} onClick={() => void resume()}>
                        Resume hunt
                      </Button>
                    }
                  >
                    The initial product hunt did not complete.
                  </Alert>
                )}

                {error && <Alert severity="error">{error}</Alert>}
                <div ref={endRef} />
              </Box>
            </Box>

            {/* Multi-turn Composer */}
            <Box
              sx={{
                borderTop: 1,
                borderColor: 'divider',
                bgcolor: 'background.paper',
                px: { xs: 2, md: 3 },
                py: 1.5,
              }}
            >
              <Stack direction="row" spacing={1.25} sx={{ maxWidth: 820, mx: 'auto', alignItems: 'flex-end' }}>
                <TextField
                  fullWidth
                  multiline
                  maxRows={4}
                  size="small"
                  disabled={busy || snapshot.turns.length === 0}
                  placeholder={
                    snapshot.turns.length === 0
                      ? 'Wait for the initial discovery research to finish…'
                      : stage === 'discover'
                        ? 'Answer clarifying questions, narrow options, or ask to compare specific models…'
                        : 'Ask to widen search radius, check used/other marketplaces, or compare offers…'
                  }
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault();
                      void send();
                    }
                  }}
                />
                {busy && snapshot.job?.stoppable ? (
                  <Button variant="outlined" color="warning" startIcon={<StopIcon />} onClick={() => void stop()}>
                    Stop
                  </Button>
                ) : (
                  <Button
                    variant="contained"
                    endIcon={<SendIcon />}
                    disabled={busy || !input.trim() || snapshot.turns.length === 0}
                    onClick={() => void send()}
                  >
                    Send
                  </Button>
                )}
              </Stack>
            </Box>
          </Box>

          {/* Right: Mutating Choices Table */}
          {snapshot.products.length > 0 && (
            <Paper
              variant="outlined"
              square
              sx={{
                display: 'flex',
                flexDirection: 'column',
                minHeight: 0,
                minWidth: 0,
                borderTop: narrow ? 1 : 0,
                borderBottom: 0,
                borderRight: 0,
                borderLeft: narrow ? 0 : 1,
                borderColor: 'divider',
                bgcolor: '#faf9f5',
              }}
            >
              <ChoicesTablePanel
                snapshot={snapshot}
                progress={progress}
                busy={busy}
                fullWidth={false}
                tableDirty={tableDirty}
                shortlistedCount={shortlisted.length}
                unsourcedCount={unsourcedShortlisted.length}
                onUpdateProduct={updateProduct}
                onRefineWithFeedback={() => void refineFromTable()}
                onEnrich={() => void fillMissingSpecs()}
                onSource={(refresh, geo, rad) => void huntPurchaseOptions(refresh, geo, rad)}
                onStop={() => void stop()}
                onExpandFull={() => setView('table')}
              />
            </Paper>
          )}
        </Box>
      )}

      {/* Citation Source Dialog */}
      <Dialog open={sourceModal !== null} onClose={() => setSourceModal(null)} maxWidth="sm" fullWidth>
        <DialogTitle>Source [{sourceModal}]</DialogTitle>
        <DialogContent dividers>
          {chosenSource ? (
            <Stack spacing={1.25}>
              <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
                {chosenSource.title}
              </Typography>
              <Link href={chosenSource.url} target="_blank" rel="noopener noreferrer" sx={{ overflowWrap: 'anywhere' }}>
                {chosenSource.url}
              </Link>
              {chosenSource.description && (
                <Typography variant="body2" color="text.secondary">
                  {chosenSource.description}
                </Typography>
              )}
            </Stack>
          ) : (
            <Typography variant="body2" color="text.secondary">
              Source details not available.
            </Typography>
          )}
        </DialogContent>
      </Dialog>
    </Box>
  );
}

// --------------------------------------------------------------------------- Mutating Choices Table

function ChoicesTablePanel({
  snapshot,
  progress,
  busy,
  fullWidth,
  tableDirty,
  shortlistedCount,
  unsourcedCount,
  onUpdateProduct,
  onRefineWithFeedback,
  onEnrich,
  onSource,
  onStop,
  onExpandFull,
}: {
  snapshot: ProductHuntSnapshot;
  progress: Progress | null;
  busy: boolean;
  fullWidth: boolean;
  tableDirty: boolean;
  shortlistedCount: number;
  unsourcedCount: number;
  onUpdateProduct: (productId: number, patch: { status?: ProductStatus; userNotes?: string | null }) => Promise<void>;
  onRefineWithFeedback: () => void;
  onEnrich: () => void;
  onSource: (refresh: boolean, geoAnchor?: string, radiusMiles?: number) => void;
  onStop: () => void;
  onExpandFull?: () => void;
}) {
  const [showEliminated, setShowEliminated] = useState(false);
  const [showLocationEdit, setShowLocationEdit] = useState(false);
  const [sortKey, setSortKey] = useState<string>('status');
  const [sortDir, setSortDir] = useState<SortDir>('asc');
  const [geoInput, setGeoInput] = useState(snapshot.spec?.geoAnchor ?? '');
  const [radiusInput, setRadiusInput] = useState(
    snapshot.spec?.radiusMiles != null ? String(snapshot.spec.radiusMiles) : '',
  );

  useEffect(() => {
    setGeoInput(snapshot.spec?.geoAnchor ?? '');
    setRadiusInput(snapshot.spec?.radiusMiles != null ? String(snapshot.spec.radiusMiles) : '');
  }, [snapshot.spec?.geoAnchor, snapshot.spec?.radiusMiles]);

  const toggleSort = (key: string, defaultDir: SortDir = 'asc') => {
    if (sortKey === key) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortKey(key);
      setSortDir(defaultDir);
    }
  };

  const activeProducts = useMemo(
    () => sortProducts(snapshot.products.filter((p) => p.status !== 'eliminated'), sortKey, sortDir),
    [snapshot.products, sortKey, sortDir],
  );
  const eliminatedProducts = useMemo(
    () => sortProducts(snapshot.products.filter((p) => p.status === 'eliminated'), sortKey, sortDir),
    [snapshot.products, sortKey, sortDir],
  );

  const listingsByProduct = useMemo(() => {
    const map = new Map<number, PhListing[]>();
    for (const l of snapshot.listings) {
      if (l.productId == null) continue;
      const list = map.get(l.productId) ?? [];
      list.push(l);
      map.set(l.productId, list);
    }
    return map;
  }, [snapshot.listings]);

  const specCols = useMemo(() => {
    const cols = [...(snapshot.spec?.specColumns ?? [])];
    for (const p of snapshot.products) {
      for (const k of Object.keys(p.specs || {})) {
        if (!cols.includes(k)) cols.push(k);
      }
    }
    return cols;
  }, [snapshot.spec?.specColumns, snapshot.products]);

  const coverage = useMemo(() => {
    const canonCols = snapshot.spec?.specColumns ?? [];
    if (canonCols.length === 0 || activeProducts.length === 0) return null;
    const focus =
      shortlistedCount > 0
        ? activeProducts.filter((p) => p.status === 'shortlisted')
        : [...activeProducts]
            .sort(
              (a, b) =>
                canonCols.filter((c) => !isEmptyCell(b.specs?.[c])).length -
                canonCols.filter((c) => !isEmptyCell(a.specs?.[c])).length,
            )
            .slice(0, 10);
    const total = focus.length * canonCols.length;
    let filled = 0;
    for (const p of focus) {
      for (const c of canonCols) {
        if (!isEmptyCell(p.specs?.[c])) filled += 1;
      }
    }
    return { filled, total, pct: total > 0 ? Math.round((filled / total) * 100) : 100, count: focus.length };
  }, [snapshot.spec?.specColumns, activeProducts, shortlistedCount]);

  const stage = snapshot.spec?.stage ?? 'discover';
  const sourceLabel =
    shortlistedCount === 0
      ? 'Check models to shortlist'
      : stage === 'source' && unsourcedCount > 0 && unsourcedCount < shortlistedCount
        ? `Hunt options for ${unsourcedCount} new`
        : stage === 'source' && unsourcedCount === 0
          ? `Refresh purchase options (${shortlistedCount})`
          : `Hunt purchase options (${shortlistedCount})`;

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0 }}>
      {/* Header */}
      <Box
        sx={{
          px: 2,
          py: 1.25,
          borderBottom: 1,
          borderColor: 'divider',
          bgcolor: 'background.paper',
          display: 'flex',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 1,
        }}
      >
        <Box sx={{ flex: 1, minWidth: 180 }}>
          <Typography variant="subtitle2" sx={{ fontWeight: 700, lineHeight: 1.25 }}>
            Choices &amp; Shortlist
          </Typography>
          <Typography variant="caption" color="text.secondary">
            Click headers to sort, check models you like, and leave comments to steer the next turn.
          </Typography>
        </Box>
        {coverage && (
          <Tooltip
            title={`${coverage.filled} of ${coverage.total} requested spec cells filled across ${
              shortlistedCount > 0 ? 'shortlisted' : `top ${coverage.count}`
            } models (target 80%)`}
          >
            <Chip
              size="small"
              color={coverage.pct >= 80 ? 'success' : 'warning'}
              variant="outlined"
              label={`Data ${coverage.pct}%`}
            />
          </Tooltip>
        )}
        {coverage && coverage.pct < 80 && (
          <Button
            size="small"
            variant="outlined"
            startIcon={<ManageSearchOutlinedIcon />}
            disabled={busy || snapshot.turns.length === 0}
            onClick={onEnrich}
            sx={{ flexShrink: 0 }}
          >
            Fill missing specs
          </Button>
        )}
        {onExpandFull && (
          <Button size="small" variant="text" onClick={onExpandFull} sx={{ flexShrink: 0 }}>
            Full table
          </Button>
        )}
      </Box>

      {fullWidth && busy && (
        <Box
          sx={{
            px: 2,
            py: 0.75,
            borderBottom: 1,
            borderColor: 'divider',
            bgcolor: '#faf9f5',
            display: 'flex',
            alignItems: 'center',
            gap: 1.25,
          }}
        >
          <CircularProgress size={15} />
          <Typography variant="caption" color="text.secondary" sx={{ flex: 1 }}>
            {progress?.text || 'Hunting missing specs & benchmarks…'}
          </Typography>
          {snapshot.job?.stoppable && (
            <Button size="small" color="warning" startIcon={<StopIcon />} onClick={onStop}>
              Stop
            </Button>
          )}
        </Box>
      )}

      {/* Scrollable Table */}
      <TableContainer sx={{ flex: 1, minHeight: 0, overflow: 'auto', bgcolor: 'background.paper' }}>
        <Table size="small" stickyHeader>
          <TableHead>
            <TableRow>
              <TableCell
                sortDirection={sortKey === 'status' ? sortDir : false}
                sx={{
                  bgcolor: '#f3f1eb',
                  width: PICK_COL_WIDTH,
                  minWidth: PICK_COL_WIDTH,
                  maxWidth: PICK_COL_WIDTH,
                  boxSizing: 'border-box',
                  px: 1,
                  position: 'sticky',
                  left: 0,
                  zIndex: 4,
                  whiteSpace: 'nowrap',
                }}
              >
                <TableSortLabel
                  active={sortKey === 'status'}
                  direction={sortKey === 'status' ? sortDir : 'asc'}
                  onClick={() => toggleSort('status', 'asc')}
                  sx={{ fontSize: 12, fontWeight: 700 }}
                >
                  Pick
                </TableSortLabel>
              </TableCell>
              <TableCell
                sortDirection={sortKey === 'model' ? sortDir : false}
                sx={{
                  bgcolor: '#f3f1eb',
                  fontWeight: 700,
                  minWidth: 180,
                  maxWidth: 220,
                  boxSizing: 'border-box',
                  position: 'sticky',
                  left: PICK_COL_WIDTH,
                  zIndex: 4,
                  borderRight: '1px solid',
                  borderRightColor: 'divider',
                  boxShadow: '2px 0 4px rgba(0, 0, 0, 0.06)',
                }}
              >
                <TableSortLabel
                  active={sortKey === 'model'}
                  direction={sortKey === 'model' ? sortDir : 'asc'}
                  onClick={() => toggleSort('model', 'asc')}
                >
                  Model
                </TableSortLabel>
              </TableCell>
              <TableCell
                align="right"
                sortDirection={sortKey === 'price' ? sortDir : false}
                sx={{ bgcolor: '#f3f1eb', fontWeight: 700, whiteSpace: 'nowrap' }}
              >
                <TableSortLabel
                  active={sortKey === 'price'}
                  direction={sortKey === 'price' ? sortDir : 'asc'}
                  onClick={() => toggleSort('price', 'asc')}
                >
                  Price
                </TableSortLabel>
              </TableCell>
              {specCols.map((col) => {
                const key = `spec:${col}`;
                return (
                  <TableCell
                    key={col}
                    sortDirection={sortKey === key ? sortDir : false}
                    sx={{ bgcolor: '#f3f1eb', fontWeight: 700, whiteSpace: 'nowrap' }}
                  >
                    <TableSortLabel
                      active={sortKey === key}
                      direction={sortKey === key ? sortDir : 'desc'}
                      onClick={() => toggleSort(key, 'desc')}
                    >
                      {col}
                    </TableSortLabel>
                  </TableCell>
                );
              })}
              <TableCell sx={{ bgcolor: '#f3f1eb', fontWeight: 700, minWidth: 200 }}>Pros &amp; Cons</TableCell>
              <TableCell
                sortDirection={sortKey === 'notes' ? sortDir : false}
                sx={{ bgcolor: '#f3f1eb', fontWeight: 700, minWidth: fullWidth ? 220 : 180 }}
              >
                <TableSortLabel
                  active={sortKey === 'notes'}
                  direction={sortKey === 'notes' ? sortDir : 'asc'}
                  onClick={() => toggleSort('notes', 'asc')}
                >
                  Your Comments
                </TableSortLabel>
              </TableCell>
              <TableCell sx={{ bgcolor: '#f3f1eb', width: 38 }} />
            </TableRow>
          </TableHead>
          <TableBody>
            {activeProducts.map((p) => (
              <ProductChoiceRow
                key={p.id}
                product={p}
                listings={listingsByProduct.get(p.id) ?? []}
                specCols={specCols}
                disabled={busy}
                onUpdate={(patch) => void onUpdateProduct(p.id, patch)}
              />
            ))}
            {activeProducts.length === 0 && (
              <TableRow>
                <TableCell colSpan={specCols.length + 6}>
                  <Typography variant="body2" color="text.secondary" sx={{ py: 2, textAlign: 'center' }}>
                    All discovered options are currently dismissed. Restore one below or ask for new candidates.
                  </Typography>
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>

        {eliminatedProducts.length > 0 && (
          <Box sx={{ borderTop: 1, borderColor: 'divider', bgcolor: '#faf9f5' }}>
            <Button
              size="small"
              fullWidth
              color="inherit"
              onClick={() => setShowEliminated((v) => !v)}
              endIcon={showEliminated ? <ExpandLessIcon /> : <ExpandMoreIcon />}
              sx={{ justifyContent: 'space-between', px: 2, py: 0.75, color: 'text.secondary', textTransform: 'none' }}
            >
              Dismissed ({eliminatedProducts.length})
            </Button>
            <Collapse in={showEliminated}>
              <Table size="small">
                <TableBody>
                  {eliminatedProducts.map((p) => (
                    <ProductChoiceRow
                      key={p.id}
                      product={p}
                      listings={listingsByProduct.get(p.id) ?? []}
                      specCols={specCols}
                      disabled={busy}
                      onUpdate={(patch) => void onUpdateProduct(p.id, patch)}
                    />
                  ))}
                </TableBody>
              </Table>
            </Collapse>
          </Box>
        )}
      </TableContainer>

      {/* Footer Stage 2 Action Bar */}
      <Box
        sx={{
          px: 2,
          py: 1.25,
          borderTop: 1,
          borderColor: 'divider',
          bgcolor: '#f6f4ef',
          display: 'flex',
          flexDirection: 'column',
          gap: 1,
        }}
      >
        <Collapse in={showLocationEdit}>
          <Stack direction="row" spacing={1} sx={{ mb: 0.5 }}>
            <TextField
              size="small"
              label="Location (optional)"
              placeholder="e.g. Denver, CO"
              value={geoInput}
              onChange={(e) => setGeoInput(e.target.value)}
              sx={{ flex: 1, bgcolor: 'background.paper' }}
            />
            <TextField
              size="small"
              label="Radius (mi)"
              type="number"
              placeholder="250"
              value={radiusInput}
              onChange={(e) => setRadiusInput(e.target.value)}
              sx={{ width: 110, bgcolor: 'background.paper' }}
            />
          </Stack>
        </Collapse>

        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
          <Button
            size="small"
            variant="contained"
            color={stage === 'source' ? 'success' : 'primary'}
            startIcon={stage === 'source' && unsourcedCount === 0 ? <RefreshIcon /> : <ShoppingCartOutlinedIcon />}
            disabled={busy || shortlistedCount === 0}
            onClick={() =>
              onSource(
                stage === 'source' && unsourcedCount === 0,
                geoInput,
                radiusInput.trim() ? Number(radiusInput) : undefined,
              )
            }
          >
            {sourceLabel}
          </Button>

          {tableDirty && (
            <Button
              size="small"
              variant="outlined"
              startIcon={<AutoAwesomeOutlinedIcon />}
              disabled={busy || snapshot.turns.length === 0}
              onClick={onRefineWithFeedback}
            >
              Refine with my feedback
            </Button>
          )}

          <Box sx={{ flex: 1 }} />

          <Button
            size="small"
            variant="text"
            color="inherit"
            onClick={() => setShowLocationEdit((v) => !v)}
            sx={{ fontSize: 12, color: 'text.secondary', textTransform: 'none' }}
          >
            {showLocationEdit ? 'Hide location' : snapshot.spec?.geoAnchor ? `Area: ${snapshot.spec.geoAnchor}` : 'Set area'}
          </Button>
        </Stack>
      </Box>
    </Box>
  );
}

function ProductChoiceRow({
  product,
  listings,
  specCols,
  disabled,
  onUpdate,
}: {
  product: PhProduct;
  listings: PhListing[];
  specCols: string[];
  disabled: boolean;
  onUpdate: (patch: { status?: ProductStatus; userNotes?: string | null }) => void;
}) {
  const [note, setNote] = useState(product.userNotes ?? '');
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    setNote(product.userNotes ?? '');
  }, [product.userNotes]);

  const isShortlisted = product.status === 'shortlisted';
  const isEliminated = product.status === 'eliminated';
  const rowBg = isShortlisted ? '#eef3fc' : isEliminated ? '#f5f4f0' : '#ffffff';

  const commitNote = () => {
    const trimmed = note.trim();
    const current = (product.userNotes ?? '').trim();
    if (trimmed !== current) {
      onUpdate({ userNotes: trimmed || null });
    }
  };

  const hasOffersOrSummary = Boolean(product.summary) || listings.length > 0;

  return (
    <>
      <TableRow
        hover
        sx={{
          bgcolor: rowBg,
          opacity: isEliminated ? 0.6 : 1,
          '& > td': { verticalAlign: 'top', py: 1 },
        }}
      >
        <TableCell
          sx={{
            position: 'sticky',
            left: 0,
            zIndex: 2,
            bgcolor: rowBg,
            width: PICK_COL_WIDTH,
            minWidth: PICK_COL_WIDTH,
            maxWidth: PICK_COL_WIDTH,
            boxSizing: 'border-box',
            px: 1,
          }}
        >
          <Checkbox
            size="small"
            checked={isShortlisted}
            disabled={disabled}
            onChange={(e) => onUpdate({ status: e.target.checked ? 'shortlisted' : 'candidate' })}
            slotProps={{ input: { 'aria-label': `Shortlist ${product.brand} ${product.modelName}` } }}
          />
        </TableCell>

        <TableCell
          sx={{
            position: 'sticky',
            left: PICK_COL_WIDTH,
            zIndex: 2,
            bgcolor: rowBg,
            minWidth: 180,
            maxWidth: 220,
            boxSizing: 'border-box',
            borderRight: '1px solid',
            borderRightColor: 'divider',
            boxShadow: '2px 0 4px rgba(0, 0, 0, 0.06)',
          }}
        >
          <Stack spacing={0.25}>
            <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center' }}>
              <Typography variant="body2" sx={{ fontWeight: 700, lineHeight: 1.25 }}>
                {product.brand ? `${product.brand} ${product.modelName}` : product.modelName}
              </Typography>
              {product.specUrl && (
                <IconButton
                  size="small"
                  component="a"
                  href={product.specUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  sx={{ p: 0.25 }}
                >
                  <OpenInNewIcon sx={{ fontSize: 13 }} />
                </IconButton>
              )}
            </Stack>
            {(product.mpn || product.modelNumber) && (
              <Typography variant="caption" color="text.secondary">
                {product.mpn || product.modelNumber}
              </Typography>
            )}
            <Stack direction="row" spacing={0.5} sx={{ flexWrap: 'wrap', gap: 0.5, pt: 0.25 }}>
              {product.listingCount > 0 && (
                <Chip
                  size="small"
                  color="success"
                  variant="outlined"
                  label={`${product.listingCount} offers`}
                  sx={{ height: 20, fontSize: 11 }}
                />
              )}
              {hasOffersOrSummary && (
                <Button
                  size="small"
                  variant="text"
                  onClick={() => setExpanded((v) => !v)}
                  sx={{ minWidth: 0, px: 0.5, py: 0, fontSize: 11, textTransform: 'none', lineHeight: 1.4 }}
                >
                  {expanded ? 'Hide details' : listings.length > 0 ? 'View offers' : 'Summary'}
                </Button>
              )}
            </Stack>
          </Stack>
        </TableCell>

        <TableCell align="right" sx={{ whiteSpace: 'nowrap' }}>
          {product.bestPrice != null ? (
            <Box>
              <Typography variant="body2" sx={{ fontWeight: 700, color: 'success.dark' }}>
                {fmtMoney(product.bestPrice, product.currency)}
              </Typography>
              {product.msrp != null && (
                <Typography variant="caption" color="text.secondary">
                  MSRP {fmtMoney(product.msrp, product.currency)}
                </Typography>
              )}
            </Box>
          ) : (
            <Box>
              <Typography variant="body2">{fmtMoney(product.msrp, product.currency)}</Typography>
              {product.msrp != null && (
                <Typography variant="caption" color="text.secondary">
                  est. MSRP
                </Typography>
              )}
            </Box>
          )}
        </TableCell>

        {specCols.map((col) => {
          const raw = product.specs?.[col];
          const text = raw != null && raw !== '' ? String(raw).replace(/<br\s*\/?>/gi, '\n') : '—';
          return (
            <TableCell key={col} sx={{ fontSize: 12.5, whiteSpace: 'pre-line', minWidth: 110 }}>
              {text}
            </TableCell>
          );
        })}

        <TableCell sx={{ minWidth: 200 }}>
          <Stack spacing={0.25}>
            {product.pros.map((pro, i) => (
              <Typography key={`p-${i}`} variant="caption" sx={{ color: 'success.dark', lineHeight: 1.3 }}>
                + {pro}
              </Typography>
            ))}
            {product.cons.map((con, i) => (
              <Typography key={`c-${i}`} variant="caption" sx={{ color: 'error.dark', lineHeight: 1.3 }}>
                − {con}
              </Typography>
            ))}
            {product.pros.length === 0 && product.cons.length === 0 && (
              <Typography variant="caption" color="text.secondary">
                —
              </Typography>
            )}
          </Stack>
        </TableCell>

        <TableCell>
          <TextField
            fullWidth
            size="small"
            variant="standard"
            placeholder="Add note…"
            disabled={disabled}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            onBlur={commitNote}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                commitNote();
                (e.target as HTMLInputElement).blur();
              }
            }}
            slotProps={{ input: { sx: { fontSize: 12.5 } } }}
          />
        </TableCell>

        <TableCell sx={{ px: 0.5 }}>
          <Tooltip title={isEliminated ? 'Restore to candidates' : 'Dismiss option'}>
            <IconButton
              size="small"
              disabled={disabled}
              onClick={() => onUpdate({ status: isEliminated ? 'candidate' : 'eliminated' })}
            >
              {isEliminated ? <RestoreOutlinedIcon fontSize="small" /> : <BlockOutlinedIcon fontSize="small" />}
            </IconButton>
          </Tooltip>
        </TableCell>
      </TableRow>

      {hasOffersOrSummary && expanded && (
        <TableRow sx={{ bgcolor: isShortlisted ? '#f5f8fe' : '#faf9f5' }}>
          <TableCell colSpan={specCols.length + 6} sx={{ py: 1, pl: 6 }}>
            <Stack spacing={0.5}>
              {product.summary && (
                <Typography variant="caption" color="text.secondary">
                  {product.summary}
                </Typography>
              )}
              {listings.length > 0 && (
                <Stack spacing={0.25} sx={{ pt: 0.5 }}>
                  <Typography variant="caption" sx={{ fontWeight: 700 }}>
                    Purchase options:
                  </Typography>
                  {listings.slice(0, 6).map((l) => (
                    <Typography key={l.id} variant="caption">
                      <Link href={l.url} target="_blank" rel="noopener noreferrer">
                        {l.vendorName || l.rawTitle}
                      </Link>
                      {' · '}
                      {l.priceType === 'call_for_price' && l.listedPrice == null
                        ? 'Call for price'
                        : fmtMoney(l.landedPrice ?? l.listedPrice, l.currency)}
                      {l.vendorLocation ? ` · ${l.vendorLocation}` : ''}
                      {l.distanceMiles != null ? ` (${l.distanceMiles} mi)` : ''}
                    </Typography>
                  ))}
                </Stack>
              )}
            </Stack>
          </TableCell>
        </TableRow>
      )}
    </>
  );
}

// --------------------------------------------------------------------------- Chat Bubbles

function UserMessage({ text }: { text: string }) {
  return (
    <Box sx={{ display: 'flex', justifyContent: 'flex-end' }}>
      <Paper
        elevation={0}
        sx={{
          px: 2,
          py: 1.25,
          maxWidth: '84%',
          bgcolor: '#e8edf7',
          border: '1px solid #c9cfe0',
          borderRadius: 2.5,
        }}
      >
        <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>
          {text}
        </Typography>
      </Paper>
    </Box>
  );
}

function AssistantTurn({
  turn,
  sources,
  onShowSource,
}: {
  turn: Turn;
  sources: ProductHuntSnapshot['sources'];
  onShowSource: (id: number) => void;
}) {
  const [showQueries, setShowQueries] = useState(false);
  return (
    <Paper variant="outlined" sx={{ p: 2.5, borderRadius: 2.5, bgcolor: 'background.paper' }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1 }}>
        <Typography variant="subtitle2" color="primary.main" sx={{ fontWeight: 700 }}>
          {turn.role || 'Product Hunt'}
        </Typography>
        <Typography variant="caption" color="text.secondary">
          {turn.kind}
        </Typography>
        {turn.queries.length > 0 && (
          <Button size="small" sx={{ ml: 'auto', fontSize: 12 }} onClick={() => setShowQueries((v) => !v)}>
            {showQueries ? 'Hide searches' : `${turn.queries.length} searches`}
          </Button>
        )}
      </Stack>
      <Collapse in={showQueries}>
        <Box sx={{ mb: 1.5, p: 1.25, bgcolor: '#f6f4ef', borderRadius: 1.5 }}>
          <Stack direction="row" spacing={0.75} sx={{ flexWrap: 'wrap', gap: 0.75 }}>
            {turn.queries.map((q, i) => (
              <Chip key={i} size="small" variant="outlined" label={q} />
            ))}
          </Stack>
        </Box>
      </Collapse>
      <Markdown text={turn.markdown} sources={sources} onShowSource={onShowSource} />
    </Paper>
  );
}
