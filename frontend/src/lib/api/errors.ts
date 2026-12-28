import type { ZodError } from "zod";

export type ApiErrorKind = "http" | "network" | "contract" | "timeout";

/** Single error type surfaced by the API client; the UI renders it via <ErrorState />. */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | null;
  readonly code: string;
  readonly details?: string;

  constructor(opts: { kind: ApiErrorKind; message: string; status?: number | null; code?: string; details?: string }) {
    super(opts.message);
    this.name = "ApiError";
    this.kind = opts.kind;
    this.status = opts.status ?? null;
    this.code = opts.code ?? opts.kind;
    this.details = opts.details;
  }

  get isNotFound(): boolean {
    return this.status === 404;
  }
  get isUnauthorized(): boolean {
    return this.status === 401;
  }
}

export function isApiError(e: unknown): e is ApiError {
  return e instanceof ApiError;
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
