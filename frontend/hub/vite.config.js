import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const rootDir = path.dirname(fileURLToPath(import.meta.url))

// `vite build` refuses to run unless these are absolute http(s) URLs. Vite
// compiles each value into the bundle, and src/ falls back to http://localhost:*
// when one is unset, so a missing value would ship a bundle that points
// users at localhost (src/lib/api.js, src/context/AuthProvider.jsx).
const REQUIRED_BUILD_ENV = ['VITE_API_URL', 'VITE_LEARN_URL']

// Cloudflare sets CF_PAGES=1 in Pages builds and WORKERS_CI=1 in Workers
// Builds; local and Docker builds set neither, so their localhost .env still
// builds. CI alone is not enough: every CI runner sets it.
function isCloudflareBuild() {
  return [process.env.CF_PAGES, process.env.WORKERS_CI].some((flag) => flag === '1' || flag === 'true')
}

function isLoopbackHost(hostname) {
  return (
    hostname === 'localhost' ||
    hostname.endsWith('.localhost') ||
    hostname === '0.0.0.0' ||
    hostname === '[::1]' ||
    hostname === '[::]' ||
    /^127\.\d+\.\d+\.\d+$/.test(hostname)
  )
}

function validateBuildEnv(mode) {
  // The values Vite will inline: .env, .env.local, .env.[mode] and
  // .env.[mode].local from the project root, overridden by VITE_* variables
  // in the process environment (how Cloudflare supplies them).
  const env = loadEnv(mode, process.cwd(), 'VITE_')
  const cloudflare = isCloudflareBuild()
  const problems = []

  for (const name of REQUIRED_BUILD_ENV) {
    const value = env[name]
    if (value === undefined || value.trim() === '') {
      problems.push(`${name} is missing or empty`)
      continue
    }
    if (value !== value.trim()) {
      problems.push(`${name} has leading or trailing whitespace: ${JSON.stringify(value)}`)
      continue
    }
    let url = null
    try {
      url = new URL(value)
    } catch {
      // Reported below.
    }
    if (!url || (url.protocol !== 'http:' && url.protocol !== 'https:')) {
      problems.push(`${name} must be an absolute http(s) URL, got ${JSON.stringify(value)}`)
    } else if (cloudflare && isLoopbackHost(url.hostname)) {
      problems.push(`${name} points at ${url.hostname}, which a Cloudflare build must not ship: ${value}`)
    }
  }

  if (problems.length > 0) {
    const error = new Error(
      [
        'Refusing to build Hub: required build environment is missing or invalid.',
        ...problems.map((problem) => `  - ${problem}`),
        'Local and Docker builds read frontend/hub/.env (copy .env.example).',
        "Cloudflare builds read the Cloudflare project's environment variables.",
      ].join('\n'),
    )
    // Vite prints error.stack; the trace into this file adds nothing.
    error.stack = error.message
    throw error
  }
}

// https://vite.dev/config/
export default defineConfig(({ command, mode }) => {
  if (command === 'build') validateBuildEnv(mode)

  return {
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: {
        '@': path.resolve(rootDir, './src'),
      },
    },
    server: {
      port: 3000,
    },
  }
})
