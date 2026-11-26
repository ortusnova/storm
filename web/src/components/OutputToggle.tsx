import AutoAwesomeOutlinedIcon from '@mui/icons-material/AutoAwesomeOutlined';
import RefreshIcon from '@mui/icons-material/Refresh';
import { Alert, Button, CircularProgress, IconButton, Stack, ToggleButton, ToggleButtonGroup, Tooltip } from '@mui/material';
import { useEffect, useRef, useState } from 'react';
import type { Job } from '../../shared/types.ts';

export type OutputView = 'visual' | 'text';

/** Which version of a document is shown. A visual version that arrives while you watch is shown when that is the style you chose. */
export function useOutputView(visualId: number | undefined, preferVisual: boolean) {
  const [view, setView] = useState<OutputView>(visualId !== undefined && preferVisual ? 'visual' : 'text');
  const seen = useRef(visualId);
  useEffect(() => {
    if (visualId !== undefined && visualId !== seen.current && preferVisual) setView('visual');
    seen.current = visualId;
  }, [visualId, preferVisual]);
  return [view, setView] as const;
}

/** Visual | Text once there is a visual version; a button to make one before that. */
export default function OutputToggle({
  view,
  onChange,
  hasVisual,
  disabled,
  making,
  onMake,
}: {
  view: OutputView;
  onChange: (view: OutputView) => void;
  hasVisual: boolean;
  disabled: boolean;
  making: boolean;
  onMake: () => void;
}) {
  const spinner = making ? <CircularProgress size={14} color="inherit" /> : undefined;
  if (!hasVisual) {
    return (
      <Button size="small" startIcon={spinner ?? <AutoAwesomeOutlinedIcon />} onClick={onMake} disabled={disabled}>
        Make visual version
      </Button>
    );
  }
  return (
    <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center' }}>
      <ToggleButtonGroup size="small" exclusive value={view} onChange={(_, next: OutputView | null) => next && onChange(next)}>
        <ToggleButton value="visual" sx={{ py: 0.25 }}>
          Visual
        </ToggleButton>
        <ToggleButton value="text" sx={{ py: 0.25 }}>
          Text
        </ToggleButton>
      </ToggleButtonGroup>
      <Tooltip title="Draw the visual version again">
        <span>
          <IconButton size="small" onClick={onMake} disabled={disabled}>
            {making ? <CircularProgress size={16} /> : <RefreshIcon fontSize="small" />}
          </IconButton>
        </span>
      </Tooltip>
    </Stack>
  );
}

const DOING: Record<string, string> = {
  visual: 'Drawing the visual version',
  publish: 'Publishing',
  unpublish: 'Taking the page down',
};

/** Shown while the visual version is being made, or while a page is being published or taken down. */
export function DrawingNotice({ job, progress }: { job: Job | null; progress: string | undefined }) {
  const drawing = job !== null && (job.op === 'visual' || job.phase === 'visual');
  if (!job || (!drawing && !DOING[job.op])) return null;
  return (
    <Alert severity="info" icon={<CircularProgress size={18} />} sx={{ borderRadius: 0 }}>
      {progress || DOING[drawing ? 'visual' : job.op]}…{drawing ? ' The text is ready to read meanwhile.' : ''}
    </Alert>
  );
}
