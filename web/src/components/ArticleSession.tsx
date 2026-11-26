import DownloadIcon from '@mui/icons-material/Download';
import StopIcon from '@mui/icons-material/Stop';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Box,
  Button,
  Chip,
  CircularProgress,
  Link,
  Paper,
  Stack,
  Step,
  StepContent,
  StepLabel,
  Stepper,
  Tab,
  Tabs,
  Typography,
} from '@mui/material';
import { useState } from 'react';
import type { DialogueTurn, Progress, StormPhase, StormSnapshot } from '../../shared/types.ts';
import { api, reportUrl, useAction } from '../api.ts';
import Markdown, { headingsOf } from './Markdown.tsx';
import OutputToggle, { DrawingNotice, useOutputView } from './OutputToggle.tsx';
import ShareButton from './PublishDialog.tsx';
import { SourceList } from './Sources.tsx';
import VisualView from './visual/VisualView.tsx';

const STEPS: { phase: StormPhase; label: string; text: string }[] = [
  { phase: 'perspectives', label: 'Perspectives', text: 'Survey related topics to decide which viewpoints to research from' },
  { phase: 'research', label: 'Research', text: 'Each perspective interviews a topic expert who answers from web searches' },
  { phase: 'outline', label: 'Outline', text: 'Draft an outline, then refine it with what the research found' },
  { phase: 'article', label: 'Article', text: 'Write each section from the most relevant sources' },
  { phase: 'polish', label: 'Polish', text: 'Add a lead section and tidy up' },
];

/** The perspective's name, without the description STORM appends after a colon. */
function perspectiveName(p: string): string {
  return p.split(':')[0].trim();
}

/** STORM's lead section comes out as "# summary"; show it as the article's opening instead. */
function articleBody(markdown: string): string {
  return markdown.replace(/^#\s*summary\s*\n/i, '');
}

export default function ArticleSession({ snapshot, progress }: { snapshot: StormSnapshot; progress: Progress | null }) {
  const running = snapshot.job !== null;
  const showProgress = running || snapshot.phase !== 'done' || !snapshot.article;
  const [tab, setTab] = useState<'article' | 'references' | 'outline' | 'research'>('article');
  const drawing = useAction();
  const [view, setView] = useOutputView(snapshot.article?.visual?.id, snapshot.outputStyle === 'visual');

  if (showProgress && !snapshot.article?.polished) {
    return <RunProgress snapshot={snapshot} progress={progress} />;
  }
  const article = snapshot.article!;
  const visual = article.visual;
  const showVisual = tab === 'article' && view === 'visual' && visual;
  const makeVisual = () => void drawing.run('visual', () => api.visual(snapshot.id)).catch(() => undefined);
  const headings = headingsOf(article.markdown).filter((h) => !/^summary$/i.test(h.title));

  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column', minHeight: 0 }}>
      <Stack direction="row" sx={{ borderBottom: 1, borderColor: 'divider', px: 2, alignItems: 'center' }}>
        <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ flex: 1 }}>
          <Tab value="article" label="Article" />
          <Tab value="references" label={`References (${Object.keys(article.sources).length})`} />
          <Tab value="outline" label="Outline" />
          <Tab value="research" label={`Research (${snapshot.research.length} perspectives)`} />
        </Tabs>
        <OutputToggle
          view={view}
          onChange={setView}
          hasVisual={visual != null}
          disabled={running || drawing.pending !== null}
          making={drawing.pending !== null || snapshot.job?.op === 'visual'}
          onMake={makeVisual}
        />
        {visual && <ShareButton snapshot={snapshot} publication={article.publication} visual={visual} progress={progress?.text} />}
        <Button size="small" startIcon={<DownloadIcon />} href={reportUrl(snapshot.id)}>
          .md
        </Button>
      </Stack>
      <DrawingNotice job={snapshot.job} progress={progress?.text} />
      <Box sx={{ flex: 1, overflow: 'auto' }}>
        {showVisual && (
          <Box sx={{ maxWidth: 1100, mx: 'auto', px: 3, py: 3 }}>
            <TopicTitle topic={snapshot.topic} />
            <VisualView visual={visual} sources={article.sources} />
          </Box>
        )}
        {tab === 'article' && !showVisual && (
          <Box sx={{ display: 'flex', gap: 4, maxWidth: 1100, mx: 'auto', px: 3, py: 3 }}>
            <Box component="nav" sx={{ width: 220, flexShrink: 0, display: { xs: 'none', md: 'block' } }}>
              <Box sx={{ position: 'sticky', top: 16 }}>
                <Typography variant="overline" color="text.secondary">
                  Contents
                </Typography>
                {headings.map((h) => (
                  <Link
                    key={h.id + h.title}
                    href={`#${h.id}`}
                    underline="hover"
                    color="text.primary"
                    sx={{ display: 'block', pl: (h.level - 1) * 1.5, py: 0.25, fontSize: h.level === 1 ? 13.5 : 12.5 }}
                  >
                    {h.title}
                  </Link>
                ))}
              </Box>
            </Box>
            <Paper variant="outlined" sx={{ flex: 1, minWidth: 0, px: { xs: 2, md: 5 }, py: 4 }}>
              <TopicTitle topic={snapshot.topic} />
              <Markdown text={articleBody(article.markdown)} sources={article.sources} anchors />
            </Paper>
          </Box>
        )}
        {tab === 'references' && (
          <Box sx={{ maxWidth: 820, mx: 'auto', p: 3 }}>
            <SourceList sources={article.sources} />
          </Box>
        )}
        {tab === 'outline' && (
          <Box sx={{ display: 'grid', gridTemplateColumns: { md: '1fr 1fr' }, gap: 2, maxWidth: 1100, mx: 'auto', p: 3 }}>
            <OutlineCard title="Refined with the research" text={snapshot.outline} />
            <OutlineCard title="First draft (from the model's own knowledge)" text={snapshot.draftOutline} />
          </Box>
        )}
        {tab === 'research' && (
          <Box sx={{ maxWidth: 820, mx: 'auto', p: 3 }}>
            <Research snapshot={snapshot} />
          </Box>
        )}
      </Box>
    </Box>
  );
}

function TopicTitle({ topic }: { topic: string }) {
  // A topic written as a paragraph is a prompt, not a title: keep it small.
  const long = topic.length > 90;
  return (
    <Typography
      variant="h4"
      sx={{
        fontSize: long ? 17 : 28,
        fontWeight: long ? 500 : 600,
        color: long ? 'text.secondary' : 'text.primary',
        lineHeight: 1.4,
        mb: 2,
      }}
    >
      {topic}
    </Typography>
  );
}

function OutlineCard({ title, text }: { title: string; text: string | null }) {
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Typography variant="overline" color="text.secondary">
        {title}
      </Typography>
      {text ? (
        <Box component="pre" sx={{ m: 0, fontFamily: 'inherit', whiteSpace: 'pre-wrap', fontSize: 13.5 }}>
          {text}
        </Box>
      ) : (
        <Typography color="text.secondary">Not written yet.</Typography>
      )}
    </Paper>
  );
}

function Dialogue({ turns }: { turns: DialogueTurn[] }) {
  return (
    <Stack spacing={1.5}>
      {turns.map((t, i) => (
        <Box key={i}>
          <Typography sx={{ fontWeight: 600, fontSize: 13.5 }}>Q: {t.question}</Typography>
          <Box sx={{ pl: 1.5, borderLeft: 2, borderColor: 'divider', mt: 0.5 }}>
            <Markdown text={t.answer} />
          </Box>
          {t.queries.length > 0 && (
            <Box sx={{ mt: 0.5 }}>
              {t.queries.map((q) => (
                <Chip key={q} size="small" label={q} sx={{ mr: 0.5, mb: 0.5, height: 20, fontSize: 11 }} />
              ))}
            </Box>
          )}
        </Box>
      ))}
    </Stack>
  );
}

function Research({ snapshot }: { snapshot: StormSnapshot }) {
  if (snapshot.research.length === 0) {
    return <Typography color="text.secondary">No research conversations yet.</Typography>;
  }
  return (
    <>
      {snapshot.research.map((r, i) => (
        <Accordion key={i} disableGutters variant="outlined" sx={{ '&:before': { display: 'none' } }}>
          <AccordionSummary expandIcon={<ExpandMoreIcon />}>
            <Box>
              <Typography sx={{ fontWeight: 600 }}>{perspectiveName(r.perspective) || 'Perspective'}</Typography>
              <Typography variant="body2" color="text.secondary">
                {r.dialogue.length} questions
              </Typography>
            </Box>
          </AccordionSummary>
          <AccordionDetails>
            {r.perspective.includes(':') && (
              <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
                {r.perspective.split(':').slice(1).join(':').trim()}
              </Typography>
            )}
            <Dialogue turns={r.dialogue} />
          </AccordionDetails>
        </Accordion>
      ))}
    </>
  );
}

function RunProgress({ snapshot, progress }: { snapshot: StormSnapshot; progress: Progress | null }) {
  const active = STEPS.findIndex((s) => s.phase === snapshot.phase);
  const activeStep = snapshot.phase === 'done' ? STEPS.length : Math.max(0, active);
  const running = snapshot.job !== null;
  const stopping = useAction();

  const live = (phase: StormPhase) => {
    if (phase === 'perspectives' && snapshot.perspectives.length > 0) {
      return (
        <Box sx={{ mt: 1 }}>
          {snapshot.perspectives.map((p) => (
            <Chip key={p} size="small" label={perspectiveName(p)} title={p} sx={{ mr: 0.5, mb: 0.5 }} />
          ))}
        </Box>
      );
    }
    if (phase === 'research') {
      const feed = snapshot.liveDialogue.filter(Boolean);
      if (snapshot.research.length > 0) return <Research snapshot={snapshot} />;
      if (feed.length === 0) return null;
      return (
        <Paper variant="outlined" sx={{ p: 1.5, mt: 1, maxHeight: 420, overflow: 'auto' }}>
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
            Live: {feed.length} questions answered so far (the conversations run in parallel)
          </Typography>
          <Dialogue turns={feed.slice(-6)} />
        </Paper>
      );
    }
    if (phase === 'outline' && (snapshot.outline || snapshot.draftOutline)) {
      return (
        <Box sx={{ mt: 1 }}>
          <OutlineCard
            title={snapshot.outline ? 'Refined with the research' : 'First draft'}
            text={snapshot.outline ?? snapshot.draftOutline}
          />
        </Box>
      );
    }
    if ((phase === 'article' || phase === 'polish') && snapshot.article) {
      return (
        <Paper variant="outlined" sx={{ p: 2, mt: 1, maxHeight: 420, overflow: 'auto' }}>
          <Typography variant="caption" color="text.secondary">
            Draft
          </Typography>
          <Markdown text={snapshot.article.markdown} sources={snapshot.article.sources} />
        </Paper>
      );
    }
    return null;
  };

  return (
    <Box sx={{ height: '100%', overflow: 'auto' }}>
      <Box sx={{ maxWidth: 860, mx: 'auto', px: 3, py: 3 }}>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 2 }}>
          <Typography sx={{ flex: 1 }} color="text.secondary">
            {running
              ? 'STORM is writing the article. You can leave this page; the run continues on the server.'
              : 'The run is not active.'}
          </Typography>
          {snapshot.job?.stoppable && (
            <Button
              size="small"
              color="warning"
              startIcon={stopping.pending ? <CircularProgress size={16} color="inherit" /> : <StopIcon />}
              disabled={snapshot.status === 'stopping' || stopping.pending !== null}
              onClick={() => void stopping.run('stop', () => api.stop(snapshot.id)).catch(() => undefined)}
            >
              {snapshot.status === 'stopping' ? 'Stopping after this stage…' : 'Stop'}
            </Button>
          )}
        </Stack>
        <Stepper orientation="vertical" activeStep={activeStep}>
          {STEPS.map((step, i) => (
            <Step key={step.phase} expanded={i <= activeStep}>
              <StepLabel
                optional={
                  <Typography variant="caption" color="text.secondary">
                    {step.text}
                  </Typography>
                }
                icon={i === activeStep && running ? <CircularProgress size={22} /> : undefined}
              >
                {step.label}
              </StepLabel>
              <StepContent>
                {i === activeStep && running && progress && (
                  <Typography variant="body2" color="primary">
                    {progress.text}
                  </Typography>
                )}
                {live(step.phase)}
              </StepContent>
            </Step>
          ))}
        </Stepper>
      </Box>
    </Box>
  );
}
