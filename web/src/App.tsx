import AppShell from './components/AppShell.tsx';
import NewSessionPage from './components/NewSessionPage.tsx';
import SessionPage from './components/SessionPage.tsx';
import { useRoute } from './route.ts';

export default function App() {
  const route = useRoute();
  if (route.page === 'session') {
    return (
      <AppShell active={route.id}>
        <SessionPage key={route.id} id={route.id} />
      </AppShell>
    );
  }
  return (
    <AppShell active="new">
      <NewSessionPage />
    </AppShell>
  );
}
