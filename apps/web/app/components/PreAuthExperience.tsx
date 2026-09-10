"use client";

import { useState } from "react";
import { AsciiField } from "./AsciiField";

type Props = {
  connecting: boolean;
  connectError: string | null;
  onConnect: () => void;
};

export function PreAuthExperience({ connecting, connectError, onConnect }: Props) {
  const [engaged, setEngaged] = useState(false);
  return (
    <section className="aion-preauth" aria-labelledby="preauth-title">
      <div className="aion-preauth-visual">
        <AsciiField active={engaged} connecting={connecting} />
      </div>
      <div className="aion-preauth-overlay" aria-hidden="true" />
      <div className="aion-preauth-copy">
        <p className="font-technical text-[10px] uppercase tracking-[0.2em] text-aion-moss-bright">Music intelligence workspace</p>
        <h2 id="preauth-title" className="mt-5 max-w-xl font-display text-4xl font-bold leading-[1.02] tracking-[-0.04em] text-aion-text sm:text-5xl lg:text-6xl">
          Your music,<br />mapped differently.
        </h2>
        <p className="mt-6 max-w-lg text-sm leading-6 text-aion-text-secondary sm:text-base">
          Connect your Spotify library and explore its rhythm, harmony, energy, mood, and flow.
        </p>
        <div className="mt-8">
          <button
            type="button"
            disabled={connecting}
            onClick={onConnect}
            onPointerEnter={() => setEngaged(true)}
            onPointerLeave={() => setEngaged(false)}
            onFocus={() => setEngaged(true)}
            onBlur={() => setEngaged(false)}
            className="aion-focus rounded border border-aion-acid/40 bg-aion-acid/15 px-5 py-2.5 font-technical text-xs tracking-[0.12em] text-aion-acid-bright transition-colors hover:border-aion-acid/60 hover:bg-aion-acid/20 disabled:cursor-wait disabled:opacity-70"
          >
            {connecting ? "CONNECTING…" : "CONNECT SPOTIFY"}
          </button>
          <p className="mt-3 font-technical text-[10px] tracking-wide text-aion-text-faint">Private · read-only import</p>
          {connectError && <p role="alert" className="mt-3 max-w-md text-xs text-aion-error">{connectError}</p>}
        </div>
      </div>
    </section>
  );
}
