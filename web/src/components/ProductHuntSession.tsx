import DownloadOutlinedIcon from '@mui/icons-material/DownloadOutlined';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import PreviewOutlinedIcon from '@mui/icons-material/PreviewOutlined';
import SendIcon from '@mui/icons-material/Send';
import StopIcon from '@mui/icons-material/Stop';
import TableViewOutlinedIcon from '@mui/icons-material/TableViewOutlined';
import ChatOutlinedIcon from '@mui/icons-material/ChatOutlined';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Collapse,
  Dialog,
  DialogContent,
  DialogTitle,
  Link,
  Paper,
  Stack,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from '@mui/material';
import { useEffect, useRef, useState } from 'react';
import { ACTIVE, type ProductHuntSnapshot, type Progress, type Turn } from '../../shared/types.ts';
import { api, htmlExportUrl, odsExportUrl, reportUrl, useAction } from '../api.ts';
import Markdown from './Markdown.tsx';
import ShareButton from './PublishDialog.tsx';

export default function ProductHuntSession({
  snapshot,
  progress,
}: {
  snapshot: ProductHuntSnapshot;
  progress: Progress | null;
}) {
  const [view, setView] = useState<'chat' | 'preview'>('chat');
  const [input, setInput] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [sourceModal, setSourceModal] = useState<number | null>(null);
  const [previewHtml, setPreviewHtml] = useState<string | null>(null);
  const [previewErr, setPreviewErr] = useState<string | null>(null);
  const { pending, run } = useAction();
  const endRef = useRef<HTMLDivElement>(null);

  const busy = snapshot.job !== null || ACTIVE.includes(snapshot.status) || pending !== null;
  const hasResults = snapshot.report !== null || snapshot.products.length > 0 || snapshot.listings.length > 0;
  const needsResume = !busy && snapshot.turns.length === 0;

  useEffect(() => {
    if (view === 'chat') {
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

  const send = async () => {
    const text = input.trim();
    if (!text || busy) return;
    setError(null);
    setInput('');
    try {
      await run('message', () => api.message(snapshot.id, text));
    } catch (e) {
      setError((e as Error).message);
      setInput(text);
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
          <ToggleButton value="chat">
            <ChatOutlinedIcon sx={{ fontSize: 16, mr: 0.75 }} />
            Conversation
          </ToggleButton>
          <ToggleButton value="preview" disabled={!hasResults}>
            <PreviewOutlinedIcon sx={{ fontSize: 16, mr: 0.75 }} />
            Visual Preview
          </ToggleButton>
        </ToggleButtonGroup>

        <Stack direction="row" spacing={0.75} sx={{ flexWrap: 'wrap', alignItems: 'center' }}>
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
          <Chip size="small" label={`${snapshot.products.length} products`} />
          <Chip size="small" label={`${snapshot.listings.length} listings`} />
          <Chip size="small" label={`${snapshot.vendors.length} vendors`} />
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
                previewKey={`${snapshot.report.created ?? ''}-${snapshot.listings.length}`}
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
      ) : (
        <Box sx={{ flex: 1, minHeight: 0, overflow: 'auto', px: { xs: 2, md: 4 }, py: 3 }}>
          <Box sx={{ maxWidth: 920, mx: 'auto', display: 'flex', flexDirection: 'column', gap: 2.5 }}>
            {/* Initial user prompt bubble */}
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
                  {progress?.text || 'Researching products, specs, dealers, and pricing…'}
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
      )}

      {/* Multi-turn Composer */}
      <Box
        sx={{
          borderTop: 1,
          borderColor: 'divider',
          bgcolor: 'background.paper',
          px: { xs: 2, md: 4 },
          py: 1.5,
        }}
      >
        <Stack direction="row" spacing={1.25} sx={{ maxWidth: 920, mx: 'auto', alignItems: 'flex-end' }}>
          <TextField
            fullWidth
            multiline
            maxRows={4}
            size="small"
            disabled={busy || snapshot.turns.length === 0}
            placeholder={
              snapshot.turns.length === 0
                ? 'Wait for the initial product hunt to finish…'
                : 'Ask a follow-up (e.g. "filter under $8,500", "compare Aluma vs ATC specs", "also check Newegg and eBay")…'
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

function UserMessage({ text }: { text: string }) {
  return (
    <Box sx={{ display: 'flex', justifyContent: 'flex-end' }}>
      <Paper
        elevation={0}
        sx={{
          px: 2,
          py: 1.25,
          maxWidth: '80%',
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
