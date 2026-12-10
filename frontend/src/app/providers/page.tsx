"use client";

import React, { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Cpu, Plus, RefreshCw, Shield, Trash2 } from "lucide-react";
import { DashboardShell } from "@/components/layout/DashboardShell";
import {
  Alert,
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  EmptyState,
  Input,
  Label,
  Modal,
  Select,
  Skeleton,
} from "@/components/ui/primitives";
import { ApiError, providersApi } from "@/lib/api";
import { formatDateTime, formatNumber, providerLabel } from "@/lib/format";
import type {
  ProviderCredentialResponse,
  ProviderModelResponse,
  ProviderName,
} from "@/types/api";

export default function ProvidersPage() {
  const [credentials, setCredentials] = useState<ProviderCredentialResponse[]>([]);
  const [models, setModels] = useState<ProviderModelResponse[]>([]);
  const [modelFilter, setModelFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [provider, setProvider] = useState<ProviderName>("openai");
  const [label, setLabel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [saving, setSaving] = useState(false);

  const [rotateTarget, setRotateTarget] = useState<ProviderCredentialResponse | null>(null);
  const [rotateKey, setRotateKey] = useState("");

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [creds, mods] = await Promise.all([
        providersApi.listCredentials(),
        providersApi.listModels(modelFilter || undefined),
      ]);
      setCredentials(creds);
      setModels(mods);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load providers.");
    } finally {
      setLoading(false);
    }
  }, [modelFilter]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      await providersApi.createCredential({
        provider,
        label: label.trim(),
        api_key: apiKey.trim(),
      });
      setCreateOpen(false);
      setLabel("");
      setApiKey("");
      setNotice("Provider credential encrypted with AES-256-GCM and stored server-side.");
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to save credential.");
    } finally {
      setSaving(false);
    }
  };

  const handleRotate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!rotateTarget) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      await providersApi.updateCredential(rotateTarget.id, { api_key: rotateKey.trim() });
      setRotateTarget(null);
      setRotateKey("");
      setNotice("API key rotated and re-encrypted.");
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to rotate credential.");
    } finally {
      setSaving(false);
    }
  };

  const handleToggleActive = async (cred: ProviderCredentialResponse) => {
    setBusyId(cred.id);
    setError(null);
    try {
      await providersApi.updateCredential(cred.id, { is_active: !cred.is_active });
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to update credential.");
    } finally {
      setBusyId(null);
    }
  };

  const handleValidate = async (cred: ProviderCredentialResponse) => {
    setBusyId(cred.id);
    setError(null);
    setNotice(null);
    try {
      const res = await providersApi.validateCredential(cred.id);
      if (res.valid) {
        setNotice(`${providerLabel(cred.provider)} credential "${cred.label}" validated successfully.`);
      } else {
        setError(`${providerLabel(cred.provider)} rejected credential "${cred.label}".`);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Validation failed.");
    } finally {
      setBusyId(null);
    }
  };

  const handleSyncModels = async (cred: ProviderCredentialResponse) => {
    setBusyId(cred.id);
    setError(null);
    setNotice(null);
    try {
      const synced = await providersApi.syncModels(cred.id);
      setNotice(`Synced ${synced.length} model(s) from ${providerLabel(cred.provider)}.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Model sync failed.");
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (cred: ProviderCredentialResponse) => {
    setBusyId(cred.id);
    setError(null);
    try {
      await providersApi.deleteCredential(cred.id);
      setNotice(`Deleted credential "${cred.label}".`);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to delete credential.");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <DashboardShell
      title="Providers & Models"
      description="Encrypted upstream AI provider keys (AES-256-GCM at rest) and synced model catalog"
      actions={
        <Button size="sm" onClick={() => setCreateOpen(true)}>
          <Plus className="h-3.5 w-3.5" />
          Add credential
        </Button>
      }
    >
      <div className="space-y-6">
        {error && <Alert variant="error">{error}</Alert>}
        {notice && <Alert variant="success">{notice}</Alert>}

        <Card>
          <CardHeader>
            <div>
              <CardTitle>Encrypted Provider Credentials</CardTitle>
              <CardDescription>
                Upstream API keys are encrypted server-side and never returned to the browser
              </CardDescription>
            </div>
          </CardHeader>
          <CardContent className="p-0">
            {loading ? (
              <div className="space-y-2 p-5">
                <Skeleton className="h-10 w-full" />
                <Skeleton className="h-10 w-full" />
              </div>
            ) : credentials.length === 0 ? (
              <div className="p-6">
                <EmptyState
                  icon={<Shield className="h-5 w-5" />}
                  title="No provider credentials configured"
                  description="Add an OpenAI, Google Gemini, Anthropic, or OpenRouter API key to start routing traffic."
                  action={
                    <Button size="sm" onClick={() => setCreateOpen(true)}>
                      <Plus className="h-3.5 w-3.5" /> Add credential
                    </Button>
                  }
                />
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-zinc-800/80 text-[11px] uppercase tracking-wider text-zinc-500">
                    <tr>
                      <th className="px-5 py-3 font-medium">Provider</th>
                      <th className="px-5 py-3 font-medium">Label</th>
                      <th className="px-5 py-3 font-medium">Key Hint</th>
                      <th className="px-5 py-3 font-medium">Status</th>
                      <th className="px-5 py-3 font-medium">Updated</th>
                      <th className="px-5 py-3 font-medium text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-800/60">
                    {credentials.map((cred) => (
                      <tr key={cred.id} className="hover:bg-zinc-900/50">
                        <td className="px-5 py-3 font-medium text-zinc-100">
                          {providerLabel(cred.provider)}
                        </td>
                        <td className="px-5 py-3 text-zinc-300">{cred.label}</td>
                        <td className="px-5 py-3 font-mono text-zinc-400">{cred.key_hint}</td>
                        <td className="px-5 py-3">
                          <Badge variant={cred.is_active ? "success" : "default"}>
                            {cred.is_active ? "Active" : "Inactive"}
                          </Badge>
                        </td>
                        <td className="px-5 py-3 font-mono text-zinc-500">
                          {formatDateTime(cred.updated_at)}
                        </td>
                        <td className="px-5 py-3">
                          <div className="flex items-center justify-end gap-1.5">
                            <Button
                              variant="secondary"
                              size="sm"
                              disabled={!cred.is_active || busyId === cred.id}
                              onClick={() => handleValidate(cred)}
                            >
                              <CheckCircle2 className="h-3.5 w-3.5" />
                              Validate
                            </Button>
                            <Button
                              variant="secondary"
                              size="sm"
                              disabled={!cred.is_active || busyId === cred.id}
                              onClick={() => handleSyncModels(cred)}
                            >
                              <RefreshCw className="h-3.5 w-3.5" />
                              Sync
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              disabled={busyId === cred.id}
                              onClick={() => setRotateTarget(cred)}
                            >
                              Rotate
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              disabled={busyId === cred.id}
                              onClick={() => handleToggleActive(cred)}
                            >
                              {cred.is_active ? "Disable" : "Enable"}
                            </Button>
                            <Button
                              variant="danger"
                              size="sm"
                              disabled={busyId === cred.id}
                              onClick={() => handleDelete(cred)}
                              aria-label="Delete credential"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <div>
              <CardTitle>Synced Model Catalog</CardTitle>
              <CardDescription>{models.length} active model(s) discovered from providers</CardDescription>
            </div>
            <div className="w-44">
              <Select value={modelFilter} onChange={(e) => setModelFilter(e.target.value)}>
                <option value="">All providers</option>
                <option value="openai">OpenAI</option>
                <option value="gemini">Google Gemini</option>
                <option value="anthropic">Anthropic</option>
                <option value="openrouter">OpenRouter</option>
              </Select>
            </div>
          </CardHeader>
          <CardContent className="p-0">
            {models.length === 0 ? (
              <div className="p-6">
                <EmptyState
                  icon={<Cpu className="h-5 w-5" />}
                  title="No synced models yet"
                  description="Click Sync on any active provider credential to fetch available models."
                />
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-zinc-800/80 text-[11px] uppercase tracking-wider text-zinc-500">
                    <tr>
                      <th className="px-5 py-3 font-medium">Provider</th>
                      <th className="px-5 py-3 font-medium">Model ID</th>
                      <th className="px-5 py-3 font-medium text-right">Context Window</th>
                      <th className="px-5 py-3 font-medium">Capabilities</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-800/60">
                    {models.slice(0, 100).map((m) => (
                      <tr key={m.id} className="hover:bg-zinc-900/50">
                        <td className="px-5 py-3 text-zinc-300">{providerLabel(m.provider)}</td>
                        <td className="px-5 py-3 font-mono text-zinc-100">{m.model_id}</td>
                        <td className="px-5 py-3 font-mono text-right text-zinc-400">
                          {formatNumber(m.context_window)}
                        </td>
                        <td className="px-5 py-3">
                          <div className="flex flex-wrap gap-1">
                            {m.capabilities.map((cap) => (
                              <Badge key={cap}>{cap}</Badge>
                            ))}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      <Modal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title="Add Provider Credential"
        description="Your API key is encrypted with AES-256-GCM before being persisted."
      >
        <form onSubmit={handleCreate} className="space-y-4">
          <div>
            <Label htmlFor="cred-provider">Provider</Label>
            <Select
              id="cred-provider"
              value={provider}
              onChange={(e) => setProvider(e.target.value as ProviderName)}
            >
              <option value="openai">OpenAI</option>
              <option value="gemini">Google Gemini</option>
              <option value="anthropic">Anthropic</option>
              <option value="openrouter">OpenRouter</option>
            </Select>
          </div>
          <div>
            <Label htmlFor="cred-label">Label</Label>
            <Input
              id="cred-label"
              required
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="Production Key"
            />
          </div>
          <div>
            <Label htmlFor="cred-key">Upstream API Key</Label>
            <Input
              id="cred-key"
              type="password"
              required
              autoComplete="off"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="sk-..."
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={saving}>
              Encrypt & Save
            </Button>
          </div>
        </form>
      </Modal>

      <Modal
        open={rotateTarget !== null}
        onClose={() => {
          setRotateTarget(null);
          setRotateKey("");
        }}
        title="Rotate Provider API Key"
        description={
          rotateTarget ? `${providerLabel(rotateTarget.provider)} · ${rotateTarget.label}` : ""
        }
      >
        <form onSubmit={handleRotate} className="space-y-4">
          <div>
            <Label htmlFor="rotate-key">New API Key</Label>
            <Input
              id="rotate-key"
              type="password"
              required
              autoComplete="off"
              value={rotateKey}
              onChange={(e) => setRotateKey(e.target.value)}
              placeholder="Enter new upstream API key"
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setRotateTarget(null)}>
              Cancel
            </Button>
            <Button type="submit" loading={saving}>
              Rotate Key
            </Button>
          </div>
        </form>
      </Modal>
    </DashboardShell>
  );
}
