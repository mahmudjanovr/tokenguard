"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Gauge, Plus, Trash2 } from "lucide-react";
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
import { ApiError, gatewayKeysApi, rateLimitsApi } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import type { GatewayKeyResponse, RateLimitRuleResponse } from "@/types/api";

export default function RateLimitsPage() {
  const [rules, setRules] = useState<RateLimitRuleResponse[]>([]);
  const [keys, setKeys] = useState<GatewayKeyResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState("");
  const [gatewayKeyId, setGatewayKeyId] = useState("");
  const [rpmLimit, setRpmLimit] = useState("");
  const [tpmLimit, setTpmLimit] = useState("");
  const [saving, setSaving] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [r, k] = await Promise.all([rateLimitsApi.list(), gatewayKeysApi.list()]);
      setRules(r);
      setKeys(k);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to load rate-limit rules.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const keyNameById = new Map(keys.map((k) => [k.id, k.name]));

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const rpm = rpmLimit.trim() ? Number(rpmLimit) : null;
    const tpm = tpmLimit.trim() ? Number(tpmLimit) : null;
    if (rpm === null && tpm === null) {
      setError("Specify at least one of RPM limit or TPM limit.");
      return;
    }
    setSaving(true);
    try {
      await rateLimitsApi.create({
        name: name.trim(),
        gateway_key_id: gatewayKeyId || null,
        rpm_limit: rpm,
        tpm_limit: tpm,
      });
      setCreateOpen(false);
      setName("");
      setGatewayKeyId("");
      setRpmLimit("");
      setTpmLimit("");
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to create rule.");
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (rule: RateLimitRuleResponse) => {
    setBusyId(rule.id);
    setError(null);
    try {
      await rateLimitsApi.update(rule.id, { is_active: !rule.is_active });
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to update rule.");
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (id: string) => {
    setBusyId(id);
    setError(null);
    try {
      await rateLimitsApi.delete(id);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Failed to delete rule.");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <DashboardShell
      title="Rate Limits"
      description="Redis-backed RPM and TPM throttling enforced pre-flight on the Central AI Gateway"
      actions={
        <Button size="sm" onClick={() => setCreateOpen(true)}>
          <Plus className="h-3.5 w-3.5" />
          New rule
        </Button>
      }
    >
      <div className="space-y-6">
        {error && <Alert variant="error">{error}</Alert>}

        <Card>
          <CardHeader>
            <div>
              <CardTitle>Active & Configured Rules</CardTitle>
              <CardDescription>
                Exceeded rules return HTTP 429 Too Many Requests with Retry-After headers
              </CardDescription>
            </div>
          </CardHeader>
          <CardContent className="p-0">
            {loading ? (
              <div className="space-y-2 p-5">
                <Skeleton className="h-10 w-full" />
              </div>
            ) : rules.length === 0 ? (
              <div className="p-6">
                <EmptyState
                  icon={<Gauge className="h-5 w-5" />}
                  title="No rate-limit rules"
                  description="Protect your AI spend against runaway loops with per-minute request and token ceilings."
                  action={
                    <Button size="sm" onClick={() => setCreateOpen(true)}>
                      <Plus className="h-3.5 w-3.5" /> New rule
                    </Button>
                  }
                />
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-zinc-800/80 text-[11px] uppercase tracking-wider text-zinc-500">
                    <tr>
                      <th className="px-5 py-3 font-medium">Name</th>
                      <th className="px-5 py-3 font-medium">Scope</th>
                      <th className="px-5 py-3 font-medium text-right">RPM Limit</th>
                      <th className="px-5 py-3 font-medium text-right">TPM Limit</th>
                      <th className="px-5 py-3 font-medium">Status</th>
                      <th className="px-5 py-3 font-medium text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-800/60">
                    {rules.map((rule) => (
                      <tr key={rule.id} className="hover:bg-zinc-900/50">
                        <td className="px-5 py-3 font-medium text-zinc-100">{rule.name}</td>
                        <td className="px-5 py-3 text-zinc-400">
                          {rule.gateway_key_id
                            ? `Key: ${keyNameById.get(rule.gateway_key_id) ?? rule.gateway_key_id.slice(0, 8)}`
                            : "Account-wide"}
                        </td>
                        <td className="px-5 py-3 font-mono text-right text-zinc-200">
                          {rule.rpm_limit !== null ? `${formatNumber(rule.rpm_limit)}/min` : "—"}
                        </td>
                        <td className="px-5 py-3 font-mono text-right text-zinc-200">
                          {rule.tpm_limit !== null ? `${formatNumber(rule.tpm_limit)}/min` : "—"}
                        </td>
                        <td className="px-5 py-3">
                          <Badge variant={rule.is_active ? "success" : "default"}>
                            {rule.is_active ? "Active" : "Disabled"}
                          </Badge>
                        </td>
                        <td className="px-5 py-3">
                          <div className="flex justify-end gap-1.5">
                            <Button
                              variant="ghost"
                              size="sm"
                              disabled={busyId === rule.id}
                              onClick={() => handleToggle(rule)}
                            >
                              {rule.is_active ? "Disable" : "Enable"}
                            </Button>
                            <Button
                              variant="danger"
                              size="sm"
                              disabled={busyId === rule.id}
                              onClick={() => handleDelete(rule.id)}
                              aria-label="Delete rule"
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
      </div>

      <Modal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title="Create Rate-Limit Rule"
        description="Enforce requests per minute (RPM) and/or tokens per minute (TPM)."
      >
        <form onSubmit={handleCreate} className="space-y-4">
          <div>
            <Label htmlFor="rl-name">Rule Name</Label>
            <Input
              id="rl-name"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Default Safety Cap"
            />
          </div>
          <div>
            <Label htmlFor="rl-scope">Scope</Label>
            <Select
              id="rl-scope"
              value={gatewayKeyId}
              onChange={(e) => setGatewayKeyId(e.target.value)}
            >
              <option value="">Account-wide (all gateway keys)</option>
              {keys.map((k) => (
                <option key={k.id} value={k.id}>
                  Key: {k.name} ({k.key_prefix}…)
                </option>
              ))}
            </Select>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <Label htmlFor="rl-rpm">RPM Limit</Label>
              <Input
                id="rl-rpm"
                type="number"
                min={1}
                value={rpmLimit}
                onChange={(e) => setRpmLimit(e.target.value)}
                placeholder="e.g. 60"
              />
            </div>
            <div>
              <Label htmlFor="rl-tpm">TPM Limit</Label>
              <Input
                id="rl-tpm"
                type="number"
                min={1}
                value={tpmLimit}
                onChange={(e) => setTpmLimit(e.target.value)}
                placeholder="e.g. 100000"
              />
            </div>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" loading={saving}>
              Create Rule
            </Button>
          </div>
        </form>
      </Modal>
    </DashboardShell>
  );
}
