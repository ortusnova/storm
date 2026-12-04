import DeleteOutlinedIcon from '@mui/icons-material/DeleteOutlined';
import {
  Alert,
  AppBar,
  Box,
  Button,
  CircularProgress,
  IconButton,
  Stack,
  Toolbar,
  Tooltip,
  Typography,
} from '@mui/material';
import { useState } from 'react';
import { totalTokens } from '../../shared/reducer.ts';
import type { Snapshot, Usage } from '../../shared/types.ts';
import { api, useAction, useSession } from '../api.ts';
import { navigate } from '../route.ts';
import ArticleSession from './ArticleSession.tsx';
import ProductHuntSession from './ProductHuntSession.tsx';
import RoundTable from './RoundTable.tsx';
import { SidebarButton } from './AppShell.tsx';
import StatusChip, { ModeChip } from './StatusChip.tsx';

export default function SessionPage({ id }: { id: string }) {
  const { state, error, connected } = useSession(id);

  if (error) {
    return (
      <Box sx={{ p: 4 }}>
        <Alert severity="error" action={<Button onClick={() => navigate('/')}>New session</Button>}>
          {error}
        </Alert>
      </Box>
    );
  }
  if (!state) {
    return (
      <Box sx={{ p: 4, display: 'flex', alignItems: 'center', gap: 1.5, color: 'text.secondary' }}>
        <CircularProgress size={24} />
        <Typography>Loading session…</Typography>
      </Box>
    );
  }
  const snap = state.snapshot;

  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      <AppBar position="static" color="inherit" elevation={0} sx={{ borderBottom: 1, borderColor: 'divider' }}>
        <Toolbar variant="dense" sx={{ gap: 1.5 }}>
          <SidebarButton />
          <Typography variant="h6" noWrap sx={{ fontWeight: 600, fontSize: 17, minWidth: 0 }} title={snap.topic}>
            {snap.topic}
          </Typography>
          <ModeChip mode={snap.mode} />
          <StatusChip status={snap.status} />
          <Typography variant="body2" color="text.secondary" noWrap sx={{ flex: 1, minWidth: 0 }}>
            {snap.job && state.progress ? state.progress.text : ''}
          </Typography>
          {!connected && (
            <Typography variant="caption" color="warning.main">
              reconnecting…
            </Typography>
          )}
          <UsageLabel usage={snap.usage} />
          <DeleteButton snapshot={snap} />
        </Toolbar>
      </AppBar>
      <Problem snapshot={snap} />
      <Box sx={{ flex: 1, minHeight: 0 }}>
        {snap.mode === 'costorm' ? (
          <RoundTable snapshot={snap} progress={state.progress} />
        ) : snap.mode === 'product_hunt' ? (
          <ProductHuntSession snapshot={snap} progress={state.progress} />
        ) : (
          <ArticleSession snapshot={snap} progress={state.progress} />
        )}
      </Box>
    </Box>
  );
}

function DeleteButton({ snapshot }: { snapshot: Snapshot }) {
  const { pending, run } = useAction();
  const remove = async () => {
    if (!window.confirm(`Delete “${snapshot.topic.slice(0, 80)}” and everything it found?`)) return;
    try {
      await run('delete', () => api.remove(snapshot.id));
      navigate('/');
    } catch (e) {
      window.alert((e as Error).message);
    }
  };
  return (
    <IconButton
      size="small"
      onClick={remove}
      disabled={snapshot.job !== null || snapshot.published || pending !== null}
      title={
        snapshot.job
          ? 'Stop the running job to delete'
          : snapshot.published
            ? 'Unpublish the page before deleting the session'
            : 'Delete session'
      }
    >
      {pending ? <CircularProgress size={18} /> : <DeleteOutlinedIcon fontSize="small" />}
    </IconButton>
  );
}

function UsageLabel({ usage }: { usage: Usage }) {
  const total = totalTokens(usage);
  if (!total) return null;
  const detail = Object.entries(usage)
    .map(([model, u]) => `${model}: ${u.prompt_tokens.toLocaleString()} in / ${u.completion_tokens.toLocaleString()} out`)
    .join('\n');
  return (
    <Tooltip title={<span style={{ whiteSpace: 'pre-line' }}>{detail}</span>}>
      <Typography variant="body2" color="text.secondary" sx={{ whiteSpace: 'nowrap' }}>
        {total >= 1000 ? `${(total / 1000).toFixed(total >= 100_000 ? 0 : 1)}k` : total} tokens
      </Typography>
    </Tooltip>
  );
}

/** What went wrong last, and how to continue. */
function Problem({ snapshot }: { snapshot: Snapshot }) {
  const { pending, run } = useAction();
  const busy = pending !== null;
  const [error, setError] = useState<string | null>(null);
  const warning = snapshot.warning ? (
    <Alert severity="warning">
      Search trouble: {snapshot.warning} Answers may say they could not find information.
    </Alert>
  ) : null;
  if (snapshot.job) return warning ? <Stack sx={{ px: 2, pt: 1 }}>{warning}</Stack> : null;

  const resume = async () => {
    setError(null);
    try {
      await run('resume', () => api.resume(snapshot.id));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const warmedUp = snapshot.mode === 'storm' || snapshot.turnCount > 0;
  const canResume = snapshot.mode === 'storm' ? snapshot.phase !== 'done' : !warmedUp;
  const resumeLabel = snapshot.mode === 'storm' ? 'Resume the run' : 'Run the warm start again';
  const action = canResume ? (
    <Button
      color="inherit"
      size="small"
      onClick={resume}
      disabled={busy}
      startIcon={busy ? <CircularProgress size={14} color="inherit" /> : undefined}
    >
      {resumeLabel}
    </Button>
  ) : undefined;

  let message: string | null = null;
  let severity: 'error' | 'warning' = 'warning';
  if (snapshot.status === 'interrupted') {
    message =
      snapshot.mode === 'storm'
        ? 'The run stopped before the article was finished. Finished stages are kept.'
        : 'The warm start did not finish.';
  } else if (snapshot.status === 'limited') {
    message = `${snapshot.error ?? 'Claude plan limit reached.'} Everything so far is saved; continue once the limit resets.`;
  } else if (snapshot.status === 'auth_error') {
    message = snapshot.error ?? 'Claude sign-in problem.';
    severity = 'error';
  } else if (snapshot.status === 'error') {
    message = `The last step failed: ${snapshot.error ?? 'unknown error'}`;
    severity = 'error';
  }
  if (!message && !error && !warning) return null;
  return (
    <Stack sx={{ px: 2, pt: 1 }} spacing={1}>
      {warning}
      {message && (
        <Alert severity={severity} action={action}>
          {message}
        </Alert>
      )}
      {error && <Alert severity="error">{error}</Alert>}
    </Stack>
  );
}
