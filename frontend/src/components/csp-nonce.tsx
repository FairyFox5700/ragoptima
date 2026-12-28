"use client";

/**
 * react-remove-scroll (used by Radix Dialog for scroll locking) injects a <style> element and tags it
 * with `__webpack_nonce__` when that global exists. Next does not set it for us, so without this the
 * strict `style-src 'nonce-…'` policy blocks the tag. Setting it here keeps the CSP free of 'unsafe-inline'.
 */
export function CspNonce({ nonce }: { nonce?: string }) {
  if (nonce && typeof window !== "undefined") {
    (globalThis as { __webpack_nonce__?: string }).__webpack_nonce__ = nonce;
  }
  return null;
}
