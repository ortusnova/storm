import RadioButtonCheckedIcon from '@mui/icons-material/RadioButtonChecked';
import RadioButtonUncheckedIcon from '@mui/icons-material/RadioButtonUnchecked';
import {
  Alert,
  AppBar,
  Box,
  Button,
  ButtonBase,
  CircularProgress,
  Container,
  FormControl,
  FormHelperText,
  InputLabel,
  ListSubheader,
  MenuItem,
  Paper,
  Select,
  Stack,
  TextField,
  Toolbar,
  Typography,
} from '@mui/material';
import { useEffect, useState } from 'react';
import type { Config, Mode, OutputStyle, Provider, SearchProviderInfo } from '../../shared/types.ts';
import { api, useConfig, useHealth } from '../api.ts';
import { navigate } from '../route.ts';
import { SidebarButton } from './AppShell.tsx';
import HealthBanner from './HealthBanner.tsx';

const MODES: { mode: Mode; title: string; text: string; submit: string }[] = [
  {
    mode: 'costorm',
    title: 'Round table',
    text: 'A moderator and a panel of AI experts discuss the topic while you watch. Join in any time, follow the mind map as it grows, and ask for a cited report whenever you like.',
    submit: 'Start round table',
  },
  {
    mode: 'storm',
    title: 'One-shot article',
    text: 'STORM researches the topic from several perspectives and writes a cited, Wikipedia-style article in one go. Nothing to steer; takes a few minutes.',
    submit: 'Write article',
  },
  {
    mode: 'product_hunt',
    title: 'Product Hunt',
    text: 'Two-stage multi-turn product research: first discover and narrow options with reviews, specs, and an interactive shortlist table; then hunt dealers, online marketplaces, pricing, and stock for your shortlist.',
    submit: 'Start product hunt',
  },
];

const OUTPUTS: { style: OutputStyle; title: string; text: Record<'costorm' | 'storm', string> }[] = [
  {
    style: 'article',
    title: 'Wikipedia-style article',
    text: {
      storm: 'The cited article as STORM writes it: headings and paragraphs, with numbered sources.',
      costorm: 'The cited report you ask for at any point: headings and paragraphs, with numbered sources.',
    },
  },
  {
    style: 'visual',
    title: 'Visual format',
    text: {
      storm:
        'The article redrawn with an outline to jump around: flowcharts, concept maps, trees, tables, charts and bullets, one fitting visual per subsection. The text stays one click away. One extra model pass at the end.',
      costorm:
        'Each report you write is also redrawn with an outline to jump around: flowcharts, concept maps, trees, tables, charts and bullets. The text stays one click away. One extra model pass per report.',
    },
  },
];

type NumberField = { key: string; label: string; help: string };

const FIELDS: Record<Mode, NumberField[]> = {
  costorm: [
    { key: 'experts', label: 'Experts in the warm start', help: 'Perspectives explored before the round table starts' },
    { key: 'resultsPerQuery', label: 'Results per search', help: 'Pages read for each search query' },
  ],
  storm: [
    { key: 'perspectives', label: 'Perspectives', help: 'How many viewpoints interview the expert' },
    { key: 'questions', label: 'Questions per perspective', help: 'Length of each research conversation' },
    { key: 'resultsPerQuery', label: 'Results per search', help: 'Pages read for each search query' },
  ],
  product_hunt: [
    { key: 'resultsPerQuery', label: 'Results per search', help: 'Pages considered per search query' },
  ],
};

function defaultsFor(config: Config, mode: Mode): Record<string, string> {
  const modeCfg = config[mode] ?? {};
  const values = Object.fromEntries(Object.entries(modeCfg).map(([k, v]) => [k, String(v)]));
  return { ...values, strongModel: config.strongModel, fastModel: config.fastModel, search: config.search };
}

export default function NewSessionPage() {
  const config = useConfig();
  const health = useHealth();
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [searches, setSearches] = useState<SearchProviderInfo[] | null>(null);
  const [mode, setMode] = useState<Mode>('costorm');
  const [outputStyle, setOutputStyle] = useState<OutputStyle>('article');
  const [topic, setTopic] = useState('');
  const [options, setOptions] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .providers()
      .then(setProviders)
      .catch((e: Error) => setError(`Could not list models: ${e.message}`));
    api
      .searchProviders()
      .then(setSearches)
      .catch((e: Error) => setError(`Could not list search providers: ${e.message}`));
  }, []);

  // Fill in the defaults for the mode, keeping the models already picked.
  useEffect(() => {
    if (!config) return;
    setOptions((current) => {
      const defaults = defaultsFor(config, mode);
      return {
        ...defaults,
        strongModel: current.strongModel ?? defaults.strongModel,
        fastModel: current.fastModel ?? defaults.fastModel,
        search: current.search ?? defaults.search,
      };
    });
  }, [config, mode]);

  const chosen = MODES.find((m) => m.mode === mode)!;

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const sent: Record<string, unknown> = {};
      for (const f of FIELDS[mode]) if (options[f.key]?.trim()) sent[f.key] = Number(options[f.key]);
      for (const key of ['strongModel', 'fastModel', 'search']) if (options[key]) sent[key] = options[key];
      if (mode === 'product_hunt') {
        sent.domainMode = options.domainMode || 'auto';
        sent.startStage = options.startStage || 'auto';
      } else {
        sent.outputStyle = outputStyle;
      }
      const session = await api.create(mode, topic, sent);
      navigate(`/s/${session.id}`);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <Box>
      <AppBar position="static" color="inherit" elevation={0} sx={{ borderBottom: 1, borderColor: 'divider' }}>
        <Toolbar variant="dense" sx={{ gap: 1.5 }}>
          <SidebarButton />
          <Typography variant="h6" sx={{ fontWeight: 600, fontSize: 17 }}>
            New session
          </Typography>
        </Toolbar>
      </AppBar>
      <Container maxWidth="md" sx={{ py: 4 }}>
        <HealthBanner health={health} />

        <Section title="Topic">
          <TextField
            autoFocus
            fullWidth
            multiline
            minRows={4}
            placeholder="Describe what you want to research, as briefly or as fully as you like."
            value={topic}
            onChange={(e) => setTopic(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && topic.trim() && !busy) void submit();
            }}
            sx={{ bgcolor: 'background.paper' }}
          />
        </Section>

        <Section title="Kind of session">
          <Box role="radiogroup" sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr 1fr' }, gap: 2 }}>
            {MODES.map((m) => (
              <ModeCard key={m.mode} title={m.title} text={m.text} selected={mode === m.mode} onSelect={() => setMode(m.mode)} />
            ))}
          </Box>
        </Section>

        {mode !== 'product_hunt' && (
          <Section title="Output style">
            <Box role="radiogroup" sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 2 }}>
              {OUTPUTS.map((o) => (
                <ModeCard
                  key={o.style}
                  title={o.title}
                  text={o.text[mode]}
                  selected={outputStyle === o.style}
                  onSelect={() => setOutputStyle(o.style)}
                />
              ))}
            </Box>
          </Section>
        )}

        <Section title="Settings">
          <Paper variant="outlined" sx={{ p: 2.5 }}>
            <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 2.5 }}>
              {FIELDS[mode].map((f) => (
                <TextField
                  key={f.key}
                  size="small"
                  type="number"
                  label={f.label}
                  helperText={f.help}
                  value={options[f.key] ?? ''}
                  onChange={(e) => setOptions({ ...options, [f.key]: e.target.value })}
                  slotProps={{ htmlInput: { min: 1, max: 20 } }}
                />
              ))}
              {mode === 'product_hunt' ? (
                <>
                  <FormControl size="small">
                    <InputLabel id="domain-mode-label">Product domain</InputLabel>
                    <Select
                      labelId="domain-mode-label"
                      label="Product domain"
                      value={options.domainMode || 'auto'}
                      onChange={(e) => setOptions({ ...options, domainMode: e.target.value })}
                    >
                      <MenuItem value="auto">Auto-detect from prompt</MenuItem>
                      <MenuItem value="local_physical">Local / physical goods (dealers, radius)</MenuItem>
                      <MenuItem value="ecommerce">Online e-commerce (Amazon, Newegg, eBay, AliExpress, Alibaba)</MenuItem>
                      <MenuItem value="hybrid">Hybrid (local dealers + online marketplaces)</MenuItem>
                    </Select>
                    <FormHelperText>Shapes dealer geo-filtering vs. landed shipping &amp; MOQ extraction</FormHelperText>
                  </FormControl>
                  <FormControl size="small">
                    <InputLabel id="start-stage-label">Starting stage</InputLabel>
                    <Select
                      labelId="start-stage-label"
                      label="Starting stage"
                      value={options.startStage || 'auto'}
                      onChange={(e) => setOptions({ ...options, startStage: e.target.value })}
                    >
                      <MenuItem value="auto">Auto (discover first unless exact SKUs given)</MenuItem>
                      <MenuItem value="discover">Stage 1: Discover &amp; narrow options first</MenuItem>
                      <MenuItem value="source">Stage 2: Hunt purchase options right away</MenuItem>
                    </Select>
                    <FormHelperText>Start with reviews &amp; specs to build a shortlist, or jump straight to pricing</FormHelperText>
                  </FormControl>
                </>
              ) : (
                FIELDS[mode].length % 2 === 1 && <Box sx={{ display: { xs: 'none', sm: 'block' } }} />
              )}
              <ModelSelect
                label="Strong model"
                help={mode === 'product_hunt' ? 'Planning, follow-up routing, synthesis' : 'Answers, writing, outlines'}
                value={options.strongModel ?? ''}
                providers={providers}
                onChange={(v) => setOptions({ ...options, strongModel: v })}
              />
              <ModelSelect
                label="Fast model"
                help={
                  mode === 'storm'
                    ? 'Research conversations'
                    : mode === 'product_hunt'
                      ? 'Per-page spec & listing extraction'
                      : 'Turn-taking, mind map'
                }
                value={options.fastModel ?? ''}
                providers={providers}
                onChange={(v) => setOptions({ ...options, fastModel: v })}
              />
              <SearchSelect
                value={options.search ?? ''}
                searches={searches}
                onChange={(v) => setOptions({ ...options, search: v })}
              />
            </Box>
            <ProviderNotes providers={providers} />
          </Paper>
        </Section>

        {error && (
          <Alert severity="error" sx={{ mb: 2 }}>
            {error}
          </Alert>
        )}
        <Stack direction="row" spacing={1.5} sx={{ justifyContent: 'flex-end', alignItems: 'center' }}>
          <Typography variant="caption" color="text.secondary" sx={{ flex: 1 }}>
            Ctrl+Enter in the topic starts it
          </Typography>
          <Button
            variant="contained"
            size="large"
            onClick={submit}
            disabled={!topic.trim() || busy}
            startIcon={busy ? <CircularProgress size={16} color="inherit" /> : undefined}
          >
            {chosen.submit}
          </Button>
        </Stack>
      </Container>
    </Box>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <Box component="section" sx={{ mb: 4 }}>
      <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1.25 }}>
        {title}
      </Typography>
      {children}
    </Box>
  );
}

function ModeCard({
  title,
  text,
  selected,
  onSelect,
}: {
  title: string;
  text: string;
  selected: boolean;
  onSelect: () => void;
}) {
  return (
    <ButtonBase
      role="radio"
      aria-checked={selected}
      onClick={onSelect}
      focusRipple
      sx={{
        display: 'flex',
        alignItems: 'flex-start',
        justifyContent: 'flex-start',
        gap: 1.5,
        textAlign: 'left',
        p: 2,
        borderRadius: 2,
        border: 2,
        borderColor: selected ? 'primary.main' : 'divider',
        bgcolor: selected ? 'primary.main' : 'background.paper',
        color: selected ? 'primary.contrastText' : 'text.primary',
        transition: 'background-color 120ms, border-color 120ms',
        '&:hover': { borderColor: 'primary.main', bgcolor: selected ? 'primary.dark' : 'rgba(63, 95, 168, 0.06)' },
      }}
    >
      {selected ? (
        <RadioButtonCheckedIcon sx={{ mt: '1px' }} />
      ) : (
        <RadioButtonUncheckedIcon sx={{ mt: '1px', color: 'text.secondary' }} />
      )}
      <Box>
        <Typography sx={{ fontWeight: 600, fontSize: 15, mb: 0.5 }}>{title}</Typography>
        <Typography variant="body2" sx={{ opacity: selected ? 0.92 : 0.75 }}>
          {text}
        </Typography>
      </Box>
    </ButtonBase>
  );
}

function ModelSelect({
  label,
  help,
  value,
  providers,
  onChange,
}: {
  label: string;
  help: string;
  value: string;
  providers: Provider[] | null;
  onChange: (value: string) => void;
}) {
  const usable = (providers ?? []).filter((p) => p.available);
  const known = new Set(usable.flatMap((p) => p.models.map((m) => `${p.id}/${m.id}`)));
  const id = `model-${label.replace(/\s+/g, '-').toLowerCase()}`;
  const items: React.ReactNode[] = [];
  for (const p of usable) {
    items.push(<ListSubheader key={`h-${p.id}`}>{p.label}</ListSubheader>);
    for (const m of p.models) {
      items.push(
        <MenuItem key={`${p.id}/${m.id}`} value={`${p.id}/${m.id}`}>
          <Box>
            <Typography sx={{ fontSize: 14 }}>{m.name}</Typography>
            {m.name !== m.id && (
              <Typography variant="caption" color="text.secondary">
                {m.id}
              </Typography>
            )}
          </Box>
        </MenuItem>,
      );
    }
  }
  // A default the provider no longer lists still has to show as selected.
  if (value && providers && !known.has(value)) {
    items.unshift(
      <MenuItem key={value} value={value}>
        {value}
      </MenuItem>,
    );
  }
  const name = (v: string) => {
    for (const p of usable) {
      const m = p.models.find((model) => `${p.id}/${model.id}` === v);
      if (m) return `${m.name} · ${p.label}`;
    }
    return v;
  };
  return (
    <FormControl size="small" fullWidth>
      <InputLabel id={id}>{label}</InputLabel>
      <Select
        labelId={id}
        label={label}
        value={providers ? value : ''}
        onChange={(e) => onChange(String(e.target.value))}
        renderValue={name}
        disabled={!providers}
        MenuProps={{ slotProps: { paper: { sx: { maxHeight: 420 } } } }}
      >
        {items}
      </Select>
      <FormHelperText>{providers ? help : 'Loading models…'}</FormHelperText>
    </FormControl>
  );
}

function SearchSelect({
  value,
  searches,
  onChange,
}: {
  value: string;
  searches: SearchProviderInfo[] | null;
  onChange: (value: string) => void;
}) {
  const chosen = searches?.find((s) => s.id === value);
  return (
    <FormControl size="small" fullWidth>
      <InputLabel id="search-provider">Web search</InputLabel>
      <Select
        labelId="search-provider"
        label="Web search"
        value={searches ? value : ''}
        onChange={(e) => onChange(String(e.target.value))}
        renderValue={(v) => searches?.find((s) => s.id === v)?.label ?? v}
        disabled={!searches}
      >
        {(searches ?? []).map((s) => (
          <MenuItem key={s.id} value={s.id} disabled={!s.available}>
            <Box>
              <Typography sx={{ fontSize: 14 }}>{s.label}</Typography>
              <Typography variant="caption" color="text.secondary">
                {s.available ? s.detail : `Not available. ${s.setup}`}
              </Typography>
            </Box>
          </MenuItem>
        ))}
      </Select>
      <FormHelperText>
        {chosen ? `Searches and reads the top pages${chosen.detail ? ` · ${chosen.detail}` : ''}` : 'Loading…'}
      </FormHelperText>
    </FormControl>
  );
}

function ProviderNotes({ providers }: { providers: Provider[] | null }) {
  if (!providers) return null;
  const notes = [
    ...providers.filter((p) => p.available && p.error).map((p) => `${p.label}: ${p.error} Showing a built-in list.`),
    ...providers.filter((p) => !p.available).map((p) => `${p.label} is not set up. ${p.setup}`),
  ];
  if (!notes.length) return null;
  return (
    <Box sx={{ mt: 2 }}>
      {notes.map((n) => (
        <Typography key={n} variant="caption" color="text.secondary" sx={{ display: 'block' }}>
          {n}
        </Typography>
      ))}
    </Box>
  );
}
