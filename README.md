# NewsFeed AI

App Android personale che mostra un feed di articoli su temi scelti da te.
Gli articoli sono scritti ogni giorno da Claude (con ricerca web) e pubblicati
come JSON in questo repo. Nessun server, nessuna chiave API a pagamento.

```
GitHub Actions (cron giornaliero)
  └─ generator/generate.py → `claude -p` per ogni topic → data/feed.json → commit & push
App Android (Fase 3)
  └─ scarica data/feed.json da raw.githubusercontent.com, lo mostra, lo cache-a
```

| Cartella | Contenuto |
|---|---|
| `data/topics.json` | topic configurabili |
| `data/feed.json` | output generato (non modificare a mano) |
| `generator/` | script Python + `config.py` (tutti i limiti) + test |
| `android/` | progetto Android Studio |
| `.github/workflows/generate.yml` | generazione giornaliera |
| `docs/PROJECT_BRIEF.md` | specifica originale del progetto |

## Provare il generator in locale

Serve la CLI `claude` installata e autenticata (`claude` → login).

```bash
python3 generator/generate.py --dry-run --topic ai   # stampa, non scrive
python3 generator/generate.py --topic ai             # scrive data/feed.json
python3 generator/generate.py                        # tutti i topic
```

Test: `pip install -r generator/requirements.txt && python3 -m pytest generator`.

## Aggiungere o modificare topic

Modifica `data/topics.json`:

```json
{ "topics": [ { "id": "ai", "name": "Novità sull'AI", "hint": "modelli, ricerca, strumenti" } ] }
```

- `id`: identificativo stabile (non cambiarlo, lega gli articoli al topic).
- `name`: nome mostrato nell'app.
- `hint`: indicazioni per la ricerca di Claude.

## Limiti e consumi (un solo punto: `generator/config.py`)

Ogni chiamata a `claude` consuma la **quota del tuo abbonamento Claude**.
Tieni i valori conservativi: numero di topic, `max_articles_per_topic`,
`claude_max_budget_usd` (tetto per chiamata), `claude_model`, `claude_timeout_s`.
Ogni topic è una chiamata di circa 1 minuto.

## Setup GitHub Actions

1. **Repo pubblico.** L'app legge `raw.githubusercontent.com` senza token, quindi il
   repo deve essere pubblico (gli articoli sono riassunti con link alle fonti).
2. **Genera il token** sulla tua macchina: `claude setup-token`. Copia il token
   mostrato (inizia con `sk-ant-oat...`). Trattalo come una password: non committarlo.
   Il token va a capo su più righe nel terminale: incollalo nel secret **su una riga sola**, senza spazi né a-capo
   (il workflow rimuove comunque gli spazi, ma meglio evitarli).
3. **Salvalo come secret**: GitHub → repo → *Settings* → *Secrets and variables* →
   *Actions* → *New repository secret*, nome `CLAUDE_CODE_OAUTH_TOKEN`.
   Non aggiungere mai una `ANTHROPIC_API_KEY`: farebbe pagare a consumo.
4. **Permessi**: *Settings* → *Actions* → *General* → *Workflow permissions* →
   **Read and write permissions**.
5. **Primo lancio a mano**: tab *Actions* → *Generate feed* → *Run workflow*.
   Al termine trovi un commit `chore: update feed YYYY-MM-DD` con `data/feed.json`.
6. Da lì il workflow gira ogni giorno alle 05:30 UTC.

Consiglio: nelle impostazioni di claude.ai lascia disattivato l'"extra usage" a
pagamento, così al massimo raggiungi i limiti del piano senza costi aggiuntivi.

## URL del feed per l'app

`https://raw.githubusercontent.com/snappydommy/MyFeed/main/data/feed.json`
