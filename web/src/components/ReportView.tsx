import DownloadIcon from '@mui/icons-material/Download';
import RefreshIcon from '@mui/icons-material/Refresh';
import { Alert, Box, Button, CircularProgress, MenuItem, Select, Stack, Typography } from '@mui/material';
import { useEffect, useState } from 'react';
import type { CoStormSnapshot, Progress } from '../../shared/types.ts';
import { api, reportUrl, useAction } from '../api.ts';
import { timeAgo } from '../route.ts';
import Markdown from './Markdown.tsx';
import OutputToggle, { DrawingNotice, useOutputView } from './OutputToggle.tsx';
import ShareButton from './PublishDialog.tsx';
import VisualView from './visual/VisualView.tsx';

export default function ReportView({
  snapshot,
  progress,
  onShowSource,
}: {
  snapshot: CoStormSnapshot;
  progress: Progress | null;
  onShowSource: (id: number) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState<number | 'latest'>('latest');
  const [old, setOld] = useState<string | null>(null);
  const { pending, run } = useAction();
  const report = snapshot.report;
  const writing = snapshot.job?.op === 'report';
  const busy = snapshot.job !== null || pending !== null;
  const warmedUp = snapshot.turnCount > 0;
  const visual = report?.visual ?? null;
  const [view, setView] = useOutputView(visual?.id, snapshot.outputStyle === 'visual');
  const showVisual = version === 'latest' && view === 'visual' && visual !== null;

  useEffect(() => {
    setVersion('latest');
  }, [report?.atTurn, report?.created]);

  useEffect(() => {
    setOld(null);
    if (version === 'latest') return;
    api
      .oldReport(snapshot.id, version)
      .then((r) => setOld(r.markdown))
      .catch((e: Error) => setError(e.message));
  }, [snapshot.id, version]);

  const write = async () => {
    setError(null);
    try {
      await run('report', () => api.report(snapshot.id));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const makeVisual = async () => {
    setError(null);
    try {
      await run('visual', () => api.visual(snapshot.id));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const history = report?.history ?? [];
  const newTurns = report?.atTurn != null ? snapshot.turnCount - report.atTurn : 0;

  return (
    <Box>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1.5, flexWrap: 'wrap', rowGap: 1 }}>
        <Button
          size="small"
          variant={report ? 'outlined' : 'contained'}
          startIcon={writing || pending ? <CircularProgress size={14} /> : <RefreshIcon />}
          onClick={write}
          disabled={busy || !warmedUp}
        >
          {report ? `Rewrite at turn ${snapshot.turnCount}` : 'Write report'}
        </Button>
        {report && version === 'latest' && (
          <OutputToggle
            view={view}
            onChange={setView}
            hasVisual={visual !== null}
            disabled={busy}
            making={pending === 'visual' || snapshot.job?.op === 'visual'}
            onMake={() => void makeVisual()}
          />
        )}
        {report && version === 'latest' && visual !== null && (
          <ShareButton snapshot={snapshot} publication={report.publication} visual={visual} progress={progress?.text} />
        )}
        {report && (
          <Button size="small" startIcon={<DownloadIcon />} href={reportUrl(snapshot.id)}>
            .md
          </Button>
        )}
        {history.length > 1 && (
          <Select
            size="small"
            value={version}
            onChange={(e) => setVersion(e.target.value as number | 'latest')}
            sx={{ height: 30, fontSize: 13 }}
          >
            <MenuItem value="latest">Latest</MenuItem>
            {history
              .slice(0, -1)
              .reverse()
              .map((h) => (
                <MenuItem key={h.atTurn} value={h.atTurn}>
                  At turn {h.atTurn}
                </MenuItem>
              ))}
          </Select>
        )}
      </Stack>
      <DrawingNotice job={snapshot.job} progress={progress?.text} />
      {writing && (
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          {progress?.text ?? 'Writing'}… The mind map is reorganised first, then each section is written from it.
        </Typography>
      )}
      {error && (
        <Alert severity="error" onClose={() => setError(null)} sx={{ mb: 1 }}>
          {error}
        </Alert>
      )}
      {!report && !writing && (
        <Typography color="text.secondary">
          A cited report written from the mind map, section by section. Write one whenever you like; later versions
          include everything discussed since.
        </Typography>
      )}
      {report && (
        <>
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
            {version === 'latest'
              ? `Written at turn ${report.atTurn ?? '?'} ${report.created ? `· ${timeAgo(report.created)}` : ''}${
                  newTurns > 0 ? ` · ${newTurns} turns since` : ''
                }`
              : `Earlier version, written at turn ${version}`}
          </Typography>
          {version !== 'latest' && old === null && !error ? (
            <Typography color="text.secondary" sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
              <CircularProgress size={16} /> Loading that version…
            </Typography>
          ) : showVisual ? (
            <VisualView visual={visual} sources={snapshot.sources} onShowSource={onShowSource} />
          ) : (
            <Markdown text={version === 'latest' ? report.markdown : (old ?? '')} sources={snapshot.sources} onShowSource={onShowSource} />
          )}
        </>
      )}
    </Box>
  );
}
