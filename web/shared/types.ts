// The JSON the server sends (storm_server/serialize.py and the session classes).

export type Mode = 'costorm' | 'storm';

export type Status =
  | 'idle'
  | 'queued'
  | 'running'
  | 'stopping'
  | 'done'
  | 'interrupted'
  | 'limited'
  | 'auth_error'
  | 'error';

export interface Job {
  id: string;
  op: string;
  stoppable?: boolean;
  phase?: string;
  progress?: string;
  turnsLeft?: number;
}

export interface SessionSummary {
  id: string;
  mode: Mode;
  topic: string;
  created: string | null;
  updated: string | null;
  status: Status;
  error: string | null;
  /** A problem that did not stop the last job, such as searches finding nothing. */
  warning: string | null;
  turnCount: number;
  hasReport: boolean;
  job: Job | null;
}

export interface Source {
  id: number;
  url: string;
  title: string;
  description: string;
  snippets: string[];
}

export type Sources = Record<string, Source>;

export interface Turn {
  index: number;
  role: string;
  roleDescription: string;
  kind: string;
  speaker: 'guest' | 'moderator' | 'expert';
  phase: 'briefing' | 'discussion';
  markdown: string;
  citations: number[];
  queries: string[];
  retrieved: number;
}

export interface MindMapNode {
  name: string;
  sources: number[];
  children: MindMapNode[];
}

export interface Expert {
  name: string;
  description: string;
}

export interface Report {
  markdown: string;
  atTurn: number | null;
  created: string | null;
  history?: { atTurn: number; created: string; file: string }[];
}

export type Usage = Record<string, { prompt_tokens: number; completion_tokens: number }>;

interface SnapshotBase extends SessionSummary {
  seq: number;
  usage: Usage;
}

export interface CoStormSnapshot extends SnapshotBase {
  mode: 'costorm';
  experts: Expert[];
  turns: Turn[];
  mindMap: MindMapNode | null;
  sources: Sources;
  report: Report | null;
}

export type StormPhase = 'perspectives' | 'research' | 'outline' | 'article' | 'polish' | 'done';

export interface DialogueTurn {
  question: string;
  answer: string;
  queries: string[];
}

export interface Article {
  markdown: string;
  sources: Sources;
  polished: boolean;
}

export interface StormSnapshot extends SnapshotBase {
  mode: 'storm';
  phase: StormPhase;
  perspectives: string[];
  research: { perspective: string; dialogue: DialogueTurn[] }[];
  liveDialogue: DialogueTurn[];
  outline: string | null;
  draftOutline: string | null;
  article: Article | null;
}

export type Snapshot = CoStormSnapshot | StormSnapshot;

export interface ServerEvent {
  seq: number;
  type: string;
  data: unknown;
}

export interface Progress {
  step: string;
  text: string;
}

export interface ProviderSummary {
  id: string;
  label: string;
  available: boolean;
  /** How to enable it, when it is not. */
  setup: string;
}

export interface Provider extends ProviderSummary {
  models: { id: string; name: string }[];
  /** Set when the live list failed and a fallback list is shown. */
  error: string | null;
}

export interface SearchProviderInfo {
  id: string;
  label: string;
  available: boolean;
  setup: string;
  /** E.g. "with your API key" or the SearXNG address. */
  detail: string;
}

export interface Health {
  providers: ProviderSummary[];
  search: SearchProviderInfo[];
  defaultSearch: string;
}

export interface Config {
  /** Default models, as `provider/model`. */
  strongModel: string;
  fastModel: string;
  /** Default search provider id. */
  search: string;
  costorm: { experts: number; resultsPerQuery: number };
  storm: { perspectives: number; questions: number; resultsPerQuery: number };
}

export const ACTIVE: Status[] = ['queued', 'running', 'stopping'];
