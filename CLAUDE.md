# CLAUDE.md

La specifica è in [`SPEC.md`](./SPEC.md): leggila prima di scrivere codice e non modificarla
senza conferma. Stack e convenzioni sono nella sezione "Stack" dello SPEC.

## Modo di lavorare

- Uno step della roadmap alla volta; a fine step fermati e chiedi conferma prima del successivo.
- Le "Decisioni aperte" dello SPEC vanno confermate prima dello step indicato.
- `make check` deve essere verde prima di dichiarare uno step completo.
- Nei test mai chiamare la CLI `claude` reale né un GitLab reale: GitLab si mocka con `respx`
  (fixture in `backend/tests/fixtures/gitlab/`, builder in `backend/tests/factories.py`); al posto
  di `claude` c'è lo script finto di `backend/tests/fake_claude.py` (`CLAUDE_BIN`), e al posto di
  `pi` quello di `backend/tests/fake_pi.py` (`PI_BIN`). La CLI reale solo a mano con
  `make smoke DRIVER=pi|claude`, su un repo in `propose`.
- I test git usano repo veri in `tmp_path` con un remote bare locale; `conftest.py` isola HOME
  dalla config git globale (es. un `core.hooksPath` globale).

## Layout

- `backend/app/gitlab/` client REST su `httpx` (semaforo 4, backoff, paginazione `Link`).
- `backend/app/db/` modelli SQLAlchemy dello schema SPEC; migrazioni in `backend/alembic/`.
  `tests/test_migrations.py` verifica che la migrazione coincida con i modelli.
- `backend/app/api/` router sottili; la logica sta nei moduli di dominio.
- `backend/app/agent/` planner, orchestratore, spawn della CLI dell'agente (driver `pi`/`claude`), parsing dello stream,
  `result.json`; prompt versionati in `backend/app/prompts/*.md`.
- `frontend/` Next.js 14 App Router, shadcn/ui, `swr`. Tipi API in `frontend/lib/types.ts`.

## Stato

- [x] Step 1 — Skeleton (FastAPI, Next.js, schema DB + Alembic, client GitLab, lista MR)
- [x] Step 2 — Repo discovery e mapping (F1), UI `/repos`
- [x] Step 3 — Poller todos + reconcile + pipeline di branch senza MR, event store (F2)
- [x] Step 4 — Triage CI e retry job infrastrutturali (F3.1-4)
- [x] Step 5 — Worktree manager
- [x] Step 6 — Hooks e policy (F6)
- [x] Step 7 — Sessione agente CI (F3.5-6, F5)
- [x] Step 8 — Verifica e publish (F7)
- [x] Step 9 — Thread di review (F4)
- [x] Step 10 — Guardrail (F8)
- [x] Step 11 — Resume/recovery e LaunchAgent
- [x] Step 12 — (opzionale) Conflitti
- [ ] Step 13 — Driver agnostico e Pi (manca lo smoke reale con Pi)
