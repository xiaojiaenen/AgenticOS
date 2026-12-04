import { apiFetch } from "./apiClient";

export type CredentialField = {
  key: string;
  label: string;
  type: string;
  required: boolean;
  placeholder?: string;
  help_url?: string;
  help_text?: string;
};

/** 后台管理员配置的凭据模板：字段列表（与 IntegrationSystemModal 保存结构一致）。 */
export type CredentialTemplate = { fields: CredentialField[] };

/**
 * 凭据模板 → 可渲染字段数组。
 * 后端预置（presets.py）与后台表单保存的都是 `{ fields: [...] }`，
 * 这里只做一层防御性取值，空模板返回空数组（模态框显示「无需配置凭据」）。
 */
export function credentialFieldsOf(template: CredentialTemplate | null | undefined): CredentialField[] {
  if (!template || !Array.isArray(template.fields)) return [];
  return template.fields;
}

export type IntegrationSystem = {
  id: number;
  name: string;
  description: string;
  category: string;
  base_url: string;
  auth_type: string;
  credential_template: CredentialTemplate;
  oauth_auth_url: string | null;
  oauth_token_url: string | null;
  oauth_scope: string | null;
  oauth_refresh_token_url: string | null;
  jwt_login_url: string | null;
  jwt_refresh_url: string | null;
  jwt_refresh_body_template: string | null;
  jwt_refresh_token_path: string | null;
  jwt_request_body_template: string | null;
  jwt_response_token_path: string | null;
  jwt_response_expires_path: string | null;
  jwt_response_token_header: string | null;
  login_token_source: string | null;
  login_inject_mode: string | null;
  login_inject_header_name: string | null;
  published: boolean;
  visibility: "public" | "private";
  headers: Record<string, string>;
  advanced_auth: Record<string, any>;
  enabled: boolean;
  has_default_credential?: boolean;
  api_count: number;
  created_by: number | null;
  created_at: string;
  updated_at: string;
};

export type IntegrationApiParam = {
  name: string;
  param_type: string;
  data_type: string;
  required: boolean;
  description: string;
  default_value: string | null;
  // 参数来源：static(固定值) / user_input(用户输入) / user_credential(用户凭据)
  param_source?: string;
  // 用户输入/凭据时的显示标签
  label?: string | null;
};

export type IntegrationApi = {
  id: number;
  name: string;
  display_name: string;
  description: string;
  method: string;
  path: string;
  request_body_schema: string | null;
  response_example: string | null;
  requires_approval: boolean;
  timeout_seconds: number;
  body_wrapper_key: string | null;
  enabled: boolean;
  params: IntegrationApiParam[];
  created_at: string;
  updated_at: string;
};

export type UserConnection = {
  id: number;
  system_id: number;
  system_name: string;
  connection_status: string;
  connected_at: string;
  last_checked_at: string | null;
};

export type IntegrationApiPayload = {
  name: string;
  display_name: string;
  description: string;
  method: string;
  path: string;
  request_body_schema?: string;
  response_example?: string;
  requires_approval: boolean;
  timeout_seconds: number;
  body_wrapper_key?: string | null;
  params: IntegrationApiParam[];
};

export type IntegrationSystemPayload = {
  name: string;
  description: string;
  base_url: string;
  auth_type: string;
  credential_template: CredentialTemplate;
  oauth_client_id?: string;
  oauth_client_secret?: string;
  oauth_auth_url?: string;
  oauth_token_url?: string;
  oauth_scope?: string;
  oauth_refresh_token_url?: string;
  jwt_login_url?: string;
  jwt_refresh_url?: string;
  jwt_refresh_body_template?: string;
  jwt_refresh_token_path?: string;
  jwt_request_body_template?: string;
  jwt_response_token_path?: string;
  jwt_response_expires_path?: string;
  jwt_response_token_header?: string;
  login_token_source?: string;
  login_inject_mode?: string;
  login_inject_header_name?: string;
  published: boolean;
  visibility?: "public" | "private";
  headers: Record<string, string>;
  advanced_auth?: Record<string, any>;
  default_credential_data?: Record<string, string> | null;
};

export type IntegrationTestResult = {
  success: boolean;
  status_code: number;
  body: string;
  elapsed_ms: number;
};

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");
const ADMIN_ENDPOINT = `${API_BASE_URL}/api/v1/external-systems`;
const USER_ENDPOINT = `${API_BASE_URL}/api/v1/integrations`;

export async function listSystems(): Promise<{ items: IntegrationSystem[] }> {
  return apiFetch(
          ADMIN_ENDPOINT,
          { }
        );}

export async function createSystem(payload: IntegrationSystemPayload): Promise<IntegrationSystem> {
  return apiFetch(
          ADMIN_ENDPOINT,
          {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }
        );}

export async function updateSystem(systemId: number, payload: Partial<IntegrationSystemPayload>): Promise<IntegrationSystem> {
  return apiFetch(
          `${ADMIN_ENDPOINT}/${systemId}`,
          {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }
        );}

export async function deleteSystem(systemId: number): Promise<void> {
  await apiFetch<unknown>(
          `${ADMIN_ENDPOINT}/${systemId}`,
          { method: "DELETE" }
        );}

export async function listApis(systemId: number): Promise<{ items: IntegrationApi[] }> {
  return apiFetch(
          `${ADMIN_ENDPOINT}/${systemId}/apis`,
          { }
        );}

export async function createApi(systemId: number, payload: IntegrationApiPayload): Promise<IntegrationApi> {
  return apiFetch(
          `${ADMIN_ENDPOINT}/${systemId}/apis`,
          {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }
        );}

export async function updateApi(systemId: number, apiId: number, payload: Partial<IntegrationApiPayload>): Promise<IntegrationApi> {
  return apiFetch(
          `${ADMIN_ENDPOINT}/${systemId}/apis/${apiId}`,
          {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }
        );}

export async function deleteApi(systemId: number, apiId: number): Promise<void> {
  await apiFetch<unknown>(
          `${ADMIN_ENDPOINT}/${systemId}/apis/${apiId}`,
          { method: "DELETE" }
        );}

export async function testApi(systemId: number, apiId: number, params: Record<string, unknown>, credentialData?: Record<string, string>): Promise<IntegrationTestResult> {
  return apiFetch(
          `${ADMIN_ENDPOINT}/${systemId}/apis/${apiId}/test`,
          {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ params, credential_data: credentialData }),
  }
        );}

export type IntegrationCategory = {
  key: string;
  label: string;
  icon: string;
};

export async function listCategories(): Promise<{ items: IntegrationCategory[] }> {
  return apiFetch(
          `${USER_ENDPOINT}/categories`,
          { }
        );}

export async function listIntegrations(): Promise<{ items: IntegrationSystem[] }> {
  return apiFetch(
          USER_ENDPOINT,
          { }
        );}

/** 集成详情：返回最新的 credential_template，用于用户侧凭据配置表单。 */
export async function getIntegration(systemId: number): Promise<IntegrationSystem> {
  return apiFetch(
          `${USER_ENDPOINT}/${systemId}`,
          { }
        );}

export async function connectIntegration(systemId: number, credentialData: Record<string, string>): Promise<UserConnection> {
  return apiFetch(
          `${USER_ENDPOINT}/${systemId}/connect`,
          {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ credential_data: credentialData }),
  }
        );}

export async function disconnectIntegration(systemId: number): Promise<void> {
  await apiFetch<unknown>(
          `${USER_ENDPOINT}/${systemId}/disconnect`,
          { method: "DELETE" }
        );}

export async function listMyConnections(): Promise<{ items: UserConnection[] }> {
  return apiFetch(
          `${USER_ENDPOINT}/my/connections`,
          { }
        );}

// ── OpenAPI Import ─────────────────────────────────────────────────────────

export type OpenApiPreview = {
  system_name: string;
  system_description: string;
  base_url: string;
  auth_type: string;
  apis: Array<{
    name: string;
    display_name: string;
    description: string;
    method: string;
    path: string;
    requires_approval: boolean;
    timeout_seconds: number;
    params: IntegrationApiParam[];
  }>;
};

export async function previewOpenApiImport(openapiJson?: string, openapiUrl?: string): Promise<OpenApiPreview> {
  return apiFetch(
          `${ADMIN_ENDPOINT}/import-openapi/preview`,
          {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ openapi_json: openapiJson, openapi_url: openapiUrl }),
  }
        );}

export async function confirmOpenApiImport(preview: OpenApiPreview): Promise<IntegrationSystem> {
  return apiFetch(
          `${ADMIN_ENDPOINT}/import-openapi/confirm`,
          {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(preview),
  }
        );}
