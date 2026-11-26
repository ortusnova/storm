import { Alert, Box } from '@mui/material';
import type { Health } from '../../shared/types.ts';

export default function HealthBanner({ health }: { health: Health | null }) {
  if (!health) return null;
  const problems = [];
  if (!health.providers.some((p) => p.available)) {
    problems.push(
      <Alert key="providers" severity="warning">
        No model provider is set up. Run <code>./storm login</code> to use your Claude subscription, or set{' '}
        <code>ANTHROPIC_API_KEY</code> or <code>OPENAI_API_KEY</code> before starting the server.
      </Alert>,
    );
  }
  const search = health.search.find((s) => s.id === health.defaultSearch);
  if (search && !search.available) {
    problems.push(
      <Alert key="search" severity="warning">
        {search.label}, the default search, is not available. {search.setup}
      </Alert>,
    );
  }
  if (!problems.length) return null;
  return <Box sx={{ display: 'grid', gap: 1, mb: 2 }}>{problems}</Box>;
}
