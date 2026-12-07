import { useCallback, useEffect, useReducer, useState, useSyncExternalStore } from 'react';
import { initialState, reduce, type SessionState } from '../shared/reducer.ts';
import type {
  Config,
  Health,
  Job,
  Mode,
  PhProduct,
  ProductStatus,
  Provider,
  PublishingStatus,
  SearchProviderInfo,
  ServerEvent,
  SessionSummary,
  Snapshot,
} from '../shared/types.ts';

export class ApiError extends Error {
  status: number;
  body: { detail?: string; job?: Job };
  constructor(status: number, body: { detail?: string; job?: Job }) {
    super(body.detail ?? `HTTP ${status}`);
    this.status = status;
    this.body = body;
  }
}

// --------------------------------------------------------------------------- waiting for the server

/** How many requests are in flight, and whether any is waiting for a server that is not answering. */
interface Network {
  pending: number;
  waiting: boolean;
}

let network: Network = { pending: 0, waiting: false };
let retrying = 0;
let inFlight = 0;
const listeners = new Set<() => void>();

function publish() {
  network = { pending: inFlight, waiting: retrying > 0 };
  listeners.forEach((listener) => listener());
}

export function useNetwork(): Network {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => network,
  );
}

/** The server takes about ten seconds to start, and a reload in dev takes as long again. */
const WAIT_FOR_SERVER_MS = 60_000;
const SERVER_DOWN = 'Cannot reach the server. It may be stopped or still starting.';

const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));

/**
 * A call to the API. While the server is not answering (connection refused, or the dev proxy's 502),
 * reads are retried for up to a minute instead of failing; `useNetwork` tells the page that it is waiting.
 * A write is only retried on a 502, which says the request never reached the server.
 */
export async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const isRead = method === 'GET' || method === 'DELETE';
  const started = Date.now();
  let delay = 400;
  let waited = false;
  inFlight += 1;
  publish();
  try {
    for (;;) {
      let res: Response | null = null;
      try {
        res = await fetch(`/api${path}`, {
          method,
          headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
          body: body === undefined ? undefined : JSON.stringify(body),
        });
      } catch {
        // No answer at all; for a write we cannot tell whether it arrived.
      }
      const down = res ? res.status === 502 || (isRead && (res.status === 503 || res.status === 504)) : isRead;
      if (res && !down) return await parse<T>(res);
      if (!down || Date.now() - started + delay > WAIT_FOR_SERVER_MS) {
        throw new ApiError(res?.status ?? 0, { detail: SERVER_DOWN });
      }
      if (!waited) {
        waited = true;
        retrying += 1;
        publish();
      }
      await sleep(delay);
      delay = Math.min(delay * 1.5, 3000);
    }
  } finally {
    if (waited) retrying -= 1;
    inFlight -= 1;
    publish();
  }
}

async function parse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let payload: { detail?: string } = {};
    try {
      payload = await res.json();
    } catch {
      payload = { detail: res.statusText };
    }
    throw new ApiError(res.status, payload);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** Runs an action and says which one is in flight, for the spinner on its button. */
export function useAction() {
  const [pending, setPending] = useState<string | null>(null);
  const run = useCallback(async <T,>(key: string, action: () => Promise<T>): Promise<T> => {
    setPending(key);
    try {
      return await action();
    } finally {
      setPending(null);
    }
  }, []);
  return { pending, run };
}

export const api = {
  sessions: () => request<SessionSummary[]>('GET', '/sessions'),
  session: (id: string) => request<Snapshot>('GET', `/sessions/${id}`),
  create: (mode: Mode, topic: string, options: Record<string, unknown>) =>
    request<SessionSummary>('POST', '/sessions', { mode, topic, options }),
  remove: (id: string) => request<void>('DELETE', `/sessions/${id}`),
  step: (id: string) => request<Job>('POST', `/sessions/${id}/step`),
  message: (id: string, text: string) => request<Job>('POST', `/sessions/${id}/messages`, { text }),
  updateProduct: (id: string, productId: number, patch: { status?: ProductStatus; userNotes?: string | null }) =>
    request<PhProduct>('PATCH', `/sessions/${id}/products/${productId}`, patch),
  sourceShortlist: (
    id: string,
    body?: { productIds?: number[]; refresh?: boolean; geoAnchor?: string | null; radiusMiles?: number | null },
  ) => request<Job>('POST', `/sessions/${id}/source`, body ?? {}),
  enrichSpecs: (id: string, body?: { productIds?: number[]; targetCoverage?: number }) =>
    request<Job>('POST', `/sessions/${id}/enrich`, body ?? {}),
  autoplay: (id: string, turns: number) => request<Job>('POST', `/sessions/${id}/autoplay`, { turns }),
  report: (id: string) => request<Job>('POST', `/sessions/${id}/report`),
  resume: (id: string) => request<Job>('POST', `/sessions/${id}/resume`),
  visual: (id: string) => request<Job>('POST', `/sessions/${id}/visual`),
  publishing: () => request<PublishingStatus>('GET', '/publishing'),
  publish: (id: string, title: string, showQuestion: boolean) =>
    request<Job>('POST', `/sessions/${id}/publish`, { title: title || null, showQuestion }),
  unpublish: (id: string) => request<Job>('DELETE', `/sessions/${id}/publish`),
  previewPage: async (id: string, title: string, showQuestion: boolean): Promise<string> => {
    const params = new URLSearchParams({ showQuestion: String(showQuestion) });
    if (title.trim()) params.set('title', title.trim());
    const res = await fetch(`/api/sessions/${id}/publish-preview?${params}`);
    if (!res.ok) throw new ApiError(res.status, (await res.json().catch(() => ({}))) as { detail?: string });
    return res.text();
  },
  stop: (id: string) => request<{ stopping: boolean }>('POST', `/sessions/${id}/stop`),
  oldReport: (id: string, atTurn: number) =>
    request<{ markdown: string; atTurn: number }>('GET', `/sessions/${id}/reports/${atTurn}`),
  health: () => request<Health>('GET', '/health'),
  config: () => request<Config>('GET', '/config'),
  providers: () => request<Provider[]>('GET', '/providers'),
  searchProviders: () => request<SearchProviderInfo[]>('GET', '/search-providers'),
};

export const reportUrl = (id: string) => `/api/sessions/${id}/report.md`;
export const odsExportUrl = (id: string) => `/api/sessions/${id}/export.ods`;
export const htmlExportUrl = (id: string, download = false) =>
  `/api/sessions/${id}/export.html${download ? '?download=true' : ''}`;

const SESSION_EVENTS = [
  'status',
  'warning',
  'job_end',
  'progress',
  'usage',
  'resync',
  'turn',
  'sources',
  'mindmap',
  'experts',
  'report',
  'storm.phase',
  'storm.perspectives',
  'storm.dialogue',
  'storm.research',
  'storm.outline',
  'storm.article',
  'hunt.data',
  'visual',
  'publication',
];

type Action = { kind: 'init'; snapshot: Snapshot } | { kind: 'event'; event: ServerEvent };

function sessionReducer(state: SessionState | null, action: Action): SessionState | null {
  if (action.kind === 'init') return initialState(action.snapshot);
  return state ? reduce(state, action.event) : state;
}

/** A session's snapshot, kept current by its event stream. */
export function useSession(id: string) {
  const [state, dispatch] = useReducer(sessionReducer, null);
  const [error, setError] = useState<string | null>(null);
  // Only a failed connection counts as disconnected, so the label does not flash on load.
  const [connected, setConnected] = useState(true);
  const [generation, setGeneration] = useState(0);
  const reload = useCallback(() => setGeneration((g) => g + 1), []);

  useEffect(() => {
    let source: EventSource | null = null;
    let cancelled = false;
    let retry: number | undefined;
    api
      .session(id)
      .then((snapshot) => {
        if (cancelled) return;
        setError(null);
        dispatch({ kind: 'init', snapshot });
        source = new EventSource(`/api/sessions/${id}/events?after=${snapshot.seq}`);
        source.onopen = () => setConnected(true);
        source.onerror = () => {
          setConnected(false);
          // A browser retries a dropped stream, but gives up on a bad answer such as the dev proxy's 502.
          if (source?.readyState === EventSource.CLOSED && !cancelled) {
            source.close();
            retry = window.setTimeout(reload, 2000);
          }
        };
        for (const type of SESSION_EVENTS) {
          source.addEventListener(type, (e) => {
            const message = e as MessageEvent<string>;
            dispatch({
              kind: 'event',
              event: { seq: Number(message.lastEventId), type, data: JSON.parse(message.data) },
            });
          });
        }
      })
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
      window.clearTimeout(retry);
      source?.close();
    };
  }, [id, generation, reload]);

  useEffect(() => {
    if (state?.stale) reload();
  }, [state?.stale, reload]);

  return { state, error, connected, reload };
}

/** The session list, kept current by the server-wide event stream. */
export function useSessionList() {
  const [sessions, setSessions] = useState<SessionSummary[] | null>(null);
  const [progress, setProgress] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let source: EventSource | null = null;
    let retry: number | undefined;
    let closed = false;
    let dropped = false;

    const load = () =>
      api
        .sessions()
        .then((list) => {
          setSessions(list);
          setError(null);
        })
        .catch((e: Error) => setError(e.message));

    const connect = () => {
      const stream = new EventSource('/api/events');
      source = stream;
      stream.onopen = () => {
        // Events were missed while it was down (a restarted server forgets them): read the list again.
        if (dropped) void load();
        dropped = false;
      };
      stream.onerror = () => {
        dropped = true;
        if (stream.readyState === EventSource.CLOSED && !closed) {
          stream.close();
          retry = window.setTimeout(connect, 2000);
        }
      };
      stream.addEventListener('session', (e) => {
        const summary = JSON.parse((e as MessageEvent<string>).data) as SessionSummary;
        setSessions((list) => {
          const rest = (list ?? []).filter((s) => s.id !== summary.id);
          return [summary, ...rest];
        });
        if (!summary.job) setProgress((p) => ({ ...p, [summary.id]: '' }));
      });
      stream.addEventListener('progress', (e) => {
        const { id, text } = JSON.parse((e as MessageEvent<string>).data) as { id: string; text: string };
        setProgress((p) => ({ ...p, [id]: text }));
      });
      stream.addEventListener('deleted', (e) => {
        const { id } = JSON.parse((e as MessageEvent<string>).data) as { id: string };
        setSessions((list) => (list ?? []).filter((s) => s.id !== id));
      });
    };

    void load();
    connect();
    return () => {
      closed = true;
      window.clearTimeout(retry);
      source?.close();
    };
  }, []);

  return { sessions, progress, error };
}

export function useHealth() {
  const [health, setHealth] = useState<Health | null>(null);
  useEffect(() => {
    const load = () => api.health().then(setHealth).catch(() => setHealth(null));
    load();
    const timer = window.setInterval(load, 30_000);
    return () => window.clearInterval(timer);
  }, []);
  return health;
}

export function useConfig() {
  const [config, setConfig] = useState<Config | null>(null);
  useEffect(() => {
    api.config().then(setConfig).catch(() => setConfig(null));
  }, []);
  return config;
}
