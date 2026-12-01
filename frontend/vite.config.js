import {fileURLToPath, URL} from 'node:url';
import {defineConfig} from 'vite';
import vue from '@vitejs/plugin-vue';

export default defineConfig({
  base: '/',
  plugins: [vue()],
  server: {
    proxy: {
      '/api': {target: 'http://127.0.0.1:8765', changeOrigin: true},
      '/runs': {target: 'http://127.0.0.1:8765', changeOrigin: true},
      '/templates': {target: 'http://127.0.0.1:8765', changeOrigin: true},
    },
  },
  build: {
    outDir: fileURLToPath(new URL('../src/agent_harness/web/dist', import.meta.url)),
    emptyOutDir: true,
  },
});
