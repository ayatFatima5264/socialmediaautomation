import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import react from '@vitejs/plugin-react'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const frontendRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')

const vite = await createServer({
  configFile: false,
  root: frontendRoot,
  cacheDir: resolve(frontendRoot, 'node_modules/.vite-ui-test'),
  plugins: [react()],
  appType: 'custom',
  logLevel: 'error',
  optimizeDeps: { disabled: true, noDiscovery: true, entries: [], include: [] },
  server: { middlewareMode: true, fs: { allow: [frontendRoot] } },
  ssr: { optimizeDeps: { disabled: true, noDiscovery: true, include: [] } },
})

after(async () => vite.close())

test('agent first-use view carries Xelobot identity and helpful prompts', async () => {
  const { default: AgentPanel } = await vite.ssrLoadModule('/src/components/agent/AgentPanel.jsx')
  const markup = renderToStaticMarkup(React.createElement(AgentPanel, { module: 'general' }))

  assert.match(markup, /Hi, I’m Xelobot/)
  assert.match(markup, /What needs my attention this week\?/)
  assert.match(markup, /Plan three posts for my business this week/)
  assert.match(markup, /Draft a launch post for every connected platform/)
  assert.match(markup, /ask before I publish/)
  assert.match(markup, /alt="Xelobot"/)
})
