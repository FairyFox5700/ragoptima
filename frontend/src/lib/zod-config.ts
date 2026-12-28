import { z } from "zod";

/**
 * Zod 4 probes `new Function("")` to enable its JIT fast-path; under a strict CSP (no 'unsafe-eval')
 * that probe is reported as a violation even though it is caught. Run jitless so the app stays CSP-clean.
 */
z.config({ jitless: true });
