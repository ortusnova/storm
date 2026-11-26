import { Alert, Box, CircularProgress, LinearProgress } from '@mui/material';
import { useEffect, useState } from 'react';
import { useNetwork } from '../api.ts';

/** True once `value` has been true for `ms`, so that quick requests do not flash a spinner. */
function useAfter(value: boolean, ms: number): boolean {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    if (!value) {
      setShown(false);
      return;
    }
    const timer = window.setTimeout(() => setShown(true), ms);
    return () => window.clearTimeout(timer);
  }, [value, ms]);
  return shown;
}

/** A progress bar along the top while requests are slow, and a notice while the server is not answering. */
export default function NetworkStatus() {
  const { pending, waiting } = useNetwork();
  const slow = useAfter(pending > 0, 300);
  return (
    <>
      {slow && (
        <LinearProgress
          aria-label="Waiting for the server"
          sx={{ position: 'fixed', top: 0, left: 0, right: 0, height: 3, zIndex: (t) => t.zIndex.snackbar }}
        />
      )}
      {waiting && (
        <Box
          sx={{
            position: 'fixed',
            top: 12,
            left: '50%',
            transform: 'translateX(-50%)',
            zIndex: (t) => t.zIndex.snackbar,
            maxWidth: 'calc(100vw - 24px)',
          }}
        >
          <Alert severity="warning" icon={<CircularProgress size={18} color="inherit" />} variant="filled">
            Waiting for the server… it may be starting or restarting. Trying again.
          </Alert>
        </Box>
      )}
    </>
  );
}
