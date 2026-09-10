"use client";

import { useCallback, useEffect, useState } from "react";
import { SectionLabel, EmptyState } from "../lib/components";
import {
  deleteManualPlaylist,
  downloadManualPlaylist,
  exportManualPlaylistSpotify,
  fetchManualPlaylist,
  fetchManualPlaylists,
  removeTrackFromManualPlaylist,
  reorderManualPlaylist,
  updateManualPlaylist,
  type ManualPlaylistDetail,
  type ManualPlaylistSummary,
  type SpotifyExportResult,
} from "../lib/api";

export function ManualPlaylistsView({ refreshKey = 0 }: { refreshKey?: number }) {
  const [playlists, setPlaylists] = useState<ManualPlaylistSummary[]>([]);
  const [detail, setDetail] = useState<ManualPlaylistDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState<string | null>(null);
  const [spotifyResult, setSpotifyResult] = useState<SpotifyExportResult | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try { setPlaylists((await fetchManualPlaylists()).playlists); }
    catch (e) { setMessage(e instanceof Error ? e.message : "Unable to load playlists"); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void load(); }, [load, refreshKey]);

  const open = async (id: number) => {
    setMessage(null); setSpotifyResult(null);
    try { setDetail(await fetchManualPlaylist(id)); }
    catch (e) { setMessage(e instanceof Error ? e.message : "Unable to open playlist"); }
  };
  const move = async (index: number, delta: number) => {
    if (!detail) return;
    const next = [...detail.tracks];
    const target = index + delta;
    if (target < 0 || target >= next.length) return;
    [next[index], next[target]] = [next[target], next[index]];
    try { setDetail(await reorderManualPlaylist(detail.id, next.map((x) => x.track.track_id))); }
    catch (e) { setMessage(e instanceof Error ? e.message : "Unable to reorder"); }
  };

  if (detail) return (
    <div className="space-y-4">
      <div className="aion-surface p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div><SectionLabel>{detail.name}</SectionLabel><p className="mt-1 text-[11px] text-aion-text-muted">{detail.description || "Manual playlist"} · {detail.tracks.length} tracks · {detail.status}</p></div>
          <div className="flex flex-wrap gap-2 text-[10px] font-mono">
            <button onClick={async () => { const name=window.prompt("Playlist name", detail.name); if (!name?.trim()) return; const description=window.prompt("Description", detail.description || "") ?? ""; await updateManualPlaylist(detail.id,name,description); setDetail(await fetchManualPlaylist(detail.id)); await load(); }} className="rounded border border-aion-border px-2 py-1 text-aion-text-muted">RENAME</button>
            <button onClick={() => downloadManualPlaylist(detail.id,"text")} className="rounded border border-aion-border px-2 py-1 text-aion-text-muted">TXT</button>
            <button onClick={() => downloadManualPlaylist(detail.id,"csv")} className="rounded border border-aion-border px-2 py-1 text-aion-text-muted">CSV</button>
            <button onClick={() => downloadManualPlaylist(detail.id,"json")} className="rounded border border-aion-border px-2 py-1 text-aion-text-muted">JSON</button>
            <button onClick={() => setDetail(null)} className="rounded border border-aion-border px-2 py-1 text-aion-text-muted">CLOSE</button>
          </div>
        </div>
      </div>
      <div className="overflow-hidden rounded-lg border border-aion-border">
        {detail.tracks.map((entry,index) => <div key={entry.track.track_id} className="grid grid-cols-[2.5rem_1fr_5rem_4rem_4rem_7rem] items-center gap-2 border-b border-aion-border-subtle px-3 py-2 text-[11px]">
          <span className="font-mono text-aion-text-faint">{String(entry.position).padStart(2,"0")}</span>
          <div className="min-w-0"><p className="truncate text-aion-text">{entry.track.title}</p><p className="truncate text-aion-text-muted">{entry.track.artist}</p></div>
          <span className="text-right font-mono text-aion-text-muted">{entry.track.bpm ?? "—"} BPM</span>
          <span className="text-right font-mono text-aion-text-muted">{entry.track.camelot ?? entry.track.key ?? "—"}</span>
          <span className="truncate text-right capitalize text-aion-text-muted">{entry.track.mood ?? entry.track.vibe ?? "—"}</span>
          <div className="flex justify-end gap-1"><button disabled={index===0} onClick={() => void move(index,-1)} className="px-1 text-aion-text-muted disabled:opacity-20">↑</button><button disabled={index===detail.tracks.length-1} onClick={() => void move(index,1)} className="px-1 text-aion-text-muted disabled:opacity-20">↓</button><button onClick={async () => setDetail(await removeTrackFromManualPlaylist(detail.id,entry.track.track_id))} className="px-1 text-aion-error/70">REMOVE</button></div>
        </div>)}
      </div>
      <div className="aion-surface p-4">
        <SectionLabel>Export</SectionLabel>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <button onClick={async () => { setMessage(null); try { setSpotifyResult(await exportManualPlaylistSpotify(detail.id,detail.name,detail.description || "",false)); setDetail(await fetchManualPlaylist(detail.id)); } catch(e) { setMessage(e instanceof Error ? e.message : "Spotify export failed"); } }} className="rounded bg-aion-moss/20 px-3 py-1.5 text-[11px] text-aion-moss-bright">EXPORT TO SPOTIFY</button>
          {spotifyResult && <a href={spotifyResult.playlist_url} target="_blank" rel="noreferrer" className="text-[11px] text-aion-moss-bright underline">Open Spotify playlist ({spotifyResult.exported_track_count} exported, {spotifyResult.skipped_track_count} skipped)</a>}
        </div>
        {message && <p className="mt-2 text-[11px] text-aion-error">{message}</p>}
        {detail.exports.length > 0 && <div className="mt-3 border-t border-aion-border pt-2"><SectionLabel>Export History</SectionLabel>{detail.exports.map(e => <p key={e.id} className="mt-1 text-[10px] font-mono text-aion-text-faint">{e.provider} · {e.exported_track_count} exported · {e.skipped_track_count} skipped · {e.status}</p>)}</div>}
      </div>
    </div>
  );

  return <div className="space-y-3">
    <div><SectionLabel>Manual Playlists</SectionLabel><p className="mt-1 text-[11px] text-aion-text-muted">Curated from CRATE · exact manual order</p></div>
    {loading && <p className="text-[11px] text-aion-text-faint">Loading playlists…</p>}
    {!loading && playlists.length===0 && <EmptyState>No manual playlists yet. Select tracks in CRATE to create one.</EmptyState>}
    {playlists.map(p => <div key={p.id} className="aion-surface flex items-center justify-between gap-3 p-4"><div><p className="text-sm text-aion-text">{p.name}</p><p className="mt-1 text-[10px] font-mono text-aion-text-faint">{p.track_count} tracks · {p.status} · {p.created_at ? new Date(p.created_at).toLocaleDateString() : "—"}</p></div><div className="flex gap-2"><button onClick={() => void open(p.id)} className="rounded border border-aion-border px-2 py-1 text-[10px] text-aion-text-muted">OPEN</button><button onClick={async () => { if (!window.confirm(`Delete ${p.name}?`)) return; await deleteManualPlaylist(p.id); await load(); }} className="rounded border border-aion-error/20 px-2 py-1 text-[10px] text-aion-error/70">DELETE</button></div></div>)}
    {message && <p className="text-[11px] text-aion-error">{message}</p>}
  </div>;
}
