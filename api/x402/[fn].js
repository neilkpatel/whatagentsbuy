// The switch for every paid route served by ./_paid.js (see the note at the top of that file).
// While this file exists, /x402/<name> answers for each route in api/_routes.js that has no file
// of its own, and build.py advertises them. Delete this file to switch them all off.
import handler from "./_paid.js";

export const config = { maxDuration: 30 };
export default handler;
