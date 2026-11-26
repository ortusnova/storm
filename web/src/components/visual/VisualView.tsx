import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { Box, Button, Collapse, Stack, Typography } from '@mui/material';
import { useEffect, useRef, useState } from 'react';
import type { Sources, Visual, VisualBlock, VisualSection } from '../../../shared/types.ts';
import Markdown from '../Markdown.tsx';
import VisualBody, { FormatTag } from './blocks.tsx';

/** How long a jumped-to block keeps its highlight ring; matches the keyframes below. */
const FLASH_MS = 1600;

const blockDomId = (visual: Visual, block: VisualBlock) => `visual-${visual.id}-b${block.id}`;
const sectionDomId = (visual: Visual, index: number) => `visual-${visual.id}-s${index}`;

const partTitle = (block: VisualBlock) => (block.subsection === 'Introduction' ? 'Introduction' : block.subsection);

/** A section shown as one leaf when it has a single block, otherwise a collapsible node. */
function OutlineNode({
  visual,
  section,
  index,
  open,
  onToggle,
  onJump,
}: {
  visual: Visual;
  section: VisualSection;
  index: number;
  open: boolean;
  onToggle: () => void;
  onJump: (id: string) => void;
}) {
  const blocks = section.blocks;
  if (blocks.length <= 1) {
    const block = blocks[0];
    return (
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75, px: 0.75, py: '3px', borderRadius: 1.5, '&:hover': { bgcolor: 'background.default' } }}>
        <Box component="span" sx={{ flex: 'none', width: 20, textAlign: 'center', color: '#9fb3dc' }}>
          •
        </Box>
        <Box
          component="button"
          onClick={() => block && onJump(blockDomId(visual, block))}
          sx={{ ...leafSx, fontWeight: 600, fontSize: 15, textAlign: 'left', p: 0 }}
        >
          {section.title}
        </Box>
        {block && <FormatTag format={block.format} />}
      </Box>
    );
  }
  return (
    <Box>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75, px: 0.75, py: '3px', borderRadius: 1.5, '&:hover': { bgcolor: 'background.default' } }}>
        <Box
          component="button"
          aria-label={`${open ? 'Close' : 'Open'} ${section.title}`}
          aria-expanded={open}
          onClick={onToggle}
          sx={{
            flex: 'none',
            width: 20,
            height: 20,
            p: 0,
            border: 0,
            bgcolor: 'transparent',
            color: 'text.secondary',
            cursor: 'pointer',
            display: 'grid',
            placeItems: 'center',
            transition: 'transform .12s',
            transform: open ? 'rotate(90deg)' : 'none',
          }}
        >
          <ExpandMoreIcon sx={{ fontSize: 16, transform: 'rotate(-90deg)' }} />
        </Box>
        <Box component="span" onClick={onToggle} sx={{ fontWeight: 600, fontSize: 15, cursor: 'pointer' }}>
          {section.title}
        </Box>
        <Box component="span" sx={{ fontSize: 12, color: 'text.secondary' }}>
          {blocks.length} parts
        </Box>
        <Box
          component="button"
          title="Go to the section"
          aria-label={`Go to ${section.title}`}
          onClick={() => onJump(sectionDomId(visual, index))}
          sx={{ ...leafSx, fontSize: 12, ml: 0.5, opacity: 0.7 }}
        >
          <ExpandMoreIcon sx={{ fontSize: 14, verticalAlign: 'middle' }} />
        </Box>
      </Box>
      <Collapse in={open} timeout={150}>
        <Box component="ul" sx={{ listStyle: 'none', m: 0, ml: '13px', py: 0, pl: 2, borderLeft: '2px solid #d6dbe8' }}>
          {blocks.map((b) => (
            <Box
              component="li"
              key={b.id}
              sx={{ display: 'flex', alignItems: 'center', gap: 0.75, px: 0.75, py: '3px', borderRadius: 1.5, '&:hover': { bgcolor: 'background.default' } }}
            >
              <Box component="span" sx={{ flex: 'none', width: 20, textAlign: 'center', color: '#9fb3dc' }}>
                •
              </Box>
              <Box component="button" onClick={() => onJump(blockDomId(visual, b))} sx={leafSx}>
                {partTitle(b)}
              </Box>
              <FormatTag format={b.format} />
            </Box>
          ))}
        </Box>
      </Collapse>
    </Box>
  );
}

const leafSx = {
  border: 0,
  bgcolor: 'transparent',
  p: 0,
  font: 'inherit',
  fontSize: 14,
  color: 'text.primary',
  cursor: 'pointer',
  textAlign: 'left',
  '&:hover': { color: 'primary.main', textDecoration: 'underline' },
} as const;

function BlockCard({
  visual,
  section,
  block,
  sources,
  onShowSource,
}: {
  visual: Visual;
  section: VisualSection;
  block: VisualBlock;
  sources: Sources;
  onShowSource?: (id: number) => void;
}) {
  const [showOriginal, setShowOriginal] = useState(false);
  const showTitle = section.blocks.length > 1 || block.subsection !== 'Introduction';
  return (
    <Box
      id={blockDomId(visual, block)}
      sx={{
        border: 1,
        borderColor: 'divider',
        borderRadius: 2,
        bgcolor: 'background.paper',
        my: 1.75,
        scrollMarginTop: 16,
        '@keyframes visual-flash': {
          from: { boxShadow: '0 0 0 4px rgba(63, 95, 168, 0.45)' },
          to: { boxShadow: '0 0 0 4px rgba(63, 95, 168, 0)' },
        },
        '&.flash': { animation: `visual-flash ${FLASH_MS}ms ease-out` },
      }}
    >
      <Stack direction="row" spacing={1.25} sx={{ alignItems: 'baseline', flexWrap: 'wrap', rowGap: 0.5, px: 2.25, pt: 1.75 }}>
        {showTitle && (
          <Typography component="h3" sx={{ fontSize: 16, fontWeight: 700, m: 0 }}>
            {partTitle(block)}
          </Typography>
        )}
        <FormatTag format={block.format} />
      </Stack>
      {block.format !== 'text' && block.why && (
        <Typography sx={{ px: 2.25, pt: 0.5, fontSize: 12.5, color: 'text.secondary', fontStyle: 'italic' }}>
          {block.why}
        </Typography>
      )}
      <Box sx={{ px: 2.25, pt: 1.75, pb: 2 }}>
        {block.format === 'text' ? (
          <Markdown text={block.original} sources={sources} onShowSource={onShowSource} />
        ) : (
          <VisualBody block={block} sources={sources} onShowSource={onShowSource} />
        )}
      </Box>
      {block.format !== 'text' && block.original.trim() !== '' && (
        <Box sx={{ borderTop: 1, borderColor: 'divider' }}>
          <Box
            component="button"
            aria-expanded={showOriginal}
            onClick={() => setShowOriginal(!showOriginal)}
            sx={{
              display: 'flex',
              alignItems: 'center',
              gap: 0.5,
              width: '100%',
              border: 0,
              bgcolor: 'transparent',
              cursor: 'pointer',
              px: 2.25,
              py: 1,
              font: 'inherit',
              fontSize: 12.5,
              color: 'text.secondary',
              textAlign: 'left',
              '&:hover': { color: 'primary.main' },
            }}
          >
            <ExpandMoreIcon fontSize="small" sx={{ transition: 'transform .15s', transform: showOriginal ? 'rotate(180deg)' : 'none' }} />
            {showOriginal ? 'Hide the original text' : 'Show the original text'}
          </Box>
          <Collapse in={showOriginal}>
            <Box sx={{ px: 2.25, pb: 1.75, maxWidth: 820 }}>
              <Markdown text={block.original} sources={sources} onShowSource={onShowSource} />
            </Box>
          </Collapse>
        </Box>
      )}
    </Box>
  );
}

export default function VisualView({
  visual,
  sources,
  onShowSource,
}: {
  visual: Visual;
  sources: Sources;
  onShowSource?: (id: number) => void;
}) {
  const sections = visual.sections ?? [];
  const [openSections, setOpenSections] = useState<Set<number>>(() => new Set());
  const [outlineGone, setOutlineGone] = useState(false);
  const outlineRef = useRef<HTMLDivElement | null>(null);

  // The floating button appears only while the outline is above the visible area.
  useEffect(() => {
    const el = outlineRef.current;
    if (!el || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries[entries.length - 1];
        setOutlineGone(!entry.isIntersecting && entry.boundingClientRect.bottom < 0);
      },
      { threshold: 0 },
    );
    observer.observe(el);
    return () => {
      observer.disconnect();
      setOutlineGone(false);
    };
  }, []);

  // Every block and section carries the flash keyframes, which only run once `.flash` is added;
  // re-adding it after a reflow restarts the animation when a link is followed twice.
  const flash = (target: HTMLElement) => {
    target.classList.remove('flash');
    void target.offsetWidth;
    target.classList.add('flash');
    window.setTimeout(() => target.classList.remove('flash'), FLASH_MS);
  };

  const jump = (id: string) => {
    const target = document.getElementById(id);
    if (!target) return;
    // The page scrolls inside a nested overflow container, so scrollIntoView, not window.scrollTo.
    // In a background tab the browser can refuse to animate; the flash should still happen.
    try {
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch {
      target.scrollIntoView();
    }
    flash(target);
  };

  const toggle = (index: number) =>
    setOpenSections((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });

  return (
    <Box>
      <Box
        id={`visual-${visual.id}-outline`}
        ref={outlineRef}
        sx={{ border: 1, borderColor: 'divider', borderRadius: 2, bgcolor: 'background.paper', px: 2.5, pt: 2, pb: 2.25, mt: 1, mb: 1, scrollMarginTop: 12 }}
      >
        <Stack direction="row" spacing={1.5} sx={{ alignItems: 'baseline', flexWrap: 'wrap', rowGap: 1, mb: 1.25 }}>
          <Typography component="h2" sx={{ fontSize: 20, fontWeight: 700, m: 0 }}>
            Outline
          </Typography>
          <Typography variant="caption" color="text.secondary">
            Open a section to see its parts; each part links to its visual below.
          </Typography>
          <Box sx={{ flex: 1 }} />
          <Button size="small" variant="outlined" onClick={() => setOpenSections(new Set(sections.map((_, i) => i)))}>
            Expand all
          </Button>
          <Button size="small" variant="outlined" disabled={openSections.size === 0} onClick={() => setOpenSections(new Set())}>
            Collapse all
          </Button>
        </Stack>
        <Box component="ul" sx={{ listStyle: 'none', m: 0, p: 0 }}>
          {sections.map((section, i) => (
            <Box component="li" key={i}>
              <OutlineNode
                visual={visual}
                section={section}
                index={i}
                open={openSections.has(i)}
                onToggle={() => toggle(i)}
                onJump={jump}
              />
            </Box>
          ))}
        </Box>
        {sections.length === 0 && (
          <Typography variant="body2" color="text.secondary">
            Nothing to outline yet.
          </Typography>
        )}
      </Box>

      {sections.map((section, si) => (
        <Box component="section" key={si} sx={{ mt: 5 }}>
          <Typography
            component="h2"
            id={sectionDomId(visual, si)}
            sx={{
              fontSize: 22,
              fontWeight: 700,
              m: 0,
              mb: 0.5,
              scrollMarginTop: 16,
              borderRadius: 0.5,
              '@keyframes visual-flash': {
                from: { boxShadow: '0 0 0 4px rgba(63, 95, 168, 0.45)' },
                to: { boxShadow: '0 0 0 4px rgba(63, 95, 168, 0)' },
              },
              '&.flash': { animation: `visual-flash ${FLASH_MS}ms ease-out` },
            }}
          >
            {section.title}
          </Typography>
          {section.gist && (
            <Typography color="text.secondary" sx={{ mb: 1.75, maxWidth: 820 }}>
              {section.gist}
            </Typography>
          )}
          {section.blocks.map((block) => (
            <BlockCard key={block.id} visual={visual} section={section} block={block} sources={sources} onShowSource={onShowSource} />
          ))}
        </Box>
      ))}

      <Button
        variant="contained"
        onClick={() => jump(`visual-${visual.id}-outline`)}
        aria-hidden={!outlineGone}
        tabIndex={outlineGone ? 0 : -1}
        sx={{
          position: 'fixed',
          right: 22,
          bottom: 22,
          zIndex: (theme) => theme.zIndex.tooltip,
          borderRadius: 99,
          px: 2,
          py: 0.75,
          fontSize: 13,
          fontWeight: 600,
          boxShadow: '0 2px 8px rgba(0,0,0,.18)',
          opacity: outlineGone ? 1 : 0,
          pointerEvents: outlineGone ? 'auto' : 'none',
          transition: 'opacity .2s',
        }}
      >
        Outline
      </Button>
    </Box>
  );
}
