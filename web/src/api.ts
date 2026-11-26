import { useCallback, useEffect, useReducer, useState } from 'react';
import { initialState, reduce, type SessionState } from '../shared/reducer.ts';
import type {
  Config,
  Health,
  Job,
  Mode,
  Provider,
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

export async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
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

export const api = {
  sessions: () => request<SessionSummary[]>('GET', '/sessions'),
  session: (id: string) => request<Snapshot>('GET', `/sessions/${id}`),
  create: (mode: Mode, topic: string, options: Record<string, unknown>) =>
    request<SessionSummary>('POST', '/sessions', { mode, topic, options }),
  remove: (id: string) => request<void>('DELETE', `/sessions/${id}`),
  step: (id: string) => request<Job>('POST', `/sessions/${id}/step`),
  message: (id: string, text: string) => request<Job>('POST', `/sessions/${id}/messages`, { text }),
  autoplay: (id: string, turns: number) => request<Job>('POST', `/sessions/${id}/autoplay`, { turns }),
  report: (id: string) => request<Job>('POST', `/sessions/${id}/report`),
  resume: (id: string) => request<Job>('POST', `/sessions/${id}/resume`),
  stop: (id: string) => request<{ stopping: boolean }>('POST', `/sessions/${id}/stop`),
  oldReport: (id: string, atTurn: number) =>
    request<{ markdown: string; atTurn: number }>('GET', `/sessions/${id}/reports/${atTurn}`),
  health: () => request<Health>('GET', '/health'),
  config: () => request<Config>('GET', '/config'),
  providers: () => request<Provider[]>('GET', '/providers'),
  searchProviders: () => request<SearchProviderInfo[]>('GET', '/search-providers'),
};

export const reportUrl = (id: string) => `/api/sessions/${id}/report.md`;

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
    api
      .session(id)
      .then((snapshot) => {
        if (cancelled) return;
        setError(null);
        dispatch({ kind: 'init', snapshot });
        source = new EventSource(`/api/sessions/${id}/events?after=${snapshot.seq}`);
        source.onopen = () => setConnected(true);
        source.onerror = () => setConnected(false);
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
      source?.close();
    };
  }, [id, generation]);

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
    api
      .sessions()
      .then(setSessions)
      .catch((e: Error) => setError(e.message));
    const source = new EventSource('/api/events');
    source.addEventListener('session', (e) => {
      const summary = JSON.parse((e as MessageEvent<string>).data) as SessionSummary;
      setSessions((list) => {
        const rest = (list ?? []).filter((s) => s.id !== summary.id);
        return [summary, ...rest];
      });
      if (!summary.job) setProgress((p) => ({ ...p, [summary.id]: '' }));
    });
    source.addEventListener('progress', (e) => {
      const { id, text } = JSON.parse((e as MessageEvent<string>).data) as { id: string; text: string };
      setProgress((p) => ({ ...p, [id]: text }));
    });
    source.addEventListener('deleted', (e) => {
      const { id } = JSON.parse((e as MessageEvent<string>).data) as { id: string };
      setSessions((list) => (list ?? []).filter((s) => s.id !== id));
    });
    return () => source.close();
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
