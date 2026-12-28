import type { ZodError } from "zod";

export type ApiErrorKind = "http" | "network" | "contract" | "timeout";

/** Single error type surfaced by the API client; the UI renders it via <ErrorState />. */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | null;
  readonly code: string;
  readonly details?: string;
  /** Per-field problems from `error.details.errors` (connector specs, dataset rows, ...). */
  readonly problems: readonly string[];
  /** `Retry-After` of a 429, in seconds. */
  readonly retryAfterS: number | null;
  /** Echo of our `X-Request-ID` (quote it when asking an operator to look at the audit log). */
  readonly requestId: string | null;

  constructor(opts: {
    kind: ApiErrorKind;
    message: string;
    status?: number | null;
    code?: string;
    details?: string;
    problems?: readonly string[];
    retryAfterS?: number | null;
    requestId?: string | null;
  }) {
    super(opts.message);
    this.name = "ApiError";
    this.kind = opts.kind;
    this.status = opts.status ?? null;
    this.code = opts.code ?? opts.kind;
    this.details = opts.details;
    this.problems = opts.problems ?? [];
    this.retryAfterS = opts.retryAfterS ?? null;
    this.requestId = opts.requestId ?? null;
  }

  get isNotFound(): boolean {
    return this.status === 404;
  }
  get isUnauthorized(): boolean {
    return this.status === 401;
  }
  get isForbidden(): boolean {
    return this.status === 403;
  }
  get isRateLimited(): boolean {
    return this.status === 429;
  }
  /** 401 or 403: the key is missing/invalid or lacks the role (tenant isolation answers 404 instead). */
  get isAuth(): boolean {
    return this.status === 401 || this.status === 403;
  }
  /**
   * The route itself does not exist on this backend (FastAPI's unmatched-route 404 carries the message
   * "Not Found"; resource 404s name the resource). Used for graceful feature detection only.
   */
  get isMissingEndpoint(): boolean {
    return (this.status === 404 && this.code === "not_found" && this.message === "Not Found") || this.status === 405;
  }
}

export function isApiError(e: unknown): e is ApiError {
  return e instanceof ApiError;
}

export function isMissingEndpoint(e: unknown): boolean {
  return isApiError(e) && e.isMissingEndpoint;
}

export function contractError(path: string, err: ZodError): ApiError {
  const first = err.issues[0];
  const where = first ? `${first.path.join(".") || "(root)"}: ${first.message}` : "unknown shape";
  return new ApiError({
    kind: "contract",
    message: `The backend response for ${path} did not match the expected contract.`,
    details: where,
  });
}
