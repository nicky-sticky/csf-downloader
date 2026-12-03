import { defineConfig } from 'vite'
import tailwindcss from '@tailwindcss/vite'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function htmlPartials() {
  return {
    name: 'html-partials',
    transformIndexHtml(html) {
      const actionMenuPath = path.resolve(__dirname, 'html/action-menu.html');
      if (fs.existsSync(actionMenuPath)) {
        const actionMenu = fs.readFileSync(actionMenuPath, 'utf-8');
        return html.replace(/<!--\s*#include:action-menu\s*-->/g, actionMenu);
      }
      return html;
    }
  };
}

export default defineConfig({
  plugins: [
    tailwindcss(),
    htmlPartials(),
  ],
  server: {
    host: '0.0.0.0',
    port: 8501,
    watch: {
       usePolling: true,
       interval: 500
    },
    proxy: {
      '/api': {
        target: 'http://csf-app:58101',
        changeOrigin: true
      }
    }
  }
})
