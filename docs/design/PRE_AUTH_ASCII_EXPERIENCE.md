# Pre-auth ASCII Experience

## Goal

Replace the unauthenticated empty-library chrome with a deliberate Spotify
onboarding state while leaving authenticated CRATE, DNA, FLOW, and music
intelligence behavior unchanged.

## Visual Composition

Desktop uses a restrained 55/45 introduction-to-field split. The left side has
one product headline, one supporting sentence, the Spotify CTA, and a compact
import note. The right side is a softly masked ASCII field. Mobile stacks copy
above a 40vh field rather than compressing the desktop layout.

## ASCII Algorithm

`AsciiField` measures its own container and generates printable ASCII codes
33–126 from a cosine/sine field plus a low-amplitude radial ripple. Text is
written directly through a `pre` ref with `textContent`; React state is not
updated per animation frame.

## Performance Changes from Reference

The reference's per-character color-gradient generation was intentionally not
copied. A single CSS gradient colors the text layer while JavaScript only
mutates the character string. The grid is capped at 76×38 and rendering is
throttled to a 40ms interval (25 FPS maximum). Animation pauses when the
document is hidden.

## AION Palette

The static text gradient uses muted moss/acid as its primary color, restrained
mineral cyan as secondary, and a small clay highlight. Normal field opacity is
low and only rises slightly during CTA engagement or connection startup. No
rainbow HSL, neon glow, or Matrix styling is used.

## Responsive Behavior

- Desktop: 55/45 split, field capped at 68vh.
- Tablet: balanced two-column layout with reduced gap and height.
- Mobile: stacked content, then a softly faded 40vh ASCII field.

## Connect Interaction

Pointer hover and keyboard focus slightly increase field speed and intensity.
Click immediately starts the existing `/api/auth/spotify/login` request,
disables the CTA, changes its label to `CONNECTING…`, and redirects as soon as
the authorization URL returns. There is no artificial delay.

## Reduced Motion

`prefers-reduced-motion: reduce` renders one static field frame and does not
schedule animation. The media query is monitored and cleaned up on unmount.
The field is `aria-hidden` and carries no essential information.

## Auth States

The page explicitly distinguishes `loading`, `connected`, `unauthenticated`,
and `error`. Only a successful `/status` response with a Spotify account renders
authenticated app content. A successful response without one renders
onboarding. A failed status request renders a backend error and retry action,
never the Spotify onboarding screen.

## Production Verification

Local typecheck/build validate compilation. Production verification still
requires deploying the updated Vercel frontend and checking unauthenticated,
OAuth return, status-failure, responsive, and reduced-motion states in-browser.
The Modal backend URL and Spotify callback must remain aligned with deployment
configuration.

Read-only checks during this pass confirmed the specified Modal host returns
HTTP 200 for `/health`, `/status`, `/library/summary`, and a one-row `/tracks`
request. `/playlists/manual` returns 404, confirming M12 is not deployed. The
production `/auth/spotify/login` response currently contains the local
`http://127.0.0.1:8000/auth/spotify/callback` redirect instead of the required
Modal callback, so the production Secret and Spotify Dashboard still need
correction before OAuth/export verification.

## Known Limitations

- There is no frontend unit-test framework in the project, so auth-state and
  reduced-motion behavior are verified through compile/build and must receive a
  final browser pass after deployment.
- CSS masking gracefully falls back to a rectangular low-opacity field where
  browser mask support is unavailable.
- No deployment or OAuth mutation is performed by this implementation pass.
