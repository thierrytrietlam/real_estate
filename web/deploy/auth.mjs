// Basic auth check for the private site. Kept out of worker.mjs on purpose: the Workers runtime
// treats every named export of the main module as an entrypoint and refuses anything else.

async function digest(text) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
}

/** Constant time: both sides hashed to 32 bytes first, so neither length nor content leaks. */
async function same(a, b) {
  const [x, y] = await Promise.all([digest(a), digest(b)]);
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

/** "Basic base64(user:password)"; the password may itself hold ':' */
export async function authorized(header, user, password) {
  if (!header || !header.startsWith("Basic ")) return false;
  let decoded;
  try {
    decoded = new TextDecoder().decode(Uint8Array.from(atob(header.slice(6).trim()), (c) => c.charCodeAt(0)));
  } catch {
    return false;
  }
  const cut = decoded.indexOf(":");
  if (cut < 0) return false;
  const [userOk, passOk] = await Promise.all([same(decoded.slice(0, cut), user), same(decoded.slice(cut + 1), password)]);
  return userOk && passOk;
}
