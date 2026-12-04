import { Chip, CircularProgress } from '@mui/material';
import { ACTIVE, type Mode, type Status } from '../../shared/types.ts';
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

const MODE_LABELS: Record<Mode, string> = {
  costorm: 'Round table',
  storm: 'Article',
  product_hunt: 'Product Hunt',
};

export function ModeChip({ mode }: { mode: Mode }) {
  return <Chip size="small" variant="outlined" label={MODE_LABELS[mode] ?? mode} />;
}
