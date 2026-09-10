# AION

**A browser-based music intelligence and DJ workflow system.**

AION turns a large music library into an explainable workspace for visual analysis, transition decisions, set sequencing, and manual playlist building. It imports provider metadata, resolves tracks into a canonical library, derives musical intelligence, and keeps every recommendation traceable to its underlying data.

The project began with practical questions about a Spotify library: What BPM and key is this track? What feels dark, hypnotic, driving, or calm? What should play next? Can those decisions form a coherent set? AION grew from those questions into a provider-independent music intelligence system.

## Home / Entry

![AION Home](gitimgs/home%20page.png)

Before authentication, AION presents a focused entry experience instead of empty library controls. The dark, full-screen ASCII field sits behind a concise introduction and a single **Connect Spotify** action, establishing the product before any music is imported.

## Crate

![AION Crate](gitimgs/crate.png)

Crate is the working library. Imported Spotify tracks can be searched, filtered, sorted, inspected, and selected across thousands of canonical recordings.

- BPM, musical key, Camelot code, energy, mood, and vibe
- Search and compound filtering across the imported library
- Source provenance, confidence, and analysis history in the track inspector
- Manual multi-select for playlist-building workflows
- Selections that survive pagination and filter changes

## Library DNA

![AION Library DNA](gitimgs/dna.png)

Library DNA shows the collection as a musical system rather than a flat list:

- BPM and energy distributions
- Camelot wheel and harmonic distribution
- Mood and vibe distributions
- BPM × energy map
- Set-role analysis
- Explicit analyzed-versus-total coverage

Every visualization reflects the data that is actually available. Tracks without enrichment are reported as missing coverage rather than silently estimated.

## Transition Intelligence

**Best Next Track** ranks candidate tracks against the current selection using a deterministic, explainable transition score.

| Component | Weight |
| --- | ---: |
| Harmonic | 30% |
| Tempo | 25% |
| Energy | 20% |
| Vibe | 10% |
| Mood | 10% |
| Set role | 5% |

The result is a compatibility score—not a probability. AION exposes the component breakdown, recommendation reasons, warnings, and any missing inputs so the ranking can be evaluated instead of merely trusted. Energy intent can steer recommendations toward `maintain`, `build`, or `drop` behavior.

## Smart Flow

![AION Smart Flow](gitimgs/flow.png)

Smart Flow extends pairwise recommendations into deterministic multi-track sequencing. A beam-search optimizer with a beam width of 20 explores candidate sets while balancing overall quality, the weakest transition, and the requested energy profile.

Available profiles are `maintain`, `build`, `drop`, `wave`, `peak_middle`, and `peak_end`.

```text
0.5 × average transition score
+ 0.3 × minimum transition score
+ 0.2 × energy-shape score
```

The weakest-link term prevents a sequence with one poor transition from appearing strong only because its average is high. Outputs retain per-transition explanations and the resulting energy curve.

## Manual Playlist Builder

The manual workflow complements algorithmic sequencing:

```text
select arbitrary tracks
→ create a playlist draft
→ reorder and revise
→ export as TXT, CSV, or JSON
→ export through the Spotify integration
```

Selection survives pagination and filter changes, duplicate canonical tracks are prevented, and exact playlist order is preserved when tracks are added, removed, reordered, or exported. The Spotify export infrastructure exists, but live playlist creation still requires final production verification.

## How the Intelligence Works

AION separates provider facts from the intelligence it derives from them.

| Provider data | AION-derived intelligence |
| --- | --- |
| BPM | Camelot code |
| Key | Harmonic compatibility |
| Energy | Mood and vibe |
| Valence | Set role |
| Danceability | Transition score |
| Acousticness | Best Next Track ranking |
| Instrumentalness | Smart Flow sequencing |

Provider fields retain their source and confidence. Derived fields retain their analysis version and dependencies. Mood and vibe labels are deterministic heuristic estimates based on available musical features; they are useful organizational signals, not objective descriptions of a track.

## Architecture

| Layer | Technology |
| --- | --- |
| Frontend | Next.js, React, TypeScript, Tailwind CSS, Recharts |
| Backend | FastAPI, Python, SQLAlchemy, Alembic |
| Storage | SQLite locally; SQLite on a Modal Volume in production |
| Deployment | Vercel frontend; Modal backend |
| Providers | Spotify, Soundcharts, GetSongBPM, MusicBrainz |

AION is a modular monolith. Provider adapters feed canonical track and attribute models, while music theory, character inference, analytics, transitions, and sequencing remain independent of any single metadata provider.

## Core Domains

- **Track identity** — canonical recordings, ISRC resolution, deduplication, provider mappings
- **Enrichment** — provider orchestration, fallback data, confidence, provenance
- **Music theory** — key normalization, Camelot mapping, harmonic compatibility
- **Music character** — deterministic mood, vibe, and set-role inference
- **Library analytics** — distributions, coverage, and visual summaries
- **Transitions** — explainable pairwise compatibility scoring
- **Smart Flow** — constrained, energy-shaped sequence optimization
- **Saved flows** — persistence and reusable generated sequences
- **Manual playlists** — ordered drafts, curation, and export

## Explainability

Explainability is part of the data model rather than a presentation layer added later. AION exposes:

- Provider source and attribute provenance
- Analysis version and derived-versus-provider fields
- Transition score component breakdowns
- Human-readable recommendation reasons and warnings
- Missing-component handling and honest coverage counts
- Deterministic results for the same data and parameters

## Current Status

| Feature | Status |
| --- | --- |
| Spotify library import | ✅ |
| Soundcharts enrichment | ✅ |
| GetSongBPM fallback | ✅ |
| MusicBrainz identity resolution | ✅ |
| Camelot / harmonic analysis | ✅ |
| Mood / vibe inference | ✅ |
| Library DNA | ✅ |
| Best Next Track | ✅ |
| Smart Flow | ✅ |
| Manual playlist builder | ✅ local |
| TXT / CSV / JSON export | ✅ |
| Modal backend deployment | ✅ |
| Vercel frontend deployment | ✅ |
| Spotify playlist live verification | ⚠️ pending |

## Production Architecture

```text
Vercel
  ↓
Modal FastAPI
  ↓
SQLite on Modal Volume
  ↓
Spotify / Soundcharts / GetSongBPM / MusicBrainz
```

## Running Locally

Copy the example configuration before starting either service. Add your own credentials; never commit the populated file.

```powershell
Copy-Item .env.example .env
```

Backend:

```powershell
cd "apps/api"
python -m uvicorn app.main:app --reload --port 8000
```

Frontend:

```powershell
cd "apps/web"
npm install
npm run dev
```

Open [http://localhost:3000](http://localhost:3000).

## Current Dataset

| Metric | Current local value |
| --- | ---: |
| Canonical tracks | 3,186 |
| Spotify occurrences | 3,211 |
| Soundcharts-enriched tracks | 25 |
| Enriched library coverage | ~0.8% |

The intelligence pipeline works across the library, but not every track currently has complete musical metadata. Analytics and visualizations report their analyzed coverage so the enriched subset is never presented as the whole collection.

## Tests

Latest verified local results (not rerun for this documentation update):

| Suite | Result |
| --- | --- |
| Backend | 351 passed |
| Frontend typecheck | PASS |
| Frontend production build | PASS |

## Known Limitations

- Current full-library enrichment coverage is limited.
- Transition intelligence operates at the metadata level.
- Phrase detection, beat-grid alignment, cue points, and intro/outro modeling are not implemented.
- There is no waveform-level analysis or vocal-clash detection.
- Mood and vibe are deterministic heuristics, not objective truth.
- Live Spotify playlist export still needs final production verification.
- The current interface is desktop-first.
- Orbit-style crate exploration is not implemented.

## Roadmap

- Scale enrichment across the full library
- Add deeper local audio, phrase, and beat-grid analysis
- Improve playlist creation and export workflows
- Explore Rekordbox and Serato interoperability
- Develop personalized transition models
- Explore optional Orbit-style crate navigation

## Why I Built This

I originally wanted a way to make sense of the thousands of tracks sitting in my Spotify Liked Songs. I wanted to sort them by BPM, key, mood, and vibe while learning DJing. That simple idea kept expanding: first into music enrichment, then harmonic compatibility, then transition scoring, and finally full-set optimization. AION is what came out of that.
