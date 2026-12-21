# Checklist: UI (a web front end)

## Intake questions

- Which user flows matter most, and what does the user see at each step?
- What does the user see while waiting, on success, and on each kind of error?
- Must it work on a phone screen, and with keyboard only (accessibility)?
- After an action (tick, delete, save), does the screen change at once, or only after the server replies?
- What happens to typed input when a request fails?
- Must data stay current (refresh, polling, live updates)?

## Input variants

- Empty fields, only spaces, very long text, non-ASCII and right-to-left text, emoji.
- Text that looks like HTML or script (`<b>`, `<script>`): shown as text, never run.
- Pasted text with line breaks or invisible characters.
- Double-click on a submit button; the back button; reload in the middle of a flow.
- Numbers and dates in other formats or locales.

## Paths

- Each flow: loading, success, empty result, validation error, server error, network down.
- Slow server: the user sees that something is happening and can't send twice.
- Session expired or not allowed.
- Timeouts per phase: each API call the page makes.
