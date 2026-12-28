# RAGOptima frontend

Setup, commands, screen→endpoint map, CSP/a11y notes and API gaps: see [`../docs/FRONTEND.md`](../docs/FRONTEND.md).

```bash
npm ci && cp .env.example .env.local && npm run dev
npm run verify          # lint + typecheck + unit tests + production build
npx playwright test     # mocked-backend e2e, desktop 1280 + 320px
```
