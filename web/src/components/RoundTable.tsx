import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import SendIcon from '@mui/icons-material/Send';
import SkipNextIcon from '@mui/icons-material/SkipNext';
import StopIcon from '@mui/icons-material/Stop';
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Alert,
  Avatar,
  Box,
  Button,
  ButtonGroup,
  Chip,
  CircularProgress,
  Collapse,
  MenuItem,
  Paper,
  Select,
  Stack,
  Tab,
  Tabs,
  TextField,
  Tooltip,
  Typography,
  useMediaQuery,
} from '@mui/material';
import { useEffect, useMemo, useRef, useState } from 'react';
import { nodesCiting } from '../../shared/reducer.ts';
import type { CoStormSnapshot, Progress, Turn } from '../../shared/types.ts';
import { api, ApiError, useAction } from '../api.ts';
import { speakerColor } from '../theme.ts';
import Markdown from './Markdown.tsx';
import MindMap from './MindMap.tsx';
import ReportView from './ReportView.tsx';
import { SourceList } from './Sources.tsx';

type PanelTab = 'mindmap' | 'sources' | 'report' | 'panel';

export default function RoundTable({ snapshot, progress }: { snapshot: CoStormSnapshot; progress: Progress | null }) {
  const [tab, setTab] = useState<PanelTab>('mindmap');
  /** Sources picked in the mind map; turns citing them are highlighted. */
  const [focusSources, setFocusSources] = useState<number[]>([]);
  /** The turn picked in the timeline; mind-map nodes it fed are highlighted. */
  const [focusTurn, setFocusTurn] = useState<number | null>(null);
  /** A mind-map node to reveal, by path. */
  const [reveal, setReveal] = useState<{ source: number; nonce: number } | null>(null);
  const narrow = useMediaQuery('(max-width: 1000px)');

  const turnHighlights = useMemo(() => {
    const wanted = new Set(focusSources);
    return new Set(snapshot.turns.filter((t) => t.citations.some((c) => wanted.has(c))).map((t) => t.index));
  }, [snapshot.turns, focusSources]);

  const nodeHighlights = useMemo(() => {
    const turn = focusTurn === null ? null : snapshot.turns[focusTurn];
    return turn ? nodesCiting(snapshot.mindMap, turn.citations) : new Set<string>();
  }, [snapshot.mindMap, snapshot.turns, focusTurn]);

  const citationCounts = useMemo(() => {
    const counts = new Map<number, number>();
    for (const t of snapshot.turns) for (const c of t.citations) counts.set(c, (counts.get(c) ?? 0) + 1);
    return counts;
  }, [snapshot.turns]);

  const showSource = (id: number) => {
    setTab('mindmap');
    setFocusTurn(null);
    setReveal({ source: id, nonce: Date.now() });
  };

  const panel = (
    <Paper
      variant="outlined"
      square
      sx={{ display: 'flex', flexDirection: 'column', minHeight: 0, height: '100%', borderTop: 0, borderBottom: 0, borderRight: 0 }}
    >
      <Tabs value={tab} onChange={(_, v: PanelTab) => setTab(v)} sx={{ borderBottom: 1, borderColor: 'divider', px: 1 }}>
        <Tab value="mindmap" label="Mind map" />
        <Tab value="sources" label={`Sources (${Object.keys(snapshot.sources).length})`} />
        <Tab value="report" label="Report" />
        <Tab value="panel" label="Panel" />
      </Tabs>
      <Box sx={{ flex: 1, overflow: 'auto', p: 1.5 }}>
        {tab === 'mindmap' && (
          <MindMap
            root={snapshot.mindMap}
            sources={snapshot.sources}
            highlight={nodeHighlights}
            reveal={reveal}
            onFocusSources={(ids) => {
              setFocusSources(ids);
              setFocusTurn(null);
            }}
            citingTurns={turnHighlights.size}
          />
        )}
        {tab === 'sources' && <SourceList sources={snapshot.sources} counts={citationCounts} />}
        {tab === 'report' && <ReportView snapshot={snapshot} progress={progress} onShowSource={showSource} />}
        {tab === 'panel' && <Panel snapshot={snapshot} />}
      </Box>
    </Paper>
  );

  return (
    <Box
      sx={{
        height: '100%',
        display: 'grid',
        gridTemplateColumns: narrow ? '1fr' : 'minmax(0, 1fr) 440px',
        gridTemplateRows: narrow ? 'minmax(0, 1fr) minmax(0, 45%)' : '1fr',
      }}
    >
      <Box sx={{ display: 'flex', flexDirection: 'column', minHeight: 0 }}>
        <Timeline
          snapshot={snapshot}
          progress={progress}
          highlights={turnHighlights}
          focusTurn={focusTurn}
          onFocusTurn={(i) => {
            setFocusTurn(i === focusTurn ? null : i);
            setFocusSources([]);
            if (i !== focusTurn) setTab('mindmap');
          }}
          onShowSource={showSource}
        />
        <Composer snapshot={snapshot} />
      </Box>
      {panel}
    </Box>
  );
}

// --------------------------------------------------------------------------- timeline

function Timeline({
  snapshot,
  progress,
  highlights,
  focusTurn,
  onFocusTurn,
  onShowSource,
}: {
  snapshot: CoStormSnapshot;
  progress: Progress | null;
  highlights: Set<number>;
  focusTurn: number | null;
  onFocusTurn: (index: number) => void;
  onShowSource: (id: number) => void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const briefing = snapshot.turns.filter((t) => t && t.phase === 'briefing');
  const discussion = snapshot.turns.filter((t) => t && t.phase === 'discussion');
  const [briefingOpen, setBriefingOpen] = useState(discussion.length === 0);

  useEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [snapshot.turns.length, progress?.text]);

  const card = (turn: Turn) => (
    <TurnCard
      key={turn.index}
      turn={turn}
      sources={snapshot.sources}
      highlighted={highlights.has(turn.index)}
      focused={focusTurn === turn.index}
      onFocus={() => onFocusTurn(turn.index)}
      onShowSource={onShowSource}
    />
  );

  return (
    <Box
      ref={scroller}
      onScroll={(e) => {
        const el = e.currentTarget;
        stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
      }}
      sx={{ flex: 1, overflow: 'auto', px: { xs: 1.5, md: 3 }, py: 2 }}
    >
      <Box sx={{ maxWidth: 820, mx: 'auto' }}>
        {snapshot.turns.length === 0 && snapshot.job?.op === 'warm_start' && (
          <Alert severity="info" icon={<CircularProgress size={18} />}>
            Warm start: the system is researching the topic from several perspectives and building the mind map. This
            takes a few minutes; a background briefing appears here when it is done.
          </Alert>
        )}
        {briefing.length > 0 && (
          <Accordion
            expanded={briefingOpen}
            onChange={(_, open) => setBriefingOpen(open)}
            disableGutters
            elevation={0}
            sx={{ bgcolor: 'transparent', '&:before': { display: 'none' }, mb: 1 }}
          >
            <AccordionSummary expandIcon={<ExpandMoreIcon />} sx={{ px: 0 }}>
              <Typography sx={{ fontWeight: 600 }}>Background briefing</Typography>
              <Typography color="text.secondary" sx={{ ml: 1 }}>
                {briefing.length} turns · what the system learned during the warm start
              </Typography>
            </AccordionSummary>
            <AccordionDetails sx={{ px: 0 }}>
              <Stack spacing={1.5}>{briefing.map(card)}</Stack>
            </AccordionDetails>
          </Accordion>
        )}
        <Stack spacing={1.5}>{discussion.map(card)}</Stack>
        {snapshot.job && snapshot.turns.length > 0 && (
          <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', py: 2, color: 'text.secondary' }}>
            <CircularProgress size={16} />
            <Typography variant="body2">
              {progress?.text ?? 'Working'}
              {snapshot.job.op === 'autoplay' && snapshot.job.turnsLeft ? ` · ${snapshot.job.turnsLeft} turns to go` : ''}
              {snapshot.status === 'stopping' ? ' · stopping after this turn' : ''}
            </Typography>
          </Stack>
        )}
      </Box>
    </Box>
  );
}

function initials(role: string): string {
  if (role === 'Guest') return 'You';
  return role
    .split(/\s+/)
    .filter((w) => /^[A-Za-z]/.test(w) && !['and', 'of', 'the'].includes(w.toLowerCase()))
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join('');
}

function TurnCard({
  turn,
  sources,
  highlighted,
  focused,
  onFocus,
  onShowSource,
}: {
  turn: Turn;
  sources: CoStormSnapshot['sources'];
  highlighted: boolean;
  focused: boolean;
  onFocus: () => void;
  onShowSource: (id: number) => void;
}) {
  const [details, setDetails] = useState(false);
  const color = speakerColor(turn.speaker, turn.role);
  const name = turn.speaker === 'guest' ? 'You' : turn.role;
  const isQuestion = /question|request/i.test(turn.kind);

  return (
    <Paper
      variant="outlined"
      onClick={onFocus}
      sx={{
        p: 1.5,
        cursor: 'pointer',
        borderColor: focused ? 'primary.main' : highlighted ? 'warning.main' : 'divider',
        bgcolor: highlighted ? 'rgba(237, 108, 2, 0.04)' : turn.speaker === 'guest' ? 'rgba(46, 125, 50, 0.04)' : 'background.paper',
        borderLeft: 4,
        borderLeftColor: color,
      }}
    >
      <Stack direction="row" spacing={1.25} sx={{ alignItems: 'center', mb: 0.75 }}>
        <Avatar sx={{ width: 28, height: 28, fontSize: 11, bgcolor: color }}>{initials(turn.role)}</Avatar>
        <Box sx={{ minWidth: 0, flex: 1 }}>
          <Tooltip title={turn.roleDescription || ''} placement="top-start">
            <Typography sx={{ fontWeight: 600, fontSize: 13.5 }} noWrap>
              {name}
            </Typography>
          </Tooltip>
        </Box>
        {isQuestion && <Chip size="small" label="question" variant="outlined" sx={{ height: 20, fontSize: 11 }} />}
      </Stack>
      <Box onClick={(e) => e.stopPropagation()} sx={{ cursor: 'auto' }}>
        <Markdown text={turn.markdown} sources={sources} onShowSource={onShowSource} />
      </Box>
      {(turn.queries.length > 0 || turn.citations.length > 0) && (
        <Box sx={{ mt: 1 }}>
          <Typography
            variant="caption"
            color="text.secondary"
            onClick={(e) => {
              e.stopPropagation();
              setDetails(!details);
            }}
            sx={{ cursor: 'pointer', '&:hover': { color: 'text.primary' } }}
          >
            {[
              turn.queries.length > 0 && `searched ${turn.queries.length} ${turn.queries.length === 1 ? 'query' : 'queries'}`,
              turn.retrieved > 0 && `read ${turn.retrieved} passages`,
              turn.citations.length > 0 && `cites ${turn.citations.length} ${turn.citations.length === 1 ? 'source' : 'sources'}`,
            ]
              .filter(Boolean)
              .join(' · ')}
            {turn.queries.length > 0 && (details ? ' ▴' : ' ▾')}
          </Typography>
          <Collapse in={details}>
            <Box sx={{ mt: 0.5 }}>
              {turn.queries.map((q) => (
                <Chip key={q} size="small" label={q} sx={{ mr: 0.5, mb: 0.5, height: 22 }} />
              ))}
            </Box>
          </Collapse>
        </Box>
      )}
    </Paper>
  );
}

// --------------------------------------------------------------------------- composer

function Composer({ snapshot }: { snapshot: CoStormSnapshot }) {
  const [text, setText] = useState('');
  const [turns, setTurns] = useState(3);
  const [error, setError] = useState<string | null>(null);
  const { pending, run: track } = useAction();
  const busy = snapshot.job !== null || pending !== null;
  const warmedUp = snapshot.turnCount > 0;
  const spinner = (key: string, icon: React.ReactNode) => (pending === key ? <CircularProgress size={16} color="inherit" /> : icon);

  const run = async (key: string, action: () => Promise<unknown>, clear = false) => {
    setError(null);
    try {
      await track(key, action);
      if (clear) setText('');
    } catch (e) {
      setError(e instanceof ApiError && e.status === 409 ? `Busy with ${e.body.job?.op ?? 'another job'}.` : (e as Error).message);
    }
  };

  const send = () => text.trim() && run('send', () => api.message(snapshot.id, text), true);

  return (
    <Box sx={{ borderTop: 1, borderColor: 'divider', bgcolor: 'background.paper', px: { xs: 1.5, md: 3 }, py: 1.5 }}>
      <Box sx={{ maxWidth: 820, mx: 'auto' }}>
        {error && (
          <Alert severity="error" onClose={() => setError(null)} sx={{ mb: 1 }}>
            {error}
          </Alert>
        )}
        <Stack direction="row" spacing={1} sx={{ alignItems: 'flex-end' }}>
          <TextField
            fullWidth
            multiline
            maxRows={6}
            size="small"
            placeholder={warmedUp ? 'Join the conversation: ask a question or steer the discussion…' : 'Available after the warm start'}
            value={text}
            disabled={!warmedUp}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                if (!busy) void send();
              }
            }}
          />
          <Button variant="contained" onClick={send} disabled={busy || !warmedUp || !text.trim()} endIcon={spinner('send', <SendIcon />)}>
            Send
          </Button>
        </Stack>
        <Stack direction="row" spacing={1} sx={{ mt: 1, alignItems: 'center' }}>
          <Button
            size="small"
            variant="outlined"
            startIcon={spinner('step', <SkipNextIcon />)}
            disabled={busy || !warmedUp}
            onClick={() => run('step', () => api.step(snapshot.id))}
          >
            Next turn
          </Button>
          <ButtonGroup size="small" variant="outlined" disabled={busy || !warmedUp}>
            <Button startIcon={spinner('autoplay', <PlayArrowIcon />)} onClick={() => run('autoplay', () => api.autoplay(snapshot.id, turns))}>
              Autoplay
            </Button>
            <Select
              size="small"
              value={turns}
              onChange={(e) => setTurns(Number(e.target.value))}
              disabled={busy || !warmedUp}
              sx={{ height: 30, fontSize: 13, borderRadius: 0, '& .MuiSelect-select': { py: 0.25 } }}
            >
              {[3, 5, 10, 20].map((n) => (
                <MenuItem key={n} value={n}>
                  {n} turns
                </MenuItem>
              ))}
            </Select>
          </ButtonGroup>
          {snapshot.job?.stoppable && (
            <Button
              size="small"
              color="warning"
              startIcon={spinner('stop', <StopIcon />)}
              disabled={snapshot.status === 'stopping' || pending === 'stop'}
              onClick={() => run('stop', () => api.stop(snapshot.id))}
            >
              {snapshot.status === 'stopping' ? 'Stopping after this turn…' : 'Stop'}
            </Button>
          )}
          <Box sx={{ flex: 1 }} />
          <Typography variant="caption" color="text.secondary">
            Enter sends · Shift+Enter for a new line
          </Typography>
        </Stack>
      </Box>
    </Box>
  );
}

// --------------------------------------------------------------------------- panel of experts

function Panel({ snapshot }: { snapshot: CoStormSnapshot }) {
  if (snapshot.experts.length === 0) {
    return <Typography color="text.secondary">The panel is chosen during the warm start.</Typography>;
  }
  return (
    <Stack spacing={1.5}>
      <Typography variant="body2" color="text.secondary">
        The experts currently at the table. The moderator changes the panel as the discussion moves on.
      </Typography>
      {snapshot.experts.map((expert) => (
        <Stack key={expert.name} direction="row" spacing={1.25}>
          <Avatar sx={{ width: 28, height: 28, fontSize: 11, bgcolor: speakerColor('expert', expert.name) }}>
            {initials(expert.name)}
          </Avatar>
          <Box>
            <Typography sx={{ fontWeight: 600 }}>{expert.name}</Typography>
            <Typography variant="body2" color="text.secondary">
              {expert.description}
            </Typography>
          </Box>
        </Stack>
      ))}
    </Stack>
  );
}
