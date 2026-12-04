import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath } from 'node:url';

// Match the backend's public browser origin. Only read the APP_URL setting;
// never inject server credentials into the frontend bundle.
export default defineConfig(({ command, mode }) => {
  const env = loadEnv(mode, fileURLToPath(new URL('../', import.meta.url)), 'APP_URL');
  const url = new URL(process.env.APP_URL?.trim() || env.APP_URL?.trim() || 'http://localhost:5173');
  if (command === 'serve' && (url.protocol !== 'http:' || !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname) || !url.port || url.pathname !== '/' || url.search || url.hash || url.username || url.password)) {
    throw new Error('For local Vite development set APP_URL to a loopback HTTP URL with a port, e.g. http://localhost:5173. Use the built UI for HTTPS deployments.');
  }
  return {
    plugins: [react()],
    server: {
      host: url.hostname.replace(/^\[|\]$/g, ''),
      port: Number(url.port || 5173),
      strictPort: true,
      proxy: { '/p': 'http://127.0.0.1:8000', '/health': 'http://127.0.0.1:8000' }
    }
  };
});
