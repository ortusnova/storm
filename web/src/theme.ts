import { createTheme } from '@mui/material/styles';
import type { Status } from '../shared/types.ts';

export const GUEST_COLOR = '#2e7d32';
export const MODERATOR_COLOR = '#6a4c93';
const EXPERT_COLORS = ['#1f6fb2', '#c0612b', '#2c8f8f', '#b23a6b', '#7a6a1f', '#4a5bb4'];

/** A stable colour per expert role, so one expert keeps its colour all session. */
export function speakerColor(speaker: string, role: string): string {
  if (speaker === 'guest') return GUEST_COLOR;
  if (speaker === 'moderator') return MODERATOR_COLOR;
  let hash = 0;
  for (const ch of role) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return EXPERT_COLORS[hash % EXPERT_COLORS.length];
}

export const STATUS_LABEL: Record<Status, string> = {
  idle: 'ready',
  queued: 'queued',
  running: 'running',
  stopping: 'stopping…',
  done: 'done',
  interrupted: 'interrupted',
  limited: 'plan limit reached',
  auth_error: 'sign-in problem',
  error: 'error',
};

export const STATUS_COLOR: Record<Status, 'default' | 'primary' | 'success' | 'warning' | 'error' | 'info'> = {
  idle: 'success',
  queued: 'info',
  running: 'primary',
  stopping: 'warning',
  done: 'success',
  interrupted: 'warning',
  limited: 'warning',
  auth_error: 'error',
  error: 'error',
};

export const theme = createTheme({
  palette: {
    primary: { main: '#3f5fa8' },
    background: { default: '#f6f4ef' },
  },
  shape: { borderRadius: 8 },
  typography: {
    fontFamily: '"Inter", "Helvetica Neue", Arial, sans-serif',
    fontSize: 13,
  },
  components: {
    MuiButton: { defaultProps: { disableElevation: true }, styleOverrides: { root: { textTransform: 'none' } } },
    MuiToggleButton: { styleOverrides: { root: { textTransform: 'none' } } },
    MuiTab: { styleOverrides: { root: { textTransform: 'none', minWidth: 0, minHeight: 40, padding: '6px 12px' } } },
    MuiTabs: { styleOverrides: { root: { minHeight: 40 } } },
  },
});
