import type {
  Article,
  CoStormSnapshot,
  DialogueTurn,
  Expert,
  Job,
  MindMapNode,
  PhListing,
  PhProduct,
  PhSpec,
  PhVendor,
  ProductHuntReport,
  ProductHuntSnapshot,
  Progress,
  Report,
  ServerEvent,
  Snapshot,
  Sources,
  Status,
  StormPhase,
  StormSnapshot,
  Publication,
  Turn,
  Usage,
  Visual,
} from './types.ts';

export interface SessionState {
  snapshot: Snapshot;
  /** The latest progress line of the running job. */
  progress: Progress | null;
  /** Events were lost; the snapshot has to be fetched again. */
  stale: boolean;
}

export function initialState(snapshot: Snapshot): SessionState {
  const progress = snapshot.job?.progress ? { step: 'job', text: snapshot.job.progress } : null;
  return { snapshot, progress, stale: false };
}

function withCoStorm(state: SessionState, seq: number, change: (s: CoStormSnapshot) => Partial<CoStormSnapshot>): SessionState {
  if (state.snapshot.mode !== 'costorm') return state;
  return { ...state, snapshot: { ...state.snapshot, ...change(state.snapshot), seq } };
}

function withStorm(state: SessionState, seq: number, change: (s: StormSnapshot) => Partial<StormSnapshot>): SessionState {
  if (state.snapshot.mode !== 'storm') return state;
  return { ...state, snapshot: { ...state.snapshot, ...change(state.snapshot), seq } };
}

function withProductHunt(
  state: SessionState,
  seq: number,
  change: (s: ProductHuntSnapshot) => Partial<ProductHuntSnapshot>,
): SessionState {
  if (state.snapshot.mode !== 'product_hunt') return state;
  return { ...state, snapshot: { ...state.snapshot, ...change(state.snapshot), seq } };
}

/** Applies one server event. Every event may repeat something the snapshot already has. */
export function reduce(state: SessionState, event: ServerEvent): SessionState {
  if (event.seq <= state.snapshot.seq && event.type !== 'resync') return state;
  const seq = event.seq;
  const data = event.data as never;
  switch (event.type) {
    case 'status': {
      const { status, error, warning, job } = data as {
        status: Status;
        error: string | null;
        warning?: string | null;
        job: Job | null;
      };
      return {
        ...state,
        progress: job ? state.progress : null,
        snapshot: { ...state.snapshot, status, error, warning: warning ?? null, job, seq } as Snapshot,
      };
    }
    case 'warning':
      return {
        ...state,
        snapshot: { ...state.snapshot, warning: (data as { text: string }).text, seq } as Snapshot,
      };
    case 'job_end':
      return { ...state, progress: null, snapshot: { ...state.snapshot, job: null, seq } as Snapshot };
    case 'progress':
      return { ...state, progress: data as Progress, snapshot: { ...state.snapshot, seq } as Snapshot };
    case 'usage':
      return { ...state, snapshot: { ...state.snapshot, usage: data as Usage, seq } as Snapshot };
    case 'resync':
      return { ...state, stale: true };

    case 'turn':
      if (state.snapshot.mode === 'product_hunt') {
        return withProductHunt(state, seq, (s) => {
          const turn = data as Turn;
          const turns = [...s.turns];
          turns[turn.index] = turn;
          return { turns, turnCount: Math.max(s.turnCount, turn.index + 1) };
        });
      }
      return withCoStorm(state, seq, (s) => {
        const turn = data as Turn;
        const turns = [...s.turns];
        turns[turn.index] = turn;
        return { turns, turnCount: Math.max(s.turnCount, turn.index + 1) };
      });
    case 'sources':
      if (state.snapshot.mode === 'product_hunt') {
        return withProductHunt(state, seq, (s) => ({ sources: { ...s.sources, ...(data as Sources) } }));
      }
      return withCoStorm(state, seq, (s) => ({ sources: { ...s.sources, ...(data as Sources) } }));
    case 'hunt.data':
      return withProductHunt(state, seq, () => {
        const payload = data as {
          spec: PhSpec | null;
          products: PhProduct[];
          vendors: PhVendor[];
          listings: PhListing[];
          report: ProductHuntReport | null;
        };
        return {
          spec: payload.spec,
          products: payload.products,
          vendors: payload.vendors,
          listings: payload.listings,
          report: payload.report,
          hasReport: payload.report !== null,
        };
      });
    case 'mindmap':
      return withCoStorm(state, seq, () => ({ mindMap: data as MindMapNode }));
    case 'experts':
      return withCoStorm(state, seq, () => ({ experts: data as Expert[] }));
    case 'report':
      return withCoStorm(state, seq, () => ({ report: data as Report, hasReport: true }));

    case 'visual':
      return state.snapshot.mode === 'storm'
        ? withStorm(state, seq, (s) => ({ article: s.article && { ...s.article, visual: data as Visual } }))
        : withCoStorm(state, seq, (s) => ({ report: s.report && { ...s.report, visual: data as Visual } }));

    case 'publication':
      if (state.snapshot.mode === 'storm') {
        return withStorm(state, seq, (s) => ({
          article: s.article && { ...s.article, publication: data as Publication | null },
          published: data !== null,
        }));
      }
      if (state.snapshot.mode === 'product_hunt') {
        return withProductHunt(state, seq, (s) => ({
          report: s.report && { ...s.report, publication: data as Publication | null },
          published: data !== null,
        }));
      }
      return withCoStorm(state, seq, (s) => ({
        report: s.report && { ...s.report, publication: data as Publication | null },
        published: data !== null,
      }));

    case 'storm.phase':
      return withStorm(state, seq, () => ({ phase: data as StormPhase }));
    case 'storm.perspectives':
      return withStorm(state, seq, () => ({ perspectives: data as string[] }));
    case 'storm.dialogue':
      return withStorm(state, seq, (s) => {
        const { index, ...turn } = data as DialogueTurn & { index: number };
        const liveDialogue = [...s.liveDialogue];
        liveDialogue[index] = turn;
        return { liveDialogue };
      });
    case 'storm.research':
      return withStorm(state, seq, () => {
        const research = data as StormSnapshot['research'];
        return { research, liveDialogue: [], perspectives: research.map((r) => r.perspective) };
      });
    case 'storm.outline':
      return withStorm(state, seq, () => {
        const { draft, text } = data as { draft: boolean; text: string };
        return draft ? { draftOutline: text } : { outline: text };
      });
    case 'storm.article':
      return withStorm(state, seq, () => ({ article: data as Article, hasReport: true }));

    default:
      return { ...state, snapshot: { ...state.snapshot, seq } as Snapshot };
  }
}

/** Which mind-map nodes hold any of the given sources, as paths of node names. */
export function nodesCiting(root: MindMapNode | null, sources: number[]): Set<string> {
  const wanted = new Set(sources);
  const hits = new Set<string>();
  const walk = (node: MindMapNode, path: string) => {
    if (node.sources.some((s) => wanted.has(s))) hits.add(path);
    for (const child of node.children) walk(child, `${path}/${child.name}`);
  };
  if (root) walk(root, '');
  return hits;
}

/** All sources in a node and below it. */
export function sourcesUnder(node: MindMapNode): number[] {
  const out = new Set<number>(node.sources);
  for (const child of node.children) for (const s of sourcesUnder(child)) out.add(s);
  return [...out];
}

export function totalTokens(usage: Usage): number {
  return Object.values(usage).reduce((n, u) => n + (u.prompt_tokens ?? 0) + (u.completion_tokens ?? 0), 0);
}
