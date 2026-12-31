/**
 * Minimal HTTP gateway for the GeoLink AI service on Prisma Compute.
 *
 * Prisma Compute runs Services on Bun and ships no Python runtime, so the
 * Streamlit app in this repository cannot execute there. This server keeps the
 * deployment itself healthy: it serves the repository's README as its landing
 * page, reports the repository's own health probe, and returns a clear 503
 * response on every other route naming the Python entry point that must run
 * the real application once a Python runtime is available.
 *
 * Uses only node: built-ins so it runs the same under Node and Bun.
 * Listens on process.env.PORT on 0.0.0.0, as Prisma Compute requires.
 */

import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { join, normalize } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = fileURLToPath(new URL('.', import.meta.url));
const port = Number(process.env.PORT) || 3000;
const host = '0.0.0.0';

function sendText(res, status, body, contentType = 'text/plain; charset=utf-8') {
  res.writeHead(status, { 'Content-Type': contentType });
  res.end(body);
}

async function renderReadme() {
  const markdown = await readFile(join(repoRoot, 'README.md'), 'utf8');
  const { marked } = await import('marked');
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GeoLink AI</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 60rem; margin: 0 auto; padding: 2rem 1rem; line-height: 1.6; }
  pre { background: #f5f5f5; padding: 0.75rem; overflow-x: auto; }
  code { background: #f5f5f5; padding: 0.1rem 0.3rem; }
  blockquote { border-inline-start: 3px solid #ccc; margin: 0; padding-inline-start: 1rem; color: #555; }
  table { border-collapse: collapse; } th, td { border: 1px solid #ccc; padding: 0.3rem 0.6rem; }
</style>
</head>
<body>
${marked.parse(markdown, { async: false })}
</body>
</html>`;
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
  const path = url.pathname;

  // Health probe of this gateway process itself.
  if (req.method === 'GET' && (path === '/healthz' || path === '/_stcore/health')) {
    sendText(res, 200, 'ok');
    return;
  }

  // Landing page rendered from the repository README.
  if (req.method === 'GET' && (path === '/' || path === '/index.html')) {
    try {
      sendText(res, 200, await renderReadme(), 'text/html; charset=utf-8');
    } catch (error) {
      sendText(res, 500, `GeoLink AI gateway failed to render its landing page: ${error}`);
    }
    return;
  }

  // Everything else belongs to the Python application.
  sendText(
    res,
    503,
    '503 Service Unavailable: the GeoLink AI application is a Python (Streamlit) app, '
      + 'and no Python runtime is available in this environment.\n'
      + 'Entry point: python -m streamlit run app.py --server.address 0.0.0.0 --server.port <port>\n',
  );
});

server.listen(port, host, () => {
  console.log(`GeoLink AI gateway listening on http://${host}:${port}`);
});

// The Service's own folder is read-only on Compute; keep the process alive
// and let the platform stop it.
process.on('SIGTERM', () => server.close());
process.on('SIGINT', () => server.close());
