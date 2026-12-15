import path from 'path';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import basicSsl from '@vitejs/plugin-basic-ssl';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig(() => {
  return {
    server: {
      port: 3000,
      host: '127.0.0.1',
      proxy: {
        '/api': {
          target: 'http://localhost:4000',
          changeOrigin: true,
          timeout: 180000,
          proxyTimeout: 180000,
        },
        '/auth': {
          target: 'http://localhost:4000',
          changeOrigin: true,
        },
        '/media': {
          target: 'http://localhost:4000',
          changeOrigin: true,
        },
      },
    },
    plugins: [react(), tailwindcss(), basicSsl()],
    // No API keys are injected into the client bundle. All model calls go through the backend.
    resolve: {
      alias: {
        '@': path.resolve(__dirname, '.'),
        '@legacy': path.resolve(__dirname, 'src/legacy'),
      },
    },
  };
});
