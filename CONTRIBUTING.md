# Contributing

## Development checks

Before opening a pull request, run:

```bash
test -f .env || cp .env.example .env
python3 -m unittest discover -s tests -t .
npx vitest run
npx tsc --noEmit
npm run build
```

Use Node.js 22 and Python 3.12+. PostgreSQL 16 is expected for integration work.

## Rules

- Do not commit secrets, real `.env` files, SSH keys, tokens or production dumps.
- Keep API changes documented in `docs/` and `README.md`.
- Add behavioural or contract tests for changes in `app/`, `lib/` and `scripts/`.
- Run migrations against a dump-restored database; migrations are not a baseline schema.
- Releases are created manually from `main`; do not add release triggers to normal commits.
