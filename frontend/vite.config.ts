import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The stylesheet goes after the wait sign (22.12.2026): the sign is painted without waiting for it.
// The app itself still waits: a module script runs only when the styles before the end of the page are in.
const stylesLast = {
  name: 'styles-last',
  transformIndexHtml: {
    order: 'post' as const,
    handler: (html: string) => {
      const links: string[] = [];
      const rest = html.replace(/\s*<link rel="stylesheet"[^>]*>/g, link => { links.push(link.trim()); return ''; });
      return rest.replace('</body>', () => links.join('\n') + '\n</body>');
    },
  },
};

export default defineConfig({
  plugins: [react(), stylesLast],
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
});
