# M12 — Manual Playlist Builder

## Goal

Let users manually curate arbitrary canonical library tracks into persistent
playlist drafts, preserve their chosen order, and export without invoking Smart
Flow or transition scoring.

## Manual Selection

CRATE rows retain their existing inspect action. A separate numbered selection
control toggles playlist membership, so selection never opens Track Inspector.
Selection is stored in page-level state as an ordered array of canonical track
items rather than inside a rendered row.

## Playlist Draft Model

`PlaylistDraft`, `PlaylistDraftTrack`, and `PlaylistDraftExport` are independent
of `SavedFlow`, `SavedFlowTrack`, and `FlowExport`. Drafts have name,
description, timestamps, and `draft`/`exported` status. Draft tracks reference
canonical `Track` records and cascade when a draft is deleted.

## Order Semantics

Initial positions follow selection order exactly. Adding tracks appends in the
incoming selection order. Reorder requests must contain every current canonical
track exactly once. Removal reindexes positions to a contiguous 1-based range.

## Duplicate Handling

The database uniquely constrains both `(draft_id, position)` and
`(draft_id, track_id)`. Create deduplicates repeated canonical IDs while
preserving their first occurrence. Add reports `added`, `skipped_duplicates`,
and skipped track IDs.

## Orbit View Selection

No Orbit view exists in the current frontend. M12 does not add a synthetic
Orbit implementation or alter DNA/Flow visualizations.

## List View Selection

Selected rows receive a subtle moss outline/background. The selection control
shows the two-digit playlist order. The persistent action bar reports total
selected and how many are outside the current page/filter.

## Playlist CRUD

Routes:

- `POST /playlists/manual`
- `GET /playlists/manual`
- `GET /playlists/manual/{id}`
- `PATCH /playlists/manual/{id}`
- `DELETE /playlists/manual/{id}`

The PLAYLISTS view lists drafts and supports open, rename, delete, and exports.

## Reordering

The detail view uses dependency-free up/down controls. Reorder persists through
`PATCH /playlists/manual/{id}/order`; the API uses temporary negative positions
before committing the requested contiguous positive sequence, avoiding unique
constraint collisions.

## Spotify Export

`POST /playlists/manual/{id}/export/spotify` reuses `SpotifyProvider`, stored
server-side OAuth tokens, refresh handling, `create_playlist`, and
`add_playlist_items`. Provider IDs are collected in exact draft order and sent
in Spotify's 100-item batches. No credential is returned.

## Partial Export

Canonical tracks without Spotify mappings are reported with track ID, draft
position, and `missing_spotify_mapping`. The response includes exported and
skipped counts; history status is `partial` when any item is skipped.

## TXT / CSV / JSON

- `GET /playlists/manual/{id}/export/text`
- `GET /playlists/manual/{id}/export/csv`
- `GET /playlists/manual/{id}/export/json`

TXT contains manual track metadata and no invented transition scores. CSV is
UTF-8 with standard escaping and the requested columns. JSON returns the full
draft, ordered tracks, and export history.

## Export History

`PlaylistDraftExport` records provider, external playlist identifiers/URL,
counts, skipped-track detail, status, error summary, and timestamps without
changing existing Flow export history.

## Frontend

The CRATE action bar creates a named draft, adds the ordered selection to an
existing draft, or clears selection. PLAYLISTS supports reopen, metadata edits,
reordering, removal, file exports, Spotify export, returned playlist link, and
history display. Existing CRATE/DNA/FLOW layouts remain intact.

## Security

Spotify access and refresh tokens remain server-side. Client responses and
exports contain no tokens or client secrets. Spotify playlist writes reuse the
existing provider and OAuth refresh path.

## Tests

Backend coverage includes create/order preservation, duplicate prevention,
append, removal/reindexing, reorder validation, CRUD/cascade, TXT/CSV metadata,
partial Spotify export, exact provider order, history, token non-disclosure,
and API CRUD/JSON. Frontend typecheck/build validate page-level selection and UI
integration; page-level ordered state is independent of pagination/filter row
lifecycle.

## Live Verification

Live production verification requires deploying migration
`0005_manual_playlist_drafts`, deploying the updated Modal API and Vercel UI,
and authorizing a Spotify account with playlist-modify scope. It was not
performed as part of the local implementation. Do not claim Spotify success if
the provider returns 403.

## Known Limitations

- No Orbit view exists.
- Reordering uses lightweight up/down controls instead of drag-and-drop.
- The compact add-to-existing action asks for a playlist ID from a displayed
  list; a richer picker can be added later without changing the domain.
- SQLite/Modal deployment remains single-container as established in deployment
  configuration.
- Production migration, deployment, browser walkthrough, and live Spotify
  playlist creation require explicit operator action and credentials.
