"use client";

import React, { useCallback, useEffect, useState } from "react";
import { DollarSign, Plus } from "lucide-react";
import { useAuth } from "@/components/auth/AuthProvider";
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
import { ApiError, pricingApi } from "@/lib/api";
import { formatCurrency, formatDateTime, providerLabel } from "@/lib/format";
import type { ModelPricingResponse } from "@/types/api";

export default function PricingPage() {
  const { user } = useAuth();
  const [records, setRecords] = useState<ModelPricingResponse[]>([]);
  const [providerFilter, setProviderFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [provider, setProvider] = useState("openai");
  const [modelName, setModelName] = useState("");
  const [inputCost, setInputCost] = useState("");
  const [outputCost, setOutputCost] = useState("");
  const [cachedCost, setCachedCost] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [saving, setSaving] = useState(false);

  const loadPricing = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setRecords(
        await pricingApi.list({
          provider: providerFilter || undefined,
          active_only: true,
        }),
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load model pricing.");
    } finally {
      setLoading(false);
    }
  }, [providerFilter]);

  useEffect(() => {
    void loadPricing();
  }, [loadPricing]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      await pricingApi.create({
        provider,
        model_name: modelName.trim(),
        input_cost_per_million: inputCost.trim(),
        output_cost_per_million: outputCost.trim(),
        cached_input_cost_per_million: cachedCost.trim() || null,
        effective_from: new Date().toISOString(),
        source_url: sourceUrl.trim() || null,
      });
      setCreateOpen(false);
      setModelName("");
      setInputCost("");
      setOutputCost("");
      setCachedCost("");
      setSourceUrl("");
      await loadPricing();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to create pricing record.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <DashboardShell
      title="Model Pricing"
      description="Dynamic, versioned per-1M-token pricing catalog stored in PostgreSQL (never hardcoded)"
      actions={
        user?.is_admin ? (
          <Button size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="h-3.5 w-3.5" />
            Add pricing
          </Button>
        ) : undefined
      }
    >
      <div className="space-y-6">
        {!user?.is_admin && (
          <Alert variant="info">
            Global model pricing is read-only for standard accounts. Administrator privileges are
            required to create or version pricing rates.
          </Alert>
        )}

        {error && <Alert variant="error">{error}</Alert>}

        <Card>
          <CardHeader>
            <div>
              <CardTitle>Active Pricing Catalog</CardTitle>
              <CardDescription>Rates per 1,000,000 tokens (USD)</CardDescription>
            </div>
            <div className="w-44">
              <Select value={providerFilter} onChange={(e) => setProviderFilter(e.target.value)}>
                <option value="">All providers</option>
                <option value="openai">OpenAI</option>
                <option value="gemini">Google Gemini</option>
                <option value="anthropic">Anthropic</option>
                <option value="openrouter">OpenRouter</option>
              </Select>
            </div>
          </CardHeader>
          <CardContent className="p-0">
            {loading ? (
              <div className="space-y-2 p-5">
                <Skeleton className="h-10 w-full" />
                <Skeleton className="h-10 w-full" />
              </div>
            ) : records.length === 0 ? (
              <div className="p-6">
                <EmptyState
                  icon={<DollarSign className="h-5 w-5" />}
                  title="No active model pricing records"
                  description="An administrator can add official per-1M-token rates here so gateway usage costs compute automatically."
                />
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-zinc-800/80 text-[11px] uppercase tracking-wider text-zinc-500">
                    <tr>
                      <th className="px-5 py-3 font-medium">Provider</th>
                      <th className="px-5 py-3 font-medium">Model</th>
                      <th className="px-5 py-3 font-medium text-right">Input / 1M</th>
                      <th className="px-5 py-3 font-medium text-right">Output / 1M</th>
                      <th className="px-5 py-3 font-medium text-right">Cached / 1M</th>
                      <th className="px-5 py-3 font-medium">Effective From</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-800/60">
                    {records.map((r) => (
                      <tr key={r.id} className="hover:bg-zinc-900/50">
                        <td className="px-5 py-3 text-zinc-300">{providerLabel(r.provider)}</td>
                        <td className="px-5 py-3 font-mono text-zinc-100">
                          {r.model_name}
                          <Badge className="ml-2">{r.currency}</Badge>
                        </td>
                        <td className="px-5 py-3 font-mono text-right text-zinc-200">
                          {formatCurrency(r.input_cost_per_million, r.currency)}
                        </td>
                        <td className="px-5 py-3 font-mono text-right text-zinc-200">
                          {formatCurrency(r.output_cost_per_million, r.currency)}
                        </td>
                        <td className="px-5 py-3 font-mono text-right text-zinc-400">
                          {r.cached_input_cost_per_million !== null
                            ? formatCurrency(r.cached_input_cost_per_million, r.currency)
                            : "—"}
                        </td>
                        <td className="px-5 py-3 font-mono text-zinc-500">
                          {formatDateTime(r.effective_from)}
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
        title="Add Model Pricing (Admin)"
        description="Rates are stored per 1M tokens with immutable versioned history."
      >
        <form onSubmit={handleCreate} className="space-y-4">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <Label htmlFor="p-provider">Provider</Label>
              <Select
                id="p-provider"
                value={provider}
                onChange={(e) => setProvider(e.target.value)}
              >
                <option value="openai">OpenAI</option>
                <option value="gemini">Google Gemini</option>
                <option value="anthropic">Anthropic</option>
                <option value="openrouter">OpenRouter</option>
              </Select>
            </div>
            <div>
              <Label htmlFor="p-model">Model Name</Label>
              <Input
                id="p-model"
                required
                value={modelName}
                onChange={(e) => setModelName(e.target.value)}
                placeholder="gpt-4o-mini"
              />
            </div>
          </div>
          <div className="grid grid-cols-3 gap-3">
            <div>
              <Label htmlFor="p-in">Input / 1M</Label>
              <Input
                id="p-in"
                type="number"
                step="0.0001"
                min="0"
                required
                value={inputCost}
                onChange={(e) => setInputCost(e.target.value)}
                placeholder="0.15"
              />
            </div>
            <div>
              <Label htmlFor="p-out">Output / 1M</Label>
              <Input
                id="p-out"
                type="number"
                step="0.0001"
                min="0"
                required
                value={outputCost}
                onChange={(e) => setOutputCost(e.target.value)}
                placeholder="0.60"
              />
            </div>
            <div>
              <Label htmlFor="p-cache">Cached / 1M</Label>
              <Input
                id="p-cache"
                type="number"
                step="0.0001"
                min="0"
                value={cachedCost}
                onChange={(e) => setCachedCost(e.target.value)}
                placeholder="0.075"
              />
            </div>
          </div>
          <div>
            <Label htmlFor="p-src">Official Pricing Source URL (optional)</Label>
            <Input
              id="p-src"
              type="url"
              value={sourceUrl}
              onChange={(e) => setSourceUrl(e.target.value)}
              placeholder="https://openai.com/api/pricing/"
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={saving}>
              Save Pricing
            </Button>
          </div>
        </form>
      </Modal>
    </DashboardShell>
  );
}
