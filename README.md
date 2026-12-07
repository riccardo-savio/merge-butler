# MaRa

[![CI](https://github.com/riccardo-savio/merge-butler/actions/workflows/ci.yml/badge.svg)](https://github.com/riccardo-savio/merge-butler/actions/workflows/ci.yml)

Servizio locale (daemon + dashboard) che osserva le Merge Request di cui sono autore su
GitLab (gitlab.com o self-managed) e lancia sessioni headless di un agente di coding (Pi o Claude Code) per sistemare CI fallite e thread di
review. Specifica completa: [`SPEC.md`](./SPEC.md).

## Quickstart

```bash
cp .env.example .env      # imposta GITLAB_TOKEN (PAT personale, scope api / read_api)
make setup                # uv sync + pnpm install
make dev                  # alembic upgrade head, poi backend :8002 e frontend :3000
```

Dashboard: <http://localhost:3000> · API: <http://127.0.0.1:8002/docs>

## Driver dell'agente

MaRa lancia le sessioni con una CLI headless a scelta, impostata con `AGENT_DRIVER` nel `.env`:

- `pi` (**default**): [Pi](https://www.npmjs.com/package/@mariozechner/pi-coding-agent), con un
  modello su un server di inferenza compatibile OpenAI (vLLM, ...) o un provider di Pi.
- `claude`: Claude Code.

> **Chi usa Claude Code deve scrivere `AGENT_DRIVER=claude` nel proprio `.env`**: il default è
> cambiato in `pi`. Senza, il backend usa Pi e non parte nessuna sessione di Claude.

Il driver vale per i nuovi job; i job già creati finiscono con il driver con cui sono nati. Se la
CLI non è disponibile il servizio resta su ma non avvia sessioni, e la dashboard mostra il motivo
(`GET /api/agent/status`).

Pi supportato: **0.73.1** (richiede Node):

```bash
npm i -g @mariozechner/pi-coding-agent@0.73.1
```

| Variabile | Significato |
|---|---|
| `AGENT_DRIVER` | `pi` (default) o `claude`. |
| `CLAUDE_BIN`, `CLAUDE_MODEL` | Eseguibile di Claude Code; `--model` (vuoto = default della CLI). |
| `PI_BIN` | Eseguibile di Pi (default `pi`). |
| `PI_PROVIDER` | Nome del provider di Pi (predefinito o custom). |
| `PI_MODEL` | Id del modello. |
| `PI_BASE_URL` | Se impostato, MaRa definisce per job un provider custom con questo URL (`models.json`). |
| `PI_API` | API del provider custom (default `openai-completions`). |
| `PI_API_KEY_ENV` | **Nome** della variabile d'ambiente con la chiave (mai la chiave); va definita nell'ambiente di MaRa. Con `PI_BASE_URL` finisce in `models.json`; senza, in un `auth.json` per job per `PI_PROVIDER` (obbligatorio). Vuoto con `PI_BASE_URL`: server senza chiave. |
| `PI_THINKING` | Livello di thinking opzionale. |
| `PI_CONTEXT_WINDOW`, `PI_MAX_TOKENS` | Finestra di contesto e token massimi del modello custom (opzionali). |
| `PI_ENV_PASSTHROUGH` | Nomi di variabili d'ambiente, separati da virgola, inoltrati a Pi (mai quelle GitLab). |

Con `PI_OFFLINE=1` (impostato da MaRa) Pi non scarica `fd` e `rg`: devono essere nel `PATH`
perché funzionino i tool find e grep (`brew install fd ripgrep`).

Esempio con un server vLLM:

```bash
AGENT_DRIVER=pi
PI_PROVIDER=local
PI_MODEL=<id del modello>
PI_BASE_URL=https://<inference-server>/v1
PI_API_KEY_ENV=LLM_API_KEY      # e LLM_API_KEY=<chiave> nell'ambiente di MaRa
```

## Comandi

| Cosa | Comando |
|---|---|
| Setup | `make setup` |
| Dev (backend + frontend) | `make dev` |
| Migrazioni | `make migrate` / `make migration name="add_x"` |
| Test | `make test-backend`, `make test-frontend` |
| Tutto ciò che deve essere verde | `make check` |
| Sessione reale di prova (costa token) | `make smoke` / `make smoke DRIVER=pi EVENT=<id>` |
| Solo backend, senza reload (come il LaunchAgent) | `make start` |
| Avvio automatico al login (macOS) | `make install-agent` · `make agent-status` · `make uninstall-agent` |

## Endpoint (step 1)

| Endpoint | Descrizione |
|---|---|
| `GET /health` | Liveness locale (processo + DB). Non chiama GitLab. |
| `GET /api/gitlab/status` | Health check GitLab via `/version` e `/user`. Sempre 200, errori nel body. |
| `GET /api/merge-requests` | Le mie MR aperte come le ha riconciliate il poller (dal DB, nessuna chiamata a GitLab). |

## Endpoint (step 2)

| Endpoint | Descrizione |
|---|---|
| `GET /api/repos` | Mappatura progetti GitLab ↔ cloni locali, con stato (`ok`, `unmapped`, `missing`, `unresolved`, `disabled`). |
| `POST /api/repos/scan` | Riscansiona `REPO_ROOTS` (anche all'avvio del backend). |
| `PATCH /api/repos/{id}` | Override: `local_path`, `enabled`, `autonomy_level`, `test_command`, `lint_command`, `denied_paths`. `null` = torna al default. |

## Endpoint (step 3)

Il poller (3 loop asyncio: todo ogni 60 s, reconcile MR ogni 5 min, pipeline dei branch senza MR
ogni 5 min) registra eventi deduplicati per fingerprint. Nessuna azione su GitLab: solo osservazione.

| Endpoint | Descrizione |
|---|---|
| `GET /api/events?open=true&kind=…&limit=…` | Eventi (`ci_failed`, `branch_ci_failed`, `review_threads`, `conflict`), più recenti prima. |
| `GET /api/poller/status` | Stato dei 3 loop: ultimo giro, errori, riepilogo. |
| `POST /api/poller/run` | Esegue subito reconcile, pipeline di branch e todo. |

## Triage CI (step 4)

Un quarto loop (ogni 60 s) analizza ogni evento `ci_failed`/`branch_ci_failed` aperto: job falliti
(anche delle pipeline figlie, fino a profondità 2), decisione per `failure_reason`, estratto del log
per i `script_failure`. **Unica azione su GitLab**: retry, una sola volta, dei job falliti per cause
infrastrutturali.

| Endpoint | Descrizione |
|---|---|
| `GET /api/events/{id}` | Evento con i job falliti, la decisione del triage e l'estratto del log. |

## Worktree (step 5)

Ogni job lavora in `<repo>/.worktrees/<mr-iid-job | branch-slug-job>`: un clone locale (non un
`git worktree`, dove gli hook che montano `.git/...` non funzionano), detached sull'head remoto.
Per i repo dove gli hook git locali falliscono su problemi già presenti, in `/repos` si può attivare "salta hook
git locali": le sessioni dell'agente non eseguono gli hook (la CI su GitLab resta il controllo).
`.worktrees/` e `.mr-autofix/` sono aggiunti a `.git/info/exclude` del repo (mai al `.gitignore`).
Pulizia ogni ora: job chiusi → rimossi; `needs_human` → conservati `WORKTREE_TTL_DAYS`; orfani → solo a mano.

| Endpoint | Descrizione |
|---|---|
| `GET /api/worktrees` | Worktree di tutti i repo mappati con lo stato del job. |
| `POST /api/worktrees/cleanup` | Pulizia immediata. |
| `DELETE /api/worktrees/{repo_id}/{name}` | Rimozione manuale (rifiutata se il job è attivo). |

## Hooks e policy (step 6)

Ogni sessione agente avrà hook `PreToolUse`/`PostToolUse`/`Stop` generati in `run/jobs/<job_id>/`
(fuori dal worktree; con `claude` passati a `--settings`, con Pi caricati da un'estensione) che chiamano gli endpoint locali con un token
per job. La policy (`backend/app/hooks/policy.py`) approva o blocca: niente push, niente GitLab,
niente credenziali, niente scritture fuori dal worktree, `.gitlab-ci.yml` mai modificabile.

| Endpoint | Descrizione |
|---|---|
| `GET /hooks/health` | Probe (solo da 127.0.0.1). |
| `POST /hooks/pre-tool-use` | Decisione approve/block (token richiesto). |
| `POST /hooks/post-tool-use` · `POST /hooks/stop` | Audit e fine sessione. |

## Sessioni agente (step 7)

Il planner (ogni `PLANNER_POLL_SECONDS`) trasforma in job gli eventi CI con triage "da correggere"
(`script_failure`) su repo con clone e autonomia diversa da `observe`. L'orchestratore (al massimo
`MAX_PARALLEL_SESSIONS` insieme) crea il worktree, installa e verifica gli hook, lancia
la CLI del driver (`pi` o `claude -p`; prompt `backend/app/prompts/ci_failed.md` su stdin, log CI in `<untrusted_input>`),
registra lo stream e valida `.mr-autofix/result.json`. I commit portano il trailer
`Co-Authored-By: <agente> <modello>`.

## Verifica e publish (step 8)

Dopo la sessione l'orchestratore controlla i commit (discendenza, niente merge, niente file vietati,
diff entro `MAX_DIFF_LINES`/`MAX_FILES`) e riesegue il `test_command` del repo; test rossi → un solo
retry nella stessa sessione, poi `needs_human`. Poi applica l'autonomia del repo: `propose` →
`waiting_approval` (pulsanti **Approva e push** / **Scarta**), `push`/`full` → push immediato
(mai force, mai su branch protetti, MR e remote ricontrollati subito prima). `full` marca anche i
todo come fatti. Dopo ogni push su una MR la review viene richiesta di nuovo ai reviewer che
l'avevano già fatta (`REREQUEST_REVIEW`, GraphQL `mergeRequestReviewerRereview`).

| Endpoint | Descrizione |
|---|---|
| `GET /api/jobs?active=…` | Job, più recenti prima. |
| `POST /api/jobs` `{event_id}` | Avvio manuale per un evento pronto (ignora il kill switch). |
| `GET /api/jobs/{id}` | Dettaglio: esito, `result.json`, commit e avvisi, azioni bloccate dalla policy. |
| `GET /api/jobs/{id}/events?after=…` | Stream della sessione (polling incrementale). |
| `GET /api/jobs/{id}/diff` | Diff dei commit dell'agente, letto dal worktree. |
| `POST /api/jobs/{id}/cancel` | Annulla un job in coda o in esecuzione. |
| `POST /api/jobs/{id}/approve` | Approve & Push di una proposta (stessi controlli del push automatico). |
| `POST /api/jobs/{id}/discard` | Scarta una proposta (job annullato, worktree rimosso). |
| `POST /api/jobs/{id}/allow-approval` | Consenti approvazione: un job fermato solo dal limite sul diff passa a `waiting_approval`. |
| `GET /api/agent/status` · `PUT /api/agent/paused` | Stato delle sessioni e kill switch. |

`make smoke EVENT=<id>` (opzionale `DRIVER=pi|claude`) usa la CLI reale attraverso il backend in esecuzione, solo su un repo in
`propose`, e segue la sessione nel terminale.

## Thread di review (step 9)

Un job per MR gestisce tutti i thread attivi di autori fidati: l'agente classifica ogni thread
(`code_change`, `answer_only`, `disagree`, `needs_human`), committa le modifiche e scrive le risposte
in `result.json`. L'orchestratore le salva come bozze e, in `push`/`full`, pubblica dopo il push le
`code_change` e le `answer_only` (senza prefisso, con il marker invisibile `<!-- mr-autofix -->`).
`disagree` e `needs_human` restano bozze da rivedere nella pagina del job. I thread non vengono mai
risolti dal bot.

| Endpoint | Descrizione |
|---|---|
| `PATCH /api/jobs/{id}/threads/{thread_id}` | Modifica una bozza di risposta. |
| `POST /api/jobs/{id}/threads/{thread_id}/publish` | Pubblica una bozza nel suo thread. |
| `POST /api/jobs/{id}/threads/{thread_id}/discard` | Scarta una bozza. |

## Guardrail (step 10)

Gli eventi pronti della stessa MR (CI e thread) diventano un solo job con un unico prompt. Il
planner si ferma con il kill switch, nelle `QUIET_HOURS`, oltre `MAX_JOBS_PER_MR_PER_DAY` job in
24 h e dopo 2 correzioni CI consecutive non bastate (catena dei push di MaRa, interrotta da
un commit umano). Gli eventi trattenuti compaiono in **Da gestire** con **Sblocca e avvia**.

## Ripresa e avvio al login (step 11)

Al riavvio del backend: le sessioni dell'agente rimaste vive vengono fermate, i job interrotti
ripianificati una volta, e quelli già pushati completano la pubblicazione senza duplicati.
`make install-agent` installa un LaunchAgent (`~/Library/LaunchAgents/io.github.riccardo-savio.mr-autofix.plist`)
che avvia `make start` al login; va usato **al posto** di `make dev` (stessa porta), il frontend si
avvia a parte con `make frontend`.

## Conflitti (step 12, opzionale)

Con `ENABLE_CONFLICT_FIX=true` una MR in conflitto con il branch di destinazione diventa un job:
l'agente fa `git merge --no-ff origin/<target>` (mai rebase o force), risolve i conflitti, esegue i
test e committa il merge. L'orchestratore verifica che il target sia davvero unito e misura solo
la risoluzione (`git show --remerge-diff`), non ciò che arriva dal target; poi pusha come sempre.
`git merge` è consentito dalla policy solo in questo flusso.

## Permessi del token (fine-grained)

| Sezione | Permesso | Uso |
|---|---|---|
| Instance | Metadata: Read | `/version` |
| User | User: Read, Merge Request: Read | `/user`, elenco delle mie MR |
| User | Todo: Read, Update | todo pendenti (`mark_as_done` dallo step 8) |
| Group/project | Project: Read | risoluzione dei cloni senza MR |
| Group/project | Merge Request: Read, Update | MR, discussioni (risposte dallo step 9) |
| Group/project | Pipeline: Read, Update | pipeline e pipeline figlie |
| Group/project | Job: Read, Update | log dei job, retry dei job infrastrutturali |
| Group/project | Branch: Read, Protected Branch: Read | head dei branch, branch protetti |
| Group/project | Member: Read | autori fidati |

## Licenza

[MIT](./LICENSE)
