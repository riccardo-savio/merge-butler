## Compito: conflitti con il branch di destinazione

La merge request non è più integrabile: `{{source_branch}}` è in conflitto con `{{target_branch}}` (head di destinazione noto all'orchestratore: `{{target_sha}}`). Il ref `origin/{{target_branch}}` nel worktree è già aggiornato: non fare `fetch`.

### Cosa fare

1. Unisci la destinazione nel branch con un merge (mai rebase, mai squash, mai riscrittura della history):
   `git merge --no-ff origin/{{target_branch}}`
2. Risolvi ogni conflitto mantenendo l'intento di **entrambe** le parti: le modifiche della MR e quelle arrivate su `{{target_branch}}`. Leggi i commit coinvolti (`git log`, `git diff`) prima di scegliere.
3. Se la risoluzione non è chiara (scelte incompatibili, logica di business da decidere), annulla con `git merge --abort`, non committare nulla e chiudi con `needs_human` spiegando quali file e perché.
4. Esegui test e lint pertinenti sul risultato del merge.
5. Completa il merge **sempre** con questo messaggio (non quello proposto da git, che nel worktree detached direbbe "into HEAD"):
   `git commit -m "chore(merge): merge {{target_branch}} into {{source_branch}}" -m "<riga vuota e trailer Co-Authored-By descritto nelle regole>"`
   Nel corpo puoi elencare in breve i file in conflitto e come li hai risolti.

Se dopo il merge servono piccole correzioni (codice che non compila più con le novità della destinazione), fanne un commit separato dopo il merge.
Il merge commit è l'unico merge ammesso; la dimensione viene misurata solo sulla tua risoluzione dei conflitti, non su ciò che arriva da `{{target_branch}}`.
