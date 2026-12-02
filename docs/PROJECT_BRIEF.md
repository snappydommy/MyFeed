# Obiettivo

Costruisci "NewsFeed AI", un'app personale (toy project, uso singolo utente) che mostra un feed di articoli su temi scelti dall'utente. Gli articoli sono generati periodicamente da Claude (con ricerca web) e pubblicati come file JSON in un repository GitHub. L'app Android legge quel JSON. **Vincolo principale: costo zero, nessun server, nessuna chiave API a pagamento.**

# Architettura

```
GitHub Actions (cron giornaliero)
   └─ generator/ (Python) → per ogni topic esegue `claude -p` (Claude Code CLI, headless, con WebSearch/WebFetch)
        └─ valida l'output JSON, deduplica, aggiorna data/feed.json, commit & push
Android app (Kotlin, Jetpack Compose)
   └─ scarica data/feed.json da raw.githubusercontent.com, lo mostra, lo cache-a in locale
```

Struttura del repo (monorepo):

```
/data/topics.json          # lista topic configurabile
/data/feed.json            # output generato (non modificare a mano)
/generator/                # script Python
/android/                  # progetto Android Studio
/.github/workflows/generate.yml
/README.md
```

# Procedi per fasi e FERMATI alla fine di ogni fase

Alla fine di ogni fase: riassumi cosa hai fatto, come lo si testa, e attendi il mio via libera. Non passare alla fase successiva da solo.

## Fase 1 — Generator Python (priorità massima)

Crea `generator/generate.py` (Python 3.11+, solo libreria standard + `pydantic` se utile; dichiara le dipendenze in `requirements.txt`).

**Input**: `data/topics.json`, formato:
```json
{ "topics": [ { "id": "ai", "name": "Novità sull'AI", "hint": "modelli, ricerca, strumenti per sviluppatori" } ] }
```
Includi come esempio: politica internazionale, calcio internazionale, novità sull'AI, beach volley.

**Per ogni topic**:
1. Costruisci un prompt per Claude e lancialo via `subprocess` con `claude -p "<prompt>" --output-format json --allowedTools "WebSearch,WebFetch"` (verifica nella documentazione corrente della CLI i nomi esatti dei flag e il formato dell'output JSON, e adatta il codice di conseguenza). Imposta un timeout (es. 10 minuti) e un numero massimo di turni/ricerche ragionevole per contenere i consumi.
2. Il prompt per Claude deve:
    - indicare la data odierna e chiedere SOLO notizie delle ultime 48 ore (se poche, anche meno articoli: mai riempitivi);
    - chiedere da 1 a 3 articoli per topic, ognuno su una notizia distinta e rilevante;
    - passare la lista dei titoli già pubblicati negli ultimi 7 giorni per quel topic, vietando di ripeterli;
    - richiedere articoli in italiano, tono giornalistico neutrale, 150–250 parole, con titolo, un sommario di una riga e corpo in paragrafi brevi;
    - imporre che i contenuti siano rielaborati con parole proprie (niente copia di testo dalle fonti, citazioni brevi solo se essenziali), con almeno 2 fonti per articolo quando possibile, riportate come URL reali effettivamente consultati;
    - vietare di inventare fatti o URL: se un dato non è verificato nelle fonti, non va scritto;
    - imporre come UNICO output un array JSON valido, senza markdown né testo extra, con schema:
      `{ "title": str, "summary": str, "body": str, "sources": [ { "title": str, "url": str } ], "published_at": "ISO-8601 della notizia" }`.
3. Estrai e valida il JSON (gestisci il caso in cui sia racchiuso in code fence o preceduto da testo; se non valido, un solo retry con messaggio di correzione, poi salta il topic).
4. Aggiungi a ogni articolo: `id` (hash stabile di topic + titolo normalizzato), `topic_id`, `generated_at`.

**Merge e output**:
- Carica `data/feed.json` se esiste, aggiungi i nuovi articoli, deduplica per `id` e anche per URL fonte principale identico, ordina per `generated_at` decrescente, mantieni al massimo 200 articoli e al massimo 30 giorni.
- Schema di `feed.json`: `{ "generated_at": ..., "topics": [{id,name}], "articles": [...] }`. Scrittura atomica (file temporaneo + rename).
- Un topic che fallisce NON deve far fallire gli altri: logga l'errore e continua. Exit code ≠ 0 solo se falliscono tutti.

**Extra**:
- Flag `--dry-run` (non scrive `feed.json`, stampa gli articoli) e `--topic <id>` per testare un solo topic.
- Logging chiaro su stdout.
- Test con `pytest` per: estrazione JSON da output sporco, deduplica, retention, merge. Mocka la chiamata a `claude`.

**Fine fase 1**: spiegami come lanciarlo in locale con `--dry-run --topic ai` (si assume che `claude` sia già installato e autenticato sulla mia macchina) così posso valutare la qualità degli articoli.

## Fase 2 — GitHub Actions

Crea `.github/workflows/generate.yml`:
- trigger: `schedule` giornaliero (es. 05:30 UTC) + `workflow_dispatch`;
- `permissions: contents: write`; `concurrency` per evitare run sovrapposti;
- step: checkout, setup Node 20, `npm install -g @anthropic-ai/claude-code`, setup Python, install requirements, esecuzione del generator con la variabile d'ambiente `CLAUDE_CODE_OAUTH_TOKEN` presa dal secret omonimo;
- commit e push di `data/feed.json` solo se è cambiato (autore: github-actions[bot]), messaggio tipo `chore: update feed YYYY-MM-DD`.

Nel README spiega passo passo come: generare il token con `claude setup-token`, salvarlo come secret del repo, e lanciare il workflow a mano la prima volta. Segnala che il repo deve essere **pubblico** per leggere `raw.githubusercontent.com` senza token dall'app (gli articoli sono riassunti con link alle fonti), e che questa modalità consuma la quota del mio abbonamento Claude, quindi i limiti (numero topic, articoli, ricerche) devono restare conservativi e configurabili in un unico punto.

## Fase 3 — App Android

Progetto in `/android`, Kotlin, Jetpack Compose, Material 3, minSdk 26, architettura semplice MVVM (ViewModel + StateFlow + Repository). Dipendenze minime: OkHttp, kotlinx.serialization, Coil non necessario (niente immagini), DataStore per preferenze.

Funzionalità:
1. **Feed**: lista di card (titolo, sommario, nome topic, data relativa, indicatore non letto). Pull-to-refresh.
2. **Filtro per topic**: riga di chip in alto ("Tutti" + un chip per topic).
3. **Dettaglio articolo**: titolo, corpo, elenco fonti; tap su una fonte apre il link nel browser (Custom Tabs).
4. **Letto/non letto** persistito localmente (DataStore o Room, scegli il più semplice).
5. **Cache offline**: salva l'ultimo `feed.json` scaricato su disco; all'avvio mostra subito la cache e poi aggiorna in rete; gestisci errori di rete con un messaggio non invasivo.
6. L'URL del feed è definito in `BuildConfig` (placeholder da sostituire con `https://raw.githubusercontent.com/<user>/<repo>/main/data/feed.json`).
7. Tema chiaro/scuro automatico.

Qualità: gestisci stati loading/empty/error, nessun crash se il JSON ha campi mancanti (usa default e `ignoreUnknownKeys`), aggiungi test unitari per il parsing e per la logica di filtro/lettura.

**Fine fase 3**: istruzioni per compilare e installare l'APK sul mio telefono (debug build via Android Studio).

# Regole generali

- Codice pulito, tipizzato, commenti in inglese, nessuna over-engineering: è un toy project.
- Non committare mai segreti. Nessuna dipendenza a pagamento.
- Se un'informazione tecnica (flag della CLI di Claude, formato dell'output, versioni delle librerie) è incerta, verificala nella documentazione ufficiale invece di assumerla, e segnalami le assunzioni fatte.
- Scrivi un `README.md` con panoramica, setup, e come aggiungere/modificare i topic.
- Inizia ora dalla Fase 1.