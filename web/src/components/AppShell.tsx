import AddIcon from '@mui/icons-material/Add';
import MenuIcon from '@mui/icons-material/Menu';
import ArticleOutlinedIcon from '@mui/icons-material/ArticleOutlined';
import ForumOutlinedIcon from '@mui/icons-material/ForumOutlined';
import PublicIcon from '@mui/icons-material/Public';
import ShoppingBagOutlinedIcon from '@mui/icons-material/ShoppingBagOutlined';
import { Box, Button, ButtonBase, CircularProgress, Drawer, IconButton, Link, Typography, useMediaQuery } from '@mui/material';
import { createContext, useContext, useEffect, useRef, useState } from 'react';
import { ACTIVE, type SessionSummary } from '../../shared/types.ts';
import { useSessionList } from '../api.ts';
import { navigate, timeAgo } from '../route.ts';
import NetworkStatus from './NetworkStatus.tsx';
import { STATUS_COLOR, STATUS_LABEL } from '../theme.ts';

const WIDTH = 288;

/** Opens the sidebar on narrow screens, where it is a drawer; null when it is always shown. */
const SidebarToggle = createContext<(() => void) | null>(null);

/** The session list on the left, and the page on the right. `active` is a session id or 'new'. */
export default function AppShell({ active, children }: { active: string; children: React.ReactNode }) {
  const wide = useMediaQuery('(min-width: 900px)');
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [active]);
  return (
    <SidebarToggle.Provider value={wide ? null : () => setOpen(true)}>
      <Box sx={{ height: '100vh', display: 'flex' }}>
        <NetworkStatus />
        {wide ? (
          <Sidebar active={active} />
        ) : (
          <Drawer open={open} onClose={() => setOpen(false)}>
            <Sidebar active={active} />
          </Drawer>
        )}
        <Box sx={{ flex: 1, minWidth: 0, height: '100%', overflow: 'auto' }}>{children}</Box>
      </Box>
    </SidebarToggle.Provider>
  );
}

/** A menu button for page headers, shown only when the sidebar is hidden. */
export function SidebarButton() {
  const toggle = useContext(SidebarToggle);
  if (!toggle) return null;
  return (
    <IconButton edge="start" onClick={toggle} title="Sessions">
      <MenuIcon />
    </IconButton>
  );
}

function Sidebar({ active }: { active: string }) {
  const { sessions, progress, error } = useSessionList();
  return (
    <Box
      component="nav"
      sx={{
        width: WIDTH,
        flexShrink: 0,
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        borderRight: 1,
        borderColor: 'divider',
        bgcolor: '#efece5',
      }}
    >
      <Box sx={{ px: 2, pt: 1.5, pb: 1.5 }}>
        <Link
          href="/"
          underline="none"
          color="text.primary"
          onClick={(e) => {
            e.preventDefault();
            navigate('/');
          }}
          sx={{ fontWeight: 700, fontSize: 18, display: 'block', mb: 1.5 }}
        >
          STORM
        </Link>
        <Button
          fullWidth
          variant={active === 'new' ? 'contained' : 'outlined'}
          startIcon={<AddIcon />}
          onClick={() => navigate('/')}
          sx={{ justifyContent: 'flex-start', bgcolor: active === 'new' ? undefined : 'background.paper' }}
        >
          New session
        </Button>
      </Box>
      <Typography variant="overline" color="text.secondary" sx={{ px: 2, lineHeight: 2 }}>
        Sessions
      </Typography>
      <Box sx={{ flex: 1, overflow: 'auto', px: 1, pb: 2 }}>
        {error && (
          <Typography variant="body2" color="error" sx={{ px: 1 }}>
            {error}
          </Typography>
        )}
        {sessions === null && !error && (
          <Typography variant="body2" color="text.secondary" sx={{ display: 'flex', alignItems: 'center', gap: 1, px: 1 }}>
            <CircularProgress size={16} /> Loading sessions…
          </Typography>
        )}
        {sessions?.map((s) => (
          <SessionItem key={s.id} session={s} selected={s.id === active} progress={progress[s.id]} />
        ))}
      </Box>
    </Box>
  );
}

function SessionItem({ session, selected, progress }: { session: SessionSummary; selected: boolean; progress?: string }) {
  const ref = useRef<HTMLButtonElement>(null);
  const busy = ACTIVE.includes(session.status);
  const Icon =
    session.mode === 'storm'
      ? ArticleOutlinedIcon
      : session.mode === 'product_hunt'
        ? ShoppingBagOutlinedIcon
        : ForumOutlinedIcon;
  const problem = ['error', 'auth_error', 'limited', 'interrupted'].includes(session.status);
  const modeDesc =
    session.mode === 'storm'
      ? 'Article'
      : session.mode === 'product_hunt'
        ? `Product Hunt · ${session.turnCount} turns`
        : `${session.turnCount} turns`;
  const line = busy ? progress || STATUS_LABEL[session.status] : `${modeDesc} · ${timeAgo(session.updated ?? session.created)}`;

  useEffect(() => {
    if (selected) ref.current?.scrollIntoView({ block: 'nearest' });
  }, [selected]);

  return (
    <ButtonBase
      ref={ref}
      onClick={() => navigate(`/s/${session.id}`)}
      aria-current={selected ? 'page' : undefined}
      sx={{
        width: '100%',
        display: 'flex',
        alignItems: 'flex-start',
        justifyContent: 'flex-start',
        gap: 1,
        textAlign: 'left',
        px: 1.25,
        py: 1,
        mb: 0.25,
        borderRadius: 1.5,
        borderLeft: 3,
        borderColor: selected ? 'primary.main' : 'transparent',
        bgcolor: selected ? 'background.paper' : 'transparent',
        boxShadow: selected ? '0 1px 2px rgba(0,0,0,0.08)' : 'none',
        '&:hover': { bgcolor: selected ? 'background.paper' : 'rgba(0,0,0,0.04)' },
      }}
    >
      <Icon sx={{ fontSize: 18, mt: '2px', color: selected ? 'primary.main' : 'text.secondary' }} />
      <Box sx={{ minWidth: 0, flex: 1 }}>
        <Typography
          sx={{
            fontSize: 13,
            fontWeight: selected ? 600 : 500,
            color: selected ? 'primary.dark' : 'text.primary',
            display: '-webkit-box',
            WebkitLineClamp: 2,
            WebkitBoxOrient: 'vertical',
            overflow: 'hidden',
            lineHeight: 1.35,
          }}
          title={session.topic}
        >
          {session.topic}
        </Typography>
        <Typography
          variant="caption"
          noWrap
          sx={{ display: 'flex', alignItems: 'center', gap: 0.5, color: busy ? 'primary.main' : 'text.secondary' }}
        >
          {busy && <CircularProgress size={9} />}
          {session.published && !busy && <PublicIcon titleAccess="Published" sx={{ fontSize: 12 }} />}
          {problem && !busy && (
            <Box
              component="span"
              sx={{ color: `${STATUS_COLOR[session.status]}.main`, fontWeight: 600 }}
              title={session.error ?? undefined}
            >
              {STATUS_LABEL[session.status]} ·
            </Box>
          )}
          <Box component="span" sx={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {line}
          </Box>
        </Typography>
      </Box>
    </ButtonBase>
  );
}
