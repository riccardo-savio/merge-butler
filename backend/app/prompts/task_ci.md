## Compito: pipeline CI fallita

- Pipeline: {{pipeline_url}}
- Configurazione CI: `{{ci_config}}` (solo lettura)

### Job falliti

{{jobs}}

### Cosa fare

1. Leggi il log e individua la causa. Guarda il codice e la configurazione CI per capire cosa esegue il job.
2. Riproduci il problema in locale **se possibile**, con i test o il lint pertinenti. Se non è riproducibile (servizi o variabili disponibili solo in CI), ragiona sul log.
3. Correggi con la **modifica minima** necessaria.
4. Esegui i test e il lint pertinenti, poi committa (uno o pochi commit).

Se la causa **non è nel codice del repo** (segreti o variabili CI mancanti, servizio esterno giù, immagine CI rotta, quota, permessi, runner) non committare nulla per la CI: usa `not_fixable` e spiega perché nel `summary`.
{{retry_ci}}
Se serve una decisione umana (comportamento ambiguo, test che contraddicono il codice senza un chiaro motivo, modifiche oltre i limiti), usa `needs_human`.
