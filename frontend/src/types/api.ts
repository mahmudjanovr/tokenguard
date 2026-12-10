/** Shared TypeScript contracts matching TokenGuard FastAPI Pydantic schemas. */

export type ProviderName = "openai" | "gemini" | "anthropic" | "openrouter";

export interface UserResponse {
  id: string;
  email: string;
  full_name: string | null;
  is_active: boolean;
  is_admin: boolean;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
}

export interface UsageLogResponse {
  id: string;
  provider: string;
  model_name: string;
  provider_credential_id: string | null;
  request_id: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cached_input_tokens: number | null;
  total_tokens: number | null;
  usage_source: string;
  request_status: string;
  pricing_id: string | null;
  pricing_snapshot: Record<string, unknown> | null;
  cost_amount: string | null;
  cost_status: string;
  currency: string | null;
  status_code: number | null;
  latency_ms: number | null;
  created_at: string;
}

export interface PaginatedUsageResponse {
  items: UsageLogResponse[];
  total: number;
  limit: number;
  offset: number;
}

export interface CurrencyCostTotal {
  currency: string;
  known_cost_total: string;
  complete_cost_requests: number;
}

export interface UsageSummaryResponse {
  total_requests: number;
  complete_cost_requests: number;
  incomplete_cost_requests: number;
  has_incomplete_costs: boolean;
  missing_usage_requests: number;
  known_input_tokens: number;
  known_output_tokens: number;
  known_cached_input_tokens: number;
  known_total_tokens: number;
  known_cost_total: string | null;
  currency: string | null;
  costs_by_currency: CurrencyCostTotal[];
}

export interface UsageByProviderItem {
  provider: string;
  currency: string | null;
  total_requests: number;
  complete_cost_requests: number;
  incomplete_cost_requests: number;
  has_incomplete_costs: boolean;
  known_input_tokens: number;
  known_output_tokens: number;
  known_cached_input_tokens: number;
  known_total_tokens: number;
  known_cost_total: string;
}

export interface UsageByModelItem {
  provider: string;
  model_name: string;
  currency: string | null;
  total_requests: number;
  complete_cost_requests: number;
  incomplete_cost_requests: number;
  has_incomplete_costs: boolean;
  known_input_tokens: number;
  known_output_tokens: number;
  known_cached_input_tokens: number;
  known_total_tokens: number;
  known_cost_total: string;
}

export interface UsageTimelinePoint {
  date: string;
  currency: string | null;
  total_requests: number;
  complete_cost_requests: number;
  incomplete_cost_requests: number;
  has_incomplete_costs: boolean;
  known_input_tokens: number;
  known_output_tokens: number;
  known_total_tokens: number;
  known_cost_total: string;
}

export interface ProviderCredentialCreateRequest {
  provider: ProviderName;
  label: string;
  api_key: string;
}

export interface ProviderCredentialUpdateRequest {
  label?: string;
  api_key?: string;
  is_active?: boolean;
}

export interface ProviderCredentialResponse {
  id: string;
  provider: ProviderName;
  label: string;
  key_hint: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface ProviderCredentialValidateResponse {
  credential_id: string;
  provider: string;
  valid: boolean;
}

export interface ProviderModelResponse {
  id: string;
  provider: string;
  model_id: string;
  display_name: string | null;
  context_window: number | null;
  capabilities: string[];
  is_active: boolean;
}

export interface GatewayKeyCreateRequest {
  name: string;
  scopes?: string[];
  expires_at?: string | null;
}

export interface GatewayKeyResponse {
  id: string;
  name: string;
  key_prefix: string;
  scopes: string[];
  is_active: boolean;
  expires_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

export interface GatewayKeyCreateResponse extends GatewayKeyResponse {
  raw_key: string;
}

export interface RateLimitRuleCreateRequest {
  name: string;
  gateway_key_id?: string | null;
  rpm_limit?: number | null;
  tpm_limit?: number | null;
  is_active?: boolean;
}

export interface RateLimitRuleUpdateRequest {
  name?: string;
  rpm_limit?: number | null;
  tpm_limit?: number | null;
  is_active?: boolean;
}

export interface RateLimitRuleResponse {
  id: string;
  user_id: string;
  gateway_key_id: string | null;
  name: string;
  rpm_limit: number | null;
  tpm_limit: number | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export type BudgetPeriod = "daily" | "weekly" | "monthly";
export type BudgetStatus = "ok" | "warning" | "exceeded";

export interface BudgetCreateRequest {
  name: string;
  gateway_key_id?: string | null;
  period: BudgetPeriod;
  limit_amount: string;
  soft_alert_ratio?: string;
  hard_stop?: boolean;
  is_active?: boolean;
}

export interface BudgetUpdateRequest {
  name?: string;
  period?: BudgetPeriod;
  limit_amount?: string;
  soft_alert_ratio?: string;
  hard_stop?: boolean;
  is_active?: boolean;
}

export interface BudgetResponse {
  id: string;
  user_id: string;
  gateway_key_id: string | null;
  name: string;
  period: BudgetPeriod;
  limit_amount: string;
  soft_alert_ratio: string;
  hard_stop: boolean;
  is_active: boolean;
  current_spend: string;
  remaining_amount: string;
  utilization_ratio: string;
  status: BudgetStatus;
  created_at: string;
  updated_at: string;
}

export interface ModelPricingCreateRequest {
  provider: string;
  model_name: string;
  input_cost_per_million: string;
  output_cost_per_million: string;
  cached_input_cost_per_million?: string | null;
  currency?: string;
  pricing_unit?: "per_1m_tokens";
  effective_from: string;
  effective_to?: string | null;
  source_url?: string | null;
  last_verified_at?: string | null;
  is_active?: boolean;
}

export interface ModelPricingUpdateRequest {
  input_cost_per_million?: string | null;
  output_cost_per_million?: string | null;
  cached_input_cost_per_million?: string | null;
  effective_from?: string | null;
  effective_to?: string | null;
  source_url?: string | null;
  last_verified_at?: string | null;
  is_active?: boolean | null;
}

export interface ModelPricingResponse {
  id: string;
  provider: string;
  model_name: string;
  input_cost_per_million: string;
  output_cost_per_million: string;
  cached_input_cost_per_million: string | null;
  currency: string;
  pricing_unit: string;
  effective_from: string;
  effective_to: string | null;
  source_url: string | null;
  last_verified_at: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}
