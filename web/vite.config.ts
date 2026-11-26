import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The built UI is served by the Python server (`./storm serve`).
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: '../storm_server/static',
    emptyOutDir: true,
    chunkSizeWarningLimit: 1500,
  },
  server: {
    port: 5174,
    proxy: {
      '/api': `http://127.0.0.1:${process.env.STORM_PORT ?? 8740}`,
    },
  },
});
