/**
 * Shared typed API client for TokenGuard.
 * Uses HttpOnly session cookies via `credentials: "include"` — never stores tokens in localStorage.
 */

import type {
  BudgetCreateRequest,
  BudgetResponse,
  BudgetUpdateRequest,
  GatewayKeyCreateRequest,
  GatewayKeyCreateResponse,
  GatewayKeyResponse,
  ModelPricingCreateRequest,
  ModelPricingResponse,
  ModelPricingUpdateRequest,
  PaginatedUsageResponse,
  ProviderCredentialCreateRequest,
  ProviderCredentialResponse,
  ProviderCredentialUpdateRequest,
  ProviderCredentialValidateResponse,
  ProviderModelResponse,
  RateLimitRuleCreateRequest,
  RateLimitRuleResponse,
  RateLimitRuleUpdateRequest,
  TokenResponse,
  UsageByModelItem,
  UsageByProviderItem,
  UsageSummaryResponse,
  UsageTimelinePoint,
  UserResponse,
} from "../types/api.ts";

export const API_BASE_URL =
  (typeof process !== "undefined" && process.env?.NEXT_PUBLIC_API_BASE_URL) ||
  "http://localhost:8000/api/v1";

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export function buildQueryString(
  params: Record<string, string | number | boolean | null | undefined>,
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      search.set(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

async function parseErrorDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as {
      detail?: string | Array<{ msg?: string; loc?: Array<string | number> }>;
    };
    if (typeof body.detail === "string") {
      return body.detail;
    }
    if (Array.isArray(body.detail) && body.detail.length > 0) {
      return body.detail
        .map((err) => {
          const field = err.loc ? err.loc[err.loc.length - 1] : undefined;
          return field ? `${String(field)}: ${err.msg ?? "invalid"}` : (err.msg ?? "Invalid input");
        })
        .join("; ");
    }
  } catch {
    // Non-JSON error body
  }
  return response.statusText || `HTTP ${response.status}`;
}

const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  baseUrl: string = API_BASE_URL,
): Promise<T> {
  const headers = new Headers(options.headers);
  const method = (options.method ?? "GET").toUpperCase();
  if (MUTATING_METHODS.has(method) && !headers.has("X-Requested-With")) {
    headers.set("X-Requested-With", "XMLHttpRequest");
  }
  if (options.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${baseUrl}${path}`, {
    ...options,
    headers,
    credentials: "include",
  });

  if (!response.ok) {
    const detail = await parseErrorDetail(response);
    throw new ApiError(response.status, detail);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export const authApi = {
  register(payload: { email: string; password: string; full_name?: string | null }) {
    return apiFetch<UserResponse>("/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  login(payload: { email: string; password: string }) {
    return apiFetch<TokenResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  logout() {
    return apiFetch<void>("/auth/logout", { method: "POST" });
  },
  me() {
    return apiFetch<UserResponse>("/auth/me");
  },
};

export interface UsageFilterParams {
  start_date?: string;
  end_date?: string;
  provider?: string;
  model_name?: string;
  limit?: number;
  offset?: number;
}

export const usageApi = {
  list(params: UsageFilterParams = {}) {
    return apiFetch<PaginatedUsageResponse>(`/usage${buildQueryString({ ...params })}`);
  },
  summary(params: Omit<UsageFilterParams, "limit" | "offset"> = {}) {
    return apiFetch<UsageSummaryResponse>(`/usage/summary${buildQueryString({ ...params })}`);
  },
  byProvider(params: Pick<UsageFilterParams, "start_date" | "end_date"> = {}) {
    return apiFetch<UsageByProviderItem[]>(`/usage/by-provider${buildQueryString({ ...params })}`);
  },
  byModel(params: Pick<UsageFilterParams, "start_date" | "end_date" | "provider"> = {}) {
    return apiFetch<UsageByModelItem[]>(`/usage/by-model${buildQueryString({ ...params })}`);
  },
  timeline(params: Omit<UsageFilterParams, "limit" | "offset"> = {}) {
    return apiFetch<UsageTimelinePoint[]>(`/usage/timeline${buildQueryString({ ...params })}`);
  },
};

export const providersApi = {
  listCredentials() {
    return apiFetch<ProviderCredentialResponse[]>("/providers/credentials");
  },
  createCredential(payload: ProviderCredentialCreateRequest) {
    return apiFetch<ProviderCredentialResponse>("/providers/credentials", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  updateCredential(id: string, payload: ProviderCredentialUpdateRequest) {
    return apiFetch<ProviderCredentialResponse>(`/providers/credentials/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },
  deleteCredential(id: string) {
    return apiFetch<void>(`/providers/credentials/${id}`, { method: "DELETE" });
  },
  validateCredential(id: string) {
    return apiFetch<ProviderCredentialValidateResponse>(`/providers/credentials/${id}/validate`, {
      method: "POST",
    });
  },
  syncModels(id: string) {
    return apiFetch<ProviderModelResponse[]>(`/providers/credentials/${id}/sync-models`, {
      method: "POST",
    });
  },
  listModels(provider?: string) {
    return apiFetch<ProviderModelResponse[]>(`/providers/models${buildQueryString({ provider })}`);
  },
};

export const gatewayKeysApi = {
  list() {
    return apiFetch<GatewayKeyResponse[]>("/gateway-keys");
  },
  create(payload: GatewayKeyCreateRequest) {
    return apiFetch<GatewayKeyCreateResponse>("/gateway-keys", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  revoke(id: string) {
    return apiFetch<GatewayKeyResponse>(`/gateway-keys/${id}/revoke`, { method: "POST" });
  },
};

export const rateLimitsApi = {
  list() {
    return apiFetch<RateLimitRuleResponse[]>("/rate-limits");
  },
  create(payload: RateLimitRuleCreateRequest) {
    return apiFetch<RateLimitRuleResponse>("/rate-limits", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  update(id: string, payload: RateLimitRuleUpdateRequest) {
    return apiFetch<RateLimitRuleResponse>(`/rate-limits/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },
  delete(id: string) {
    return apiFetch<void>(`/rate-limits/${id}`, { method: "DELETE" });
  },
};

export const budgetsApi = {
  list() {
    return apiFetch<BudgetResponse[]>("/budgets");
  },
  create(payload: BudgetCreateRequest) {
    return apiFetch<BudgetResponse>("/budgets", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  update(id: string, payload: BudgetUpdateRequest) {
    return apiFetch<BudgetResponse>(`/budgets/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },
  delete(id: string) {
    return apiFetch<void>(`/budgets/${id}`, { method: "DELETE" });
  },
};

export const pricingApi = {
  list(params: { provider?: string; model_name?: string; active_only?: boolean } = {}) {
    return apiFetch<ModelPricingResponse[]>(`/pricing${buildQueryString(params)}`);
  },
  create(payload: ModelPricingCreateRequest) {
    return apiFetch<ModelPricingResponse>("/pricing", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  update(id: string, payload: ModelPricingUpdateRequest) {
    return apiFetch<ModelPricingResponse>(`/pricing/${id}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },
};
