// The JSON the server sends (storm_server/serialize.py and the session classes).

export type Mode = 'costorm' | 'storm' | 'product_hunt';
export type DomainMode = 'auto' | 'local_physical' | 'ecommerce' | 'hybrid';
export type HuntStage = 'discover' | 'source';
export type StartStage = 'auto' | HuntStage;
export type ProductStatus = 'candidate' | 'shortlisted' | 'eliminated';

/** What the finished document looks like: the cited text as written, or the same content as visuals. */
export type OutputStyle = 'article' | 'visual';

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
  outputStyle: OutputStyle;
  /** Some page of this session is live on the internet. */
  published: boolean;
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
  /** The latest report as visuals, once made. */
  visual: Visual | null;
  publication: Publication | null;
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

export type StormPhase = 'perspectives' | 'research' | 'outline' | 'article' | 'polish' | 'visual' | 'done';

export interface DialogueTurn {
  question: string;
  answer: string;
  queries: string[];
}

export interface Article {
  markdown: string;
  sources: Sources;
  polished: boolean;
  /** The article as visuals, once made. */
  visual: Visual | null;
  publication: Publication | null;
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

// --------------------------------------------------------------------------- visual output
//
// A document (article or report) re-expressed as blocks, one per subsection, each in the
// format that fits its content. The server validates and normalizes every block, so the
// shapes below can be relied on: lists are always present, citations are numbers that
// exist in the document's sources, text fields are short plain text (no markdown).

/** Source numbers, as in the document's `sources`. */
export type Cites = number[];

export interface LeadData {
  /** One sentence. */
  answer: string;
  takeaways: { text: string; cites: Cites }[];
}
export interface FlowchartData {
  /** In order; a `decision` step is a question that branches. */
  steps: { title: string; text: string; cites: Cites; decision: boolean }[];
}
export interface TreeData {
  root: string;
  branches: { label: string; children: { label: string; note: string; cites: Cites }[] }[];
}
export interface ConceptMapData {
  nodes: { id: string; label: string }[];
  /** `from` and `to` are node ids; `cite` is 0 when the edge has none. */
  edges: { from: string; to: string; label: string; cite: number }[];
}
export interface ComparisonData {
  columns: string[];
  rows: { label: string; cells: string[]; cites: Cites }[];
}
export interface EvidenceData {
  findings: {
    title: string;
    series: { label: string; value: number; unit: string }[];
    note: string;
    /** 0 when none. */
    cite: number;
    /** Every number was found in the cited source's stored passages. */
    verified: boolean;
  }[];
}
export interface BulletsData {
  items: { title: string; text: string; cites: Cites }[];
}
export interface HubData {
  center: string;
  spokes: { label: string; text: string; cites: Cites }[];
}
export interface CalloutData {
  kind: 'caution' | 'open_question' | 'key_point';
  title: string;
  text: string;
  cites: Cites;
}
/** The subsection as written; used when it has no better visual. */
export type TextData = Record<string, never>;

export interface FormatData {
  lead: LeadData;
  flowchart: FlowchartData;
  tree: TreeData;
  concept_map: ConceptMapData;
  comparison: ComparisonData;
  evidence: EvidenceData;
  bullets: BulletsData;
  hub: HubData;
  callout: CalloutData;
  text: TextData;
}

export type VisualFormat = keyof FormatData;

export type VisualBlock = {
  [F in VisualFormat]: {
    id: number;
    /** The subsection's title; "Introduction" for the text before a section's first subsection. */
    subsection: string;
    format: F;
    /** One sentence on why this format fits this content. */
    why: string;
    data: FormatData[F];
    /** The subsection's own text as markdown, with [n] citations. */
    original: string;
  };
}[VisualFormat];

export interface VisualSection {
  title: string;
  /** One sentence. */
  gist: string;
  blocks: VisualBlock[];
}

export interface Visual {
  id: number;
  created: string;
  /** The model's short title for the document; null for a visual made before it asked for one. */
  title: string | null;
  /** `provider/model` that made it. */
  model: string;
  sections: VisualSection[];
}

/** A visual version published as a page on Cloudflare Pages. */
export interface Publication {
  url: string;
  title: string;
  showQuestion: boolean;
  published: string;
  updated: string;
  /** The visual version has been drawn again since the page was published. */
  outdated: boolean;
}

export interface PublishingStatus {
  configured: boolean;
  project: string | null;
  customDomain: string | null;
  /** How to set it up, when it is not. */
  setup: string;
}

export interface PhSpec {
  stage: HuntStage;
  domainMode: DomainMode;
  category: string;
  constraints: Record<string, unknown>;
  specColumns: string[];
  geoAnchor: string | null;
  geoLat: number | null;
  geoLng: number | null;
  radiusMiles: number | null;
}

export interface PhProduct {
  id: number;
  brand: string;
  modelName: string;
  modelNumber: string | null;
  mpn: string | null;
  upcEan: string | null;
  category: string | null;
  msrp: number | null;
  currency: string;
  specs: Record<string, unknown>;
  specUrl: string | null;
  summary: string | null;
  status: ProductStatus;
  userNotes: string | null;
  pros: string[];
  cons: string[];
  sourcedAt: string | null;
  listingCount: number;
  bestPrice: number | null;
}

export interface PhVendor {
  id: number;
  name: string;
  vendorType: string;
  website: string | null;
  phone: string | null;
  address: string | null;
  city: string | null;
  state: string | null;
  lat: number | null;
  lng: number | null;
  rating: number | null;
  reviewCount: number | null;
}

export interface PhListing {
  id: number;
  productId: number | null;
  productName: string | null;
  vendorId: number | null;
  vendorName: string | null;
  vendorLocation: string | null;
  rawTitle: string;
  url: string;
  listedPrice: number | null;
  priceType: string;
  shippingCost: number | null;
  landedPrice: number | null;
  currency: string;
  moq: number | null;
  stockStatus: string;
  condition: string;
  fulfillment: string | null;
  distanceMiles: number | null;
  vinOrSku: string | null;
  specs: Record<string, unknown>;
  extractionMethod: string;
  notes: string | null;
  scrapedAt: string;
}

export interface ProductHuntReport {
  markdown: string;
  atTurn: number | null;
  created: string | null;
  publication: Publication | null;
}

export interface ProductHuntSnapshot extends SnapshotBase {
  mode: 'product_hunt';
  domainMode: DomainMode;
  spec: PhSpec | null;
  turns: Turn[];
  products: PhProduct[];
  vendors: PhVendor[];
  listings: PhListing[];
  sources: Sources;
  report: ProductHuntReport | null;
}

export type Snapshot = CoStormSnapshot | StormSnapshot | ProductHuntSnapshot;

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
  product_hunt: { resultsPerQuery: number; domainMode: DomainMode; startStage?: StartStage };
}

export const ACTIVE: Status[] = ['queued', 'running', 'stopping'];
