import { Chip, CircularProgress } from '@mui/material';
import { ACTIVE, type Status } from '../../shared/types.ts';
import { STATUS_COLOR, STATUS_LABEL } from '../theme.ts';

export default function StatusChip({ status }: { status: Status }) {
  const busy = ACTIVE.includes(status);
  return (
    <Chip
      size="small"
      color={STATUS_COLOR[status]}
      variant={busy ? 'filled' : 'outlined'}
      icon={busy ? <CircularProgress size={11} color="inherit" sx={{ ml: '6px !important' }} /> : undefined}
      label={STATUS_LABEL[status]}
    />
  );
}

export function ModeChip({ mode }: { mode: 'costorm' | 'storm' }) {
  return <Chip size="small" variant="outlined" label={mode === 'storm' ? 'Article' : 'Round table'} />;
}
