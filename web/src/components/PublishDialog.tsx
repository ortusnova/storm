import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import IosShareIcon from '@mui/icons-material/IosShare';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  IconButton,
  Link,
  Stack,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import { useEffect, useState } from 'react';
import type { Publication, PublishingStatus, Snapshot, Visual } from '../../shared/types.ts';
import { api, useAction } from '../api.ts';

/**
 * The page's default title. A short topic is one; a topic written as a paragraph is a prompt, so the model's own title
 * is used, or failing that the opening gist cut at a clause. Mirrors the server (`suggest_title`).
 */
function suggestTitle(topic: string, visual?: Visual | null): string {
  const short = topic.split(/\s+/).filter(Boolean).join(' ').replace(/[?.! ]+$/, '');
  if (short && short.length <= 80) return short;
  if (visual?.title) return visual.title;
  let first = (visual?.sections[0]?.gist ?? '').split(/\s+/).filter(Boolean).join(' ').split(/(?<=[.!?])\s/)[0].replace(/\.$/, '');
  if (first.length > 90) {
    const clause = Math.max(...[',', ';', ':'].map((sep) => first.lastIndexOf(sep, 89)));
    first = clause >= 30 ? first.slice(0, clause) : `${first.slice(0, 87).replace(/\s+\S*$/, '')}…`;
  }
  return first || 'Research report';
}

/** Share, or Published once it is; opens the dialog (with visual HTML preview and optional Cloudflare publish). */
export default function ShareButton({
  snapshot,
  publication,
  visual,
  previewKey,
  progress,
}: {
  snapshot: Snapshot;
  publication: Publication | null;
  visual?: Visual | null;
  previewKey?: string | number | null;
  progress: string | undefined;
}) {
  const [open, setOpen] = useState(false);
  const color = publication ? (publication.outdated ? 'warning' : 'success') : 'primary';
  return (
    <>
      <Button size="small" color={color} startIcon={<IosShareIcon />} onClick={() => setOpen(true)}>
        {publication ? (publication.outdated ? 'Update page' : 'Published') : 'Share'}
      </Button>
      {open && (
        <PublishDialog
          snapshot={snapshot}
          publication={publication}
          visual={visual}
          previewKey={previewKey ?? visual?.id ?? snapshot.updated}
          progress={progress}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function PublishDialog({
  snapshot,
  publication,
  visual,
  previewKey,
  progress,
  onClose,
}: {
  snapshot: Snapshot;
  publication: Publication | null;
  visual?: Visual | null;
  previewKey?: string | number | null;
  progress: string | undefined;
  onClose: () => void;
}) {
  const [status, setStatus] = useState<PublishingStatus | null>(null);
  const [title, setTitle] = useState(() => publication?.title ?? suggestTitle(snapshot.topic, visual));
  const [showQuestion, setShowQuestion] = useState(publication?.showQuestion ?? false);
  const [preview, setPreview] = useState<string | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const { pending, run } = useAction();
  const working = snapshot.job !== null || pending !== null;
  const publishing = snapshot.job?.op === 'publish' || snapshot.job?.op === 'unpublish';

  useEffect(() => {
    api.publishing().then(setStatus).catch((e: Error) => setError(e.message));
  }, []);

  // The preview is the page itself, rendered by the server even before Cloudflare is configured.
  useEffect(() => {
    setPreviewError(null);
    const timer = window.setTimeout(() => {
      api
        .previewPage(snapshot.id, title, showQuestion)
        .then(setPreview)
        .catch((e: Error) => setPreviewError(e.message));
    }, 300);
    return () => window.clearTimeout(timer);
  }, [snapshot.id, title, showQuestion, previewKey]);

  const act = async (key: string, call: () => Promise<unknown>) => {
    setError(null);
    try {
      await run(key, call);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const copy = async () => {
    if (!publication) return;
    await navigator.clipboard.writeText(publication.url);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  };
  const failed = snapshot.status === 'error' && snapshot.error && !working ? snapshot.error : null;

  return (
    <Dialog open onClose={onClose} maxWidth="md" fullWidth scroll="paper">
      <DialogTitle>{publication ? 'Published page' : 'Share as a web page'}</DialogTitle>
      <DialogContent dividers>
        {status === null && !error && <CircularProgress size={22} />}
        <Stack spacing={2}>
          {status && !status.configured && <SetupHelp setup={status.setup} />}
          {publishing && (
            <Alert severity="info" icon={<CircularProgress size={18} />}>
              {progress || (snapshot.job?.op === 'unpublish' ? 'Taking the page down' : 'Publishing')}…
            </Alert>
          )}
          {(error || failed) && <Alert severity="error">{error ?? failed}</Alert>}
          {publication && status?.configured && (
            <Box>
              <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center' }}>
                <Link href={publication.url} target="_blank" rel="noopener noreferrer" sx={{ fontWeight: 600, overflowWrap: 'anywhere' }}>
                  {publication.url}
                </Link>
                <Tooltip title={copied ? 'Copied' : 'Copy the link'}>
                  <IconButton size="small" onClick={() => void copy()}>
                    <ContentCopyIcon fontSize="small" />
                  </IconButton>
                </Tooltip>
                <Tooltip title="Open the page">
                  <IconButton size="small" href={publication.url} target="_blank" rel="noopener noreferrer">
                    <OpenInNewIcon fontSize="small" />
                  </IconButton>
                </Tooltip>
              </Stack>
              <Typography variant="caption" color="text.secondary">
                Anyone with the link can read it. It is not listed and search engines are told to skip it.
              </Typography>
            </Box>
          )}
          {publication?.outdated && (
            <Alert severity="warning">The report was updated after this page was published. Update it to publish the latest version.</Alert>
          )}

          <TextField
            label="Title of the page"
            size="small"
            fullWidth
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            slotProps={{ htmlInput: { maxLength: 200 } }}
          />
          <Box>
            <FormControlLabel
              control={<Checkbox checked={showQuestion} onChange={(e) => setShowQuestion(e.target.checked)} />}
              label="Show the question this answers"
            />
            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', ml: 4, mt: -0.5 }}>
              {showQuestion ? 'Readers can open it under the title: ' : 'Hidden unless you tick this. It would read: '}“
              {snapshot.topic.length > 160 ? `${snapshot.topic.slice(0, 160)}…` : snapshot.topic}”
            </Typography>
          </Box>

          {status?.configured && (
            <Alert severity="info" icon={false}>
              <Typography variant="body2" sx={{ fontWeight: 600, mb: 0.5 }}>
                What goes on the internet
              </Typography>
              <Box component="ul" sx={{ m: 0, pl: 2.5, fontSize: 13 }}>
                <li>
                  {snapshot.mode === 'product_hunt'
                    ? 'The title, synthesis, spec comparison matrix, listings, vendors, and cited source links.'
                    : 'The title, the visuals and the original text of every section.'}
                </li>
                <li>The title and link of each source the report cites.</li>
              </Box>
              <Typography variant="body2" sx={{ fontWeight: 600, mt: 1, mb: 0.5 }}>
                What never does
              </Typography>
              <Box component="ul" sx={{ m: 0, pl: 2.5, fontSize: 13 }}>
                <li>Your prompts, the searches that were run, the model calls, and anything else about this session.</li>
              </Box>
            </Alert>
          )}

          <Box>
            <Typography variant="overline" color="text.secondary">
              Preview of the page
            </Typography>
            <Box sx={{ position: 'relative', border: 1, borderColor: 'divider', borderRadius: 1, overflow: 'hidden', height: 400, bgcolor: 'background.paper' }}>
              {preview !== null && (
                <Box
                  component="iframe"
                  title="Preview of the page"
                  sandbox="allow-scripts"
                  srcDoc={preview}
                  sx={{ width: '100%', height: '100%', border: 0 }}
                />
              )}
              {preview === null && !previewError && (
                <Box sx={{ p: 2 }}>
                  <CircularProgress size={20} />
                </Box>
              )}
              {previewError && (
                <Alert severity="error" sx={{ m: 1 }}>
                  {previewError}
                </Alert>
              )}
            </Box>
          </Box>
        </Stack>
      </DialogContent>
      <DialogActions sx={{ px: 3, py: 1.5 }}>
        {publication && status?.configured && (
          <Button
            color="error"
            disabled={working}
            onClick={() => {
              if (window.confirm('Take this page down? Its link stops working, and earlier copies are deleted from Cloudflare.')) {
                void act('unpublish', () => api.unpublish(snapshot.id));
              }
            }}
          >
            Unpublish
          </Button>
        )}
        <Box sx={{ flex: 1 }} />
        <Button onClick={onClose}>Close</Button>
        {status?.configured && (
          <Button
            variant="contained"
            disabled={working || !title.trim()}
            startIcon={pending === 'publish' || snapshot.job?.op === 'publish' ? <CircularProgress size={16} color="inherit" /> : undefined}
            onClick={() => void act('publish', () => api.publish(snapshot.id, title, showQuestion))}
          >
            {publication ? 'Update the page' : 'Publish'}
          </Button>
        )}
      </DialogActions>
    </Dialog>
  );
}

function SetupHelp({ setup }: { setup: string }) {
  return (
    <Stack spacing={1.5}>
      <Alert severity="warning">{setup}</Alert>
      <Typography variant="body2">To set it up once:</Typography>
      <Box component="ol" sx={{ m: 0, pl: 2.5, fontSize: 13.5, '& li': { mb: 0.75 } }}>
        <li>
          In Cloudflare, open <b>Manage account → Account API tokens → Create Token → Custom token</b>, and give it the single
          permission <b>Account → Cloudflare Pages → Edit</b>, for your account. Nothing else is needed.
        </li>
        <li>
          Copy your <b>Account ID</b> from the dashboard (the right-hand column of an account's home page).
        </li>
        <li>
          Put both in <code>secrets.toml</code> next to <code>./storm</code> (or in the environment):
          <Box component="pre" sx={{ m: 0, mt: 0.5, p: 1.25, bgcolor: 'action.hover', borderRadius: 1, fontSize: 12.5, overflow: 'auto' }}>
            {'CLOUDFLARE_ACCOUNT_ID = "…"\nCLOUDFLARE_API_TOKEN = "…"'}
          </Box>
        </li>
        <li>
          Restart <code>./storm serve</code>. The first time you publish, a Pages project named <code>storm-shares</code> is created for you
          (set <code>STORM_PAGES_PROJECT</code> to name it differently).
        </li>
      </Box>
    </Stack>
  );
}
