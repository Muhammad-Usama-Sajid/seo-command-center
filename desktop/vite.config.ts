import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// `npm run build` writes straight into the Python package so `seo ui` can serve it.
// `npm run dev` proxies /api to a running `seo ui --port 8765 --no-open`.
export default defineConfig({
  plugins: [react()],
  build: { outDir: '../engine/scc/ui', emptyOutDir: true, sourcemap: false },
  server: { port: 5173, proxy: { '/api': 'http://127.0.0.1:8765' } },
});
